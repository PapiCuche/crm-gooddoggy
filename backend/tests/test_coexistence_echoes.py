"""F7-13g (ADR-032 §4): lo que el negocio envía desde la app WhatsApp Business del teléfono llega al
chat una sola vez, como saliente `BUSINESS_APP` de origen `PHONE_APP`, sin vendedor, sin política,
sin ventana, sin IA y sin aviso de mensaje del cliente. PostgreSQL real con `crm_app`, también con
conexiones a la vez; nada llama a Meta."""

import logging
import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.utils import timezone

from apps.contacts.models import Contact, ContactConsent
from apps.conversations import commands, inbound, ingress, selectors
from apps.conversations.models import ChannelAccount, Conversation, Message
from core.ids import new_id
from core.tenancy.context import ActorType, TenantContext
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import BSUID, CUSTOMER
from tests.test_coexistence_webhook import COUNTS, coex, events
from tests.test_contacts_api import crm, real_stack
from tests.test_conversations_api import BASE
from tests.test_inbound_whatsapp import contact
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_self_context import signed
from tests.test_webhook_ingress import deliver, force, rows

__all__ = ["channel", "crm", "real_stack"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
WAMID, PHONE = "wamid.SIMECHO000001", f"+{CUSTOMER}"
KEY = webhooks.key("echo", WAMID)
SAID = "Te lo envío hoy, DNI 12345678"  # nunca en un registro


def now_at(ago: int = 30) -> int:
    return int(timezone.now().timestamp()) - ago


def echo(
    wamid: str = WAMID, to: str = CUSTOMER, body: str = SAID, at: Any = None
) -> dict[str, Any]:
    return sim.echo(wamid=wamid, to=to, body=body, at=now_at() if at is None else at)


def run(*items: dict[str, Any]) -> dict[str, int]:
    post(sim.echoes(*items))
    return ingress.process()


def chat(org: UUID) -> SimpleNamespace:
    with tenant_scope(ctx(org)):
        return SimpleNamespace(
            messages=list(Message.objects.order_by("created_at", "id")),
            conversations=list(Conversation.objects.order_by("created_at")),
            contacts=list(Contact.objects.filter(primary_phone_e164__isnull=False)),
        )


def webhook(org: UUID) -> TenantContext:
    return TenantContext(org, "webhook", actor_type=ActorType.INTEGRATION)


def sending(org: UUID, conversation: Conversation, wamid: str | None = None) -> Message:
    """Un envío del CRM a ese cliente, reclamado (`SENDING`) y aún sin id de Meta."""
    with tenant_scope(ctx(org)):
        made: Message = Message.objects.create(
            conversation=conversation, channel_account_id=conversation.channel_account_id,
            direction="OUTBOUND", sender_type="SYSTEM", body="Del CRM", delivery_status="SENDING",
            external_message_id=wamid,
        )  # fmt: skip
        return made


@pytest.fixture
def talk(crm: SimpleNamespace) -> SimpleNamespace:
    """A, en coexistencia; el cliente escribió hace un minuto y ana tomó la conversación."""
    account = coex(crm.a)
    deliver(webhooks.text_message("Hola", wamid="wamid.IN1", at=now_at(60)))
    assert ingress.process() == {"PROCESSED": 1}
    [found] = chat(crm.a).conversations
    with tenant_scope(ctx(crm.a, crm.ana)) as scope:
        commands.take_conversation(scope, conversation_id=found.pk)
    return SimpleNamespace(crm=crm, account=account, conversation=found)


def test_a_phone_echo_is_one_outbound_with_no_seller_no_window_no_ai_and_no_customer_alert(
    talk: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    org = talk.crm.a
    with tenant_scope(ctx(org)):
        before = Conversation.objects.get(pk=talk.conversation.pk)
        window = selectors.messaging_decision(before).as_json()
    migrator.execute("DELETE FROM outbox_events")
    caplog.set_level(logging.INFO)
    at = now_at()
    assert run(echo(at=at)) == {"PROCESSED": 1}
    found = chat(org)
    [_, sent] = found.messages
    assert (sent.direction, sent.sender_type, sent.sender_user_id, sent.origin) == (
        "OUTBOUND", "BUSINESS_APP", None, "PHONE_APP",
    )  # fmt: skip
    assert (sent.delivery_status, sent.body, sent.message_type, sent.phone_alert) == (
        "SENT", SAID, "TEXT", None,
    )  # fmt: skip
    assert sent.provider_timestamp is not None and sent.policy_decision is None
    assert int(sent.provider_timestamp.timestamp()) == at
    assert sent.sent_at == sent.provider_timestamp and sent.external_message_id == WAMID
    with tenant_scope(ctx(org)):
        after = Conversation.objects.get(pk=talk.conversation.pk)
        assert selectors.messaging_decision(after).as_json() | {"evaluated_at": 0} == window | {
            "evaluated_at": 0
        }  # la ventana no cambia: el teléfono no la abre ni la alarga
    assert after.last_inbound_at == before.last_inbound_at
    assert (after.status, after.last_message_direction, after.awaiting_reply_since) == (
        "WAITING_CUSTOMER", "OUTBOUND", None,
    )  # fmt: skip
    assert (after.assigned_user_id, after.assignment_version) == (
        before.assigned_user_id, before.assignment_version,
    )  # fmt: skip  # D-COEX-04: la asignación no cambia, y nadie es el autor
    assert sorted(events(migrator)) == ["conversation.updated", "message.updated"]
    audit = migrator.execute(
        "SELECT actor_type, actor_id, metadata::text FROM audit_logs"
        " WHERE action = 'message.echoed'"
    ).fetchall()
    assert [(a, u) for a, u, _ in audit] == [("INTEGRATION", None)]
    for private in (SAID, CUSTOMER, PHONE, BSUID):
        assert private not in audit[0][2] and private not in caplog.text, private
    assert "meta.webhook.echo" in caplog.text
    shown = signed(talk.crm.ana).get(f"{BASE}{after.pk}/messages/").json()["results"]
    fields = ("sender_type", "origin", "phone_alert", "sender_user_id", "body")
    assert {m["id"]: tuple(m[f] for f in fields) for m in shown}[str(sent.pk)] == (
        "BUSINESS_APP", "PHONE_APP", None, None, SAID,
    )  # fmt: skip
    (row,) = [r for k, r in rows(migrator).items() if k == KEY]
    assert row["status"] == "PROCESSED" and row["payload"] is None


def test_a_repeated_echo_or_one_of_a_message_already_stored_writes_nothing(
    talk: SimpleNamespace, migrator: DB
) -> None:
    org = talk.crm.a
    sent = sending(org, talk.conversation)
    with tenant_scope(ctx(org)):  # el CRM ya confirmó su envío con ese id
        Message.objects.filter(pk=sent.pk).update(external_message_id=WAMID)
    counts = migrator.execute(COUNTS).fetchone()
    migrator.execute("DELETE FROM outbox_events")
    assert run(echo()) == {"PROCESSED": 1}
    assert run(echo()) == {}  # la misma clave: Meta repite y nada vuelve a la cola
    with tenant_scope(webhook(org)) as scope:  # y si llegara otra vez, tampoco escribe
        account = ChannelAccount.objects.get(pk=talk.account)
        assert inbound.receive_echo(scope, account, echo(), race=False) is None
    assert migrator.execute(COUNTS).fetchone() == counts and events(migrator) == []
    assert chat(org).conversations[0].status == "PENDING"  # tampoco cambia la conversación
    migrator.execute("UPDATE conversations SET status = 'CLOSED', closed_at = now()")
    with tenant_scope(webhook(org)) as scope:  # ni abre un hilo vacío para un id ya guardado
        again = commands.record_echo(
            scope, contact_id=talk.conversation.contact_id, channel_account_id=talk.account,
            external_message_id=WAMID, body="x", message_type="TEXT", provider_at=None, alert=None,
        )  # fmt: skip
    assert again == (sent, False) and migrator.execute(COUNTS).fetchone() == counts


def test_an_echo_to_a_new_number_creates_its_contact_and_thread_but_never_opens_the_window(
    crm: SimpleNamespace,
) -> None:
    coex(crm.a)
    assert run(echo(at=now_at() + 3600)) == {"PROCESSED": 1}  # del futuro: acotado a «ahora»
    found = chat(crm.a)
    [person], [thread], [sent] = found.contacts, found.conversations, found.messages
    assert (person.primary_phone_e164, person.display_name) == (PHONE, PHONE)
    assert (thread.status, thread.last_inbound_at, thread.assigned_user_id) == (
        "WAITING_CUSTOMER", None, None,
    )  # fmt: skip
    assert sent.provider_timestamp <= timezone.now()
    with tenant_scope(ctx(crm.a)):
        assert selectors.messaging_decision(thread).reason == "WINDOW_CLOSED"


@pytest.mark.parametrize("status", ["RESOLVED", "WAITING_INTERNAL", "WAITING_CUSTOMER"])
def test_only_a_pending_or_open_thread_moves_to_waiting_customer(
    talk: SimpleNamespace, migrator: DB, status: str
) -> None:
    resolved = ", resolved_at = now()" if status == "RESOLVED" else ""
    migrator.execute(
        f"UPDATE conversations SET status = %s{resolved} WHERE id = %s",  # noqa: S608
        [status, talk.conversation.pk],
    )
    assert run(echo()) == {"PROCESSED": 1}
    assert chat(talk.crm.a).conversations[0].status == status


# --- Lo que espera y lo que no se entiende ------------------------------------------------------


def test_an_echo_without_phone_waits_with_its_payload_and_writes_nothing(
    crm: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    coex(crm.a)
    caplog.set_level(logging.INFO)
    empty = sim.echo(to="", wamid="wamid.EMPTY")
    assert run(sim.echo(to=None), empty) == {"FAILED": 2}
    for row in rows(migrator).values():  # esperan 6 h sin gastar intentos (la identidad, #1344)
        assert (row["status"], row["attempts"], row["payload"] is not None) == ("FAILED", 0, True)
    assert migrator.execute("SELECT count(*) FROM webhook_failures").fetchone() == (0,)
    assert migrator.execute(COUNTS).fetchone()[0] == 0  # type: ignore[index]
    assert caplog.text.count("meta.webhook.echo_no_phone") == 2 and BSUID not in caplog.text


def test_a_bad_phone_is_ignored_and_what_is_not_understood_is_a_fixed_phrase(
    crm: SimpleNamespace, migrator: DB
) -> None:
    coex(crm.a)
    assert run(echo(to="+51 900")) == {"IGNORED": 1}
    assert [r["ignored_reason"] for r in rows(migrator).values()] == ["BAD_PHONE"]
    odd = {"id": "wamid.ODD", "type": "sticker", "to": CUSTOMER, "to_user_id": BSUID,
           "timestamp": now_at()}  # fmt: skip  # la hora como entero, como en las tablas de Meta
    blank = echo(wamid="wamid.BLANK", body="  \u200b\u2060")
    assert run(odd, blank) == {"PROCESSED": 2}
    sent = chat(crm.a).messages
    assert {(m.message_type, m.body, m.direction, m.origin) for m in sent} == {
        ("UNSUPPORTED", inbound.GENERIC, "OUTBOUND", "PHONE_APP")
    }
    assert all(m.provider_timestamp is not None for m in sent)


# --- Bloqueado, dado de baja, palabras de baja y otra organización -------------------------------


@pytest.mark.parametrize("alert", ["CONTACT_BLOCKED", "CONSENT_REVOKED"])
def test_an_echo_to_a_blocked_or_opted_out_customer_is_kept_marked_and_audited(
    crm: SimpleNamespace, migrator: DB, alert: str
) -> None:
    coex(crm.a)
    person = contact(crm.a, "Rosa", PHONE, is_blocked=alert == "CONTACT_BLOCKED")
    if alert == "CONSENT_REVOKED":
        with tenant_scope(ctx(crm.a)):
            ContactConsent.objects.create(
                contact_id=person.pk, channel="WHATSAPP", purpose="ALL_PROACTIVE",
                status="REVOKED", source="KEYWORD_STOP", revoked_at=timezone.now(),
            )  # fmt: skip
    assert run(echo(body="ALTA")) == {"PROCESSED": 1}  # nunca una palabra de alta del teléfono
    found = chat(crm.a)
    assert [m.phone_alert for m in found.messages] == [alert]
    assert [c.contact_id for c in found.conversations] == [person.pk]
    meta = migrator.execute(
        "SELECT metadata->>'alert' FROM audit_logs WHERE action = 'message.echoed'"
    ).fetchone()
    assert meta == (alert,)
    with tenant_scope(ctx(crm.a)):
        consents = list(ContactConsent.objects.values_list("status", flat=True))
    assert consents == (["REVOKED"] if alert == "CONSENT_REVOKED" else [])


def test_an_echo_writes_only_in_the_routed_org_even_with_the_same_phone_and_id_elsewhere(
    crm: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(crm.a)
    elsewhere = contact(crm.a, "Otra", "+51900000009").pk  # en A, un envío a otro teléfono
    with tenant_scope(ctx(crm.a)) as scope:
        busy, _ = commands.open_conversation(scope, contact_id=elsewhere, channel_account_id=mine)
    sending(crm.a, busy)
    theirs = contact(crm.b, "De B", PHONE)
    other = coex(crm.b, "100000000000008", "100000000000007")
    with tenant_scope(ctx(crm.b)) as scope:
        convo, _ = commands.open_conversation(scope, contact_id=theirs.pk, channel_account_id=other)
    sending(crm.b, convo, WAMID)  # el mismo id y un envío en curso, pero en B
    before_b = chat(crm.b)
    assert run(echo()) == {"PROCESSED": 1}  # nada de B lo retrasa ni lo deduplica
    [ours] = [c for c in chat(crm.a).contacts if c.pk != elsewhere]
    assert ours.pk != theirs.pk and len(chat(crm.a).messages) == 2
    after_b = chat(crm.b)
    assert [m.pk for m in after_b.messages] == [m.pk for m in before_b.messages]
    assert [c.status for c in after_b.conversations] == [c.status for c in before_b.conversations]


# --- La carrera con un envío del CRM -------------------------------------------------------------


def test_an_echo_waits_for_a_crm_send_to_that_phone_and_then_reconciles_or_registers(
    talk: SimpleNamespace, migrator: DB
) -> None:
    org = talk.crm.a
    crm_send = sending(org, talk.conversation)
    counts = migrator.execute(COUNTS).fetchone()
    assert run(echo()) == {"FAILED": 1}
    row = rows(migrator)[KEY]
    assert (row["attempts"], row["payload"] is not None) == (1, True)  # reintento con espera
    assert migrator.execute(COUNTS).fetchone() == counts  # antes de crear nada
    with tenant_scope(ctx(org)):  # el envío confirma su id: era el eco del propio CRM
        Message.objects.filter(pk=crm_send.pk).update(
            external_message_id=WAMID, delivery_status="SENT"
        )
    force(migrator, KEY, "next_attempt_at = now()")
    assert ingress.process() == {"PROCESSED": 1}
    assert migrator.execute(COUNTS).fetchone() == counts
    # Otro eco espera a otro envío que nunca se confirma: tras `ECHO_RACE_ATTEMPTS`, se registra.
    sending(org, talk.conversation)
    other = echo(wamid="wamid.SIMECHO000002")
    assert run(other) == {"FAILED": 1}
    key = webhooks.key("echo", "wamid.SIMECHO000002")
    for attempts, outcome in ((ingress.ECHO_RACE_ATTEMPTS - 1, "FAILED"), (4, "PROCESSED")):
        force(migrator, key, f"next_attempt_at = now(), attempts = {attempts}")
        assert ingress.process() == {outcome: 1}
    assert [m.external_message_id for m in chat(org).messages][-1] == "wamid.SIMECHO000002"


def test_an_echo_racing_the_crm_commit_of_the_same_id_never_duplicates(
    talk: SimpleNamespace, migrator: DB
) -> None:
    """El despachador confirma el id en su transacción mientras el eco se procesa en otra conexión:
    el eco ve el envío `SENDING` (aún sin confirmar) y espera; luego no escribe nada."""
    org = talk.crm.a
    crm_send = sending(org, talk.conversation)
    held, release, outcome = threading.Event(), threading.Event(), []

    def settle() -> None:
        try:
            with tenant_scope(ctx(org)):
                Message.objects.filter(pk=crm_send.pk).update(
                    external_message_id=WAMID, delivery_status="SENT"
                )
                held.set()
                release.wait(timeout=30)
        finally:
            connection.close()

    worker = threading.Thread(target=settle)
    worker.start()
    assert held.wait(timeout=30)
    post(sim.echoes(echo()))
    outcome.append(ingress.process())
    release.set()
    worker.join(timeout=60)
    assert outcome == [{"FAILED": 1}]
    force(migrator, KEY, "next_attempt_at = now()")
    assert ingress.process() == {"PROCESSED": 1}
    assert [m.external_message_id for m in chat(org).messages].count(WAMID) == 1


def test_two_workers_with_the_same_echo_at_once_store_one_message(talk: SimpleNamespace) -> None:
    org, start, outcome = talk.crm.a, threading.Barrier(2), []

    def work() -> None:
        try:
            with tenant_scope(webhook(org)) as scope:
                account = ChannelAccount.objects.get(pk=talk.account)
                start.wait(timeout=10)
                outcome.append(inbound.receive_echo(scope, account, echo(), race=True))
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(type(error).__name__)
        finally:
            connection.close()

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert outcome == [None, None], outcome
    assert [m.external_message_id for m in chat(org).messages].count(WAMID) == 1


def test_a_concurrent_insert_of_the_same_id_returns_the_stored_one(
    talk: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El índice único es la red: otra conexión guarda el mismo id justo antes del `INSERT`."""
    org, real = talk.crm.a, commands._open

    def racing(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        migrator.execute(
            "INSERT INTO messages (id, organization_id, conversation_id, channel_account_id,"
            " direction, sender_type, origin, message_type, body, external_message_id,"
            " delivery_status, created_at, dispatch_attempts) VALUES (%s, %s, %s, %s, 'OUTBOUND',"
            " 'BUSINESS_APP', 'PHONE_APP', 'TEXT', 'el otro', %s, 'SENT', now(), 0)",
            [new_id(), org, found[0].pk, talk.account, WAMID],
        )
        return found

    monkeypatch.setattr(commands, "_open", racing)
    with tenant_scope(webhook(org)) as scope:
        again, created = commands.record_echo(
            scope, contact_id=talk.conversation.contact_id, channel_account_id=talk.account,
            external_message_id=WAMID, body="x", message_type="TEXT", provider_at=None, alert=None,
        )  # fmt: skip
    assert (created, again.body) == (False, "el otro")
    assert [m.external_message_id for m in chat(org).messages].count(WAMID) == 1


# --- La base protege lo que la aplicación promete -----------------------------------------------


def insert(org: UUID, convo: Conversation, **over: Any) -> str | None:
    """Un `INSERT` crudo como `crm_app`; devuelve el `CHECK` que lo rechaza, o `None`."""
    row: dict[str, Any] = {
        "id": new_id(), "organization_id": org, "conversation_id": convo.pk,
        "channel_account_id": convo.channel_account_id, "direction": "OUTBOUND",
        "sender_type": "SYSTEM", "message_type": "TEXT", "body": "x", "delivery_status": "SENT",
        "created_at": timezone.now(), "dispatch_attempts": 0,
    } | over  # fmt: skip
    sql = f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})"  # noqa: S608
    with tenant_scope(ctx(org)):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, list(row.values()))
        except IntegrityError as error:
            return str(error.__cause__.diag.constraint_name)  # type: ignore[union-attr]
    return None


def test_the_database_refuses_a_phone_message_shape_the_crm_could_not_write(
    talk: SimpleNamespace,
) -> None:
    org, convo = talk.crm.a, talk.conversation
    assert insert(org, convo) is None  # lo que escribe la imagen anterior, sin las columnas nuevas
    assert insert(org, convo, direction="INBOUND", sender_type="CONTACT", delivery_status=None,
                  message_type="UNSUPPORTED") is None  # fmt: skip
    phone = {"sender_type": "BUSINESS_APP", "origin": "PHONE_APP"}
    assert insert(org, convo, **phone, phone_alert="CONSENT_REVOKED") is None
    assert insert(org, convo, **phone, message_type="UNSUPPORTED") is None
    refused: dict[str, list[dict[str, Any]]] = {
        "messages_origin_ck": [
            {"sender_type": "BUSINESS_APP"}, {"origin": "PHONE_APP"}, {"origin": "ELSEWHERE"},
            {"origin": "PHONE_APP", "direction": "INBOUND", "sender_type": "CONTACT",
             "delivery_status": None},
        ],
        "messages_unsupported_ck": [{"message_type": "UNSUPPORTED"}],
        "messages_phone_alert_ck": [{"phone_alert": "CONSENT_REVOKED"},
                                    {**phone, "phone_alert": "OTHER"}],
        "messages_sender_user_ck": [{**phone, "sender_user_id": talk.crm.ana.pk}],
        "messages_sender_ck": [{"sender_type": "PHONE"}],
    }  # fmt: skip
    for constraint, shapes in refused.items():
        for shape in shapes:
            assert insert(org, convo, **shape) == constraint, shape
    for column in ("origin", "phone_alert", "sender_type"):  # nadie las reescribe, una a una
        with tenant_scope(ctx(org)), pytest.raises(ProgrammingError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(f"UPDATE messages SET {column} = NULL")  # noqa: S608


def test_the_checks_are_validated_and_the_column_widened(migrator: DB) -> None:
    sql = (
        "SELECT count(*) FROM pg_constraint WHERE conrelid = 'messages'::regclass AND contype = 'c'"
    )
    assert migrator.execute(sql + " AND NOT convalidated").fetchone() == (0,)
    column = "SELECT character_maximum_length FROM information_schema.columns WHERE table_name ="
    assert migrator.execute(f"{column} 'messages' AND column_name = 'sender_type'").fetchone() == (
        16,
    )


# --- Huecos de la revisión de #1345 (F7-13h) -----------------------------------------------------


def test_another_integrity_error_is_raised_not_taken_for_the_same_id(
    talk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Solo el índice único devuelve el mensaje guardado: otra regla rota no se calla."""
    org, other = talk.crm.a, coex(talk.crm.a, "100000000000006", "100000000000005")
    real = commands._open
    monkeypatch.setattr(commands, "_open", lambda *a, **k: real(a[0], a[1], a[2], other))
    with tenant_scope(webhook(org)) as scope, pytest.raises(IntegrityError):
        commands.record_echo(  # la conversación de otra cuenta: la FK compuesta lo impide
            scope, contact_id=talk.conversation.contact_id, channel_account_id=talk.account,
            external_message_id=WAMID, body="x", message_type="TEXT", provider_at=None, alert=None,
        )  # fmt: skip


def test_only_a_sending_crm_message_of_this_account_delays_an_echo(talk: SimpleNamespace) -> None:
    org = talk.crm.a
    other = coex(org, "100000000000006", "100000000000005")
    with tenant_scope(ctx(org)) as scope:
        elsewhere, _ = commands.open_conversation(
            scope, contact_id=talk.conversation.contact_id, channel_account_id=other
        )
    sending(org, elsewhere)  # el mismo cliente, `SENDING` en otra cuenta de la organización
    queued = sending(org, talk.conversation)
    with tenant_scope(ctx(org)):  # y en esta, uno aún en cola: no ha salido, no hay carrera
        Message.objects.filter(pk=queued.pk).update(delivery_status="QUEUED")
    assert run(echo()) == {"PROCESSED": 1}


def test_two_echoes_at_once_to_a_new_number_make_one_contact_and_one_thread(
    crm: SimpleNamespace,
) -> None:
    account, start, outcome = coex(crm.a), threading.Barrier(2), []

    def work(wamid: str) -> None:
        try:
            with tenant_scope(webhook(crm.a)) as scope:
                found = ChannelAccount.objects.get(pk=account)
                start.wait(timeout=10)
                outcome.append(inbound.receive_echo(scope, found, echo(wamid), race=True))
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(type(error).__name__)
        finally:
            connection.close()

    threads = [threading.Thread(target=work, args=(f"wamid.T{n}",)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert outcome == [None, None], outcome
    found = chat(crm.a)
    assert (len(found.contacts), len(found.conversations), len(found.messages)) == (1, 1, 2)
