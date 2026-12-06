"""F7-13j (ADR-032 §8, E2 de D-COEX-02): el historial de la coexistencia se importa solo en la
cuenta que lo pidió, en una conversación propia cerrada, sin duplicados, sin ventanas, sin colas,
sin IA ni avisos. PostgreSQL real con `crm_app`, también con conexiones a la vez; nada llama a
Meta: los trozos los firma el simulador."""

import logging
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.db import IntegrityError, ProgrammingError, connection, transaction

from apps.contacts.models import Contact
from apps.conversations import history, ingress, selectors
from apps.conversations.models import ChannelAccount, Conversation, HistoryChunk, Message
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import BSUID, CUSTOMER, PHONE_NUMBER_ID, WABA_ID
from tests.test_coexistence_echoes import insert, talk
from tests.test_coexistence_webhook import coex, events
from tests.test_contacts_api import crm, real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import deliver, force, rows

__all__ = ["channel", "crm", "real_stack", "talk"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
SAID = "Mi DNI es 12345678"  # nunca en un registro ni en la auditoría
TALLY = (
    "SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM contacts),"
    " (SELECT count(*) FROM conversations), (SELECT count(*) FROM history_chunks)"
)


def send(*chunks: dict[str, Any]) -> dict[str, int]:
    post(sim.history(*chunks))
    return ingress.process()


def account(org: UUID, pk: UUID) -> ChannelAccount:
    with tenant_scope(ctx(org)):
        found: ChannelAccount = ChannelAccount.objects.get(pk=pk)
        return found


def ordered(messages: list[Message]) -> bool:
    stamps = [m.provider_timestamp.timestamp() for m in messages if m.provider_timestamp]
    return len(stamps) == len(messages) and stamps == sorted(stamps)


def imported(org: UUID) -> list[Message]:
    with tenant_scope(ctx(org)):
        return list(Message.objects.filter(origin="HISTORY").order_by("id"))


def customer(phone: str, n: int, *more: dict[str, Any]) -> dict[str, Any]:
    question = sim.said(f"Pregunta {n}", wamid=f"wamid.H{phone}{n}", phone=phone, at=sim.AT - n)
    return sim.thread(question, *more, phone=phone)


@pytest.fixture
def asked(orgs: dict[str, UUID]) -> SimpleNamespace:
    """A, en coexistencia y con el historial pedido (lo pondrá el alta de #1322 con un Owner)."""
    return SimpleNamespace(a=orgs["A"], b=orgs["B"], account=coex(orgs["A"],
                           history_sync_state="REQUESTED"))  # fmt: skip


# --- La puerta: sin historial pedido, nada se importa ------------------------------------------


@pytest.mark.parametrize("state", ["NOT_REQUESTED", "EXPIRED", "DECLINED"])
def test_history_is_never_imported_for_an_account_that_did_not_ask_for_it(
    state: str, orgs: dict[str, UUID], migrator: DB
) -> None:
    mine = coex(orgs["A"], history_sync_state=state)
    assert send(sim.chunk(sim.conversation(1))) == {"IGNORED": 1}
    (row,) = rows(migrator).values()
    assert (row["ignored_reason"], row["payload"]) == ("NOT_AUTHORIZED", None)  # vaciado
    assert migrator.execute(TALLY).fetchone() == (0, 0, 0, 0) and events(migrator) == []
    assert (account(orgs["A"], mine).history_sync_state, account(orgs["A"], mine).version) == (
        state, 1,
    )  # fmt: skip


def test_an_account_deleted_mid_import_is_stopped_by_the_database(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = history.create_contact  # type: ignore[attr-defined]

    def deleted_meanwhile(*args: Any, **kwargs: Any) -> Contact:
        migrator.execute("UPDATE channel_accounts SET deleted_at = now()")
        return real(*args, **kwargs)

    monkeypatch.setattr(history, "create_contact", deleted_meanwhile)
    assert send(sim.chunk(customer("51900000002", 1))) == {"FAILED": 1}  # el disparador: 23514
    migrator.execute("UPDATE webhook_ingress SET next_attempt_at = now()")
    assert ingress.process() == {"IGNORED": 1}
    assert {r["ignored_reason"] for r in rows(migrator).values()} == {"UNKNOWN_NUMBER"}
    assert migrator.execute(TALLY).fetchone() == (0, 0, 0, 0)


# --- Lo importado: otra conversación, cerrada, sin ventana, sin IA ni avisos -------------------


def test_a_chunk_becomes_one_closed_conversation_per_customer_with_nothing_else_moving(
    asked: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    statuses = [sim.said(f"R{s}", wamid=f"wamid.R{s}", business=True, status=s, at=sim.AT + i)
                for i, s in enumerate(sim.STATUSES)]  # fmt: skip
    first = sim.thread(
        sim.said(SAID, wamid="wamid.Q1", at=sim.AT - 10), *statuses,
        sim.said("", wamid="wamid.M1", kind="media_placeholder", at=sim.AT + 50),
        sim.said("x", wamid=" mal", at=sim.AT),  # un id que no vale: solo ese mensaje
    )  # fmt: skip
    nobody = sim.thread(sim.said("Hola", wamid="wamid.NP", phone=None), phone=None)
    assert send(sim.chunk(first, customer("51900000002", 1), nobody, progress=40)) == {
        "PROCESSED": 1
    }
    with tenant_scope(ctx(asked.a)):
        people = {c.primary_phone_e164: c for c in Contact.objects.all()}
        convos = list(Conversation.objects.order_by("number"))
    assert sorted(people) == [f"+{CUSTOMER}", "+51900000002"]  # el hilo sin teléfono, no
    assert {(c.source, c.display_name == p) for p, c in people.items()} == {("IMPORT", True)}
    shape = {(c.status, c.last_inbound_at, c.assigned_user_id, c.awaiting_reply_since)
             for c in convos}  # fmt: skip
    assert shape == {("CLOSED", None, None, None)} and len(convos) == 2
    found = {m.external_message_id: m for m in imported(asked.a)}
    assert set(found) == set(["wamid.Q1", *(f"wamid.R{s}" for s in sim.STATUSES),
                                    "wamid.M1", "wamid.H519000000021"])  # fmt: skip
    question = found["wamid.Q1"]
    assert (question.direction, question.sender_type, question.body) == ("INBOUND", "CONTACT", SAID)
    assert {s: (found[f"wamid.R{s}"].sender_type, found[f"wamid.R{s}"].delivery_status)
            for s in sim.STATUSES} == {
        "DELIVERED": ("BUSINESS_APP", "DELIVERED"), "ERROR": ("BUSINESS_APP", "FAILED"),
        "PENDING": ("BUSINESS_APP", "SENT"), "PLAYED": ("BUSINESS_APP", "READ"),
        "READ": ("BUSINESS_APP", "READ"), "SENT": ("BUSINESS_APP", "SENT"),
    }  # fmt: skip
    assert found["wamid.RERROR"].provider_error_code == "PROVIDER_REJECTED"
    media = found["wamid.M1"]
    assert (media.message_type, media.body) == (
        "UNSUPPORTED",
        "Archivo del historial, no disponible",
    )
    assert ordered([m for m in imported(asked.a) if m.conversation_id == question.conversation_id])
    assert events(migrator) == []  # ni IA, ni automatizaciones, ni pantalla, ni avisos
    seen = account(asked.a, asked.account)
    assert (seen.history_sync_state, seen.history_sync_progress) == ("IN_PROGRESS", 40)
    audit = migrator.execute(
        "SELECT metadata::text FROM audit_logs WHERE action = 'channel_account.history_chunk'"
    ).fetchall()
    assert len(audit) == 1 and '"no_phone": 1' in audit[0][0] and '"skipped": 1' in audit[0][0]
    assert "meta.webhook.history_no_phone" in caplog.text  # la métrica de #1344
    for private in (SAID, CUSTOMER, BSUID, "Pregunta"):
        assert private not in audit[0][0] and private not in caplog.text, private
    with tenant_scope(ctx(asked.b)):
        assert not Message.objects.exists() and not Contact.objects.exists()


def test_the_live_conversation_keeps_its_window_state_and_seller_and_a_live_id_is_not_repeated(
    talk: SimpleNamespace, migrator: DB
) -> None:
    org = talk.crm.a
    migrator.execute("UPDATE channel_accounts SET history_sync_state = 'REQUESTED'")
    with tenant_scope(ctx(org)):
        before = Conversation.objects.get(pk=talk.conversation.pk)
        window = selectors.messaging_decision(before).as_json() | {"evaluated_at": 0}
    migrator.execute("DELETE FROM outbox_events")
    live_too = sim.said("Hola", wamid="wamid.IN1", at=sim.AT)  # llegó también en vivo
    assert send(sim.chunk(sim.thread(live_too, sim.said(SAID, wamid="wamid.OLD1")))) == {
        "PROCESSED": 1
    }
    with tenant_scope(ctx(org)):
        after = Conversation.objects.get(pk=talk.conversation.pk)
        assert selectors.messaging_decision(after).as_json() | {"evaluated_at": 0} == window
        old = Conversation.objects.exclude(pk=after.pk).get()
        assert Message.objects.filter(external_message_id="wamid.IN1").count() == 1
    fields = ("status", "assigned_user_id", "assignment_version", "last_inbound_at",
              "last_message_at", "awaiting_reply_since", "version")  # fmt: skip
    assert [getattr(after, f) for f in fields] == [getattr(before, f) for f in fields]
    assert (old.contact_id, old.status) == (before.contact_id, "CLOSED")
    assert [m.external_message_id for m in imported(org)] == ["wamid.OLD1"]
    assert events(migrator) == []
    deliver(webhooks.text_message("Sigo aquí", wamid="wamid.IN2"))  # lo nuevo, a la viva
    assert ingress.process() == {"PROCESSED": 1}
    with tenant_scope(ctx(org)):
        assert Message.objects.get(external_message_id="wamid.IN2").conversation_id == after.pk


# --- Orden, repeticiones y concurrencia: el mismo resultado ------------------------------------


def test_chunks_out_of_order_and_repeated_wait_a_bounded_time_and_end_the_same(
    asked: SimpleNamespace, migrator: DB
) -> None:
    for sent in sim.phased():  # (1, 2) llega primero; (1, 1), dos veces
        post(sent)
    assert ingress.process() == {"FAILED": 1, "PROCESSED": 3}
    waiting = [r for r in rows(migrator).values() if r["status"] == "FAILED"]
    assert [r["event_key"].split(":")[3:5] for r in waiting] == [["1", "2"]]
    assert migrator.execute(
        "SELECT reason FROM webhook_failures"
    ).fetchall() == [("CHUNK_WAIT",)]  # fmt: skip
    force(migrator, waiting[0]["event_key"], "next_attempt_at = now()")
    assert ingress.process() == {"PROCESSED": 1}  # su anterior ya está
    found = imported(asked.a)
    assert len(found) == 8 and len({m.conversation_id for m in found}) == 1
    assert ordered(found)  # el chat ordena por id: la hora de cada mensaje, no la de llegada
    seen = account(asked.a, asked.account)
    assert (seen.history_sync_state, seen.history_sync_progress) == ("COMPLETE", 100)
    lone = sim.chunk(sim.conversation(7, phase=2), phase=2, order=5, progress=90)
    post(sim.history(lone))
    for attempt in range(1, history.WAIT_ATTEMPTS + 1):  # el plazo: después se importa igual
        assert ingress.process() == {"FAILED": 1}, attempt
        migrator.execute("UPDATE webhook_ingress SET next_attempt_at = now()"
                         " WHERE status = 'FAILED'")  # fmt: skip
    assert ingress.process() == {"PROCESSED": 1}
    seen = account(asked.a, asked.account)  # el progreso nunca baja ni el estado retrocede
    assert (seen.history_sync_state, seen.history_sync_progress) == ("COMPLETE", 100)
    tally = migrator.execute(TALLY).fetchone()
    item = ingress.Claimed(UUID(int=1), "history", WABA_ID, PHONE_NUMBER_ID, lone, 9)
    assert history.receive(ctx(asked.a), asked.account, "history", lone, 9) == ("PROCESSED", None)
    assert ingress.route(item)[0] == "PROCESSED"  # otra entrega del mismo trozo, otra clave
    assert migrator.execute(TALLY).fetchone() == tally


def test_two_workers_with_the_same_chunk_at_once_write_it_once(asked: SimpleNamespace) -> None:
    chunk = sim.chunk(*(customer(f"5190000{n:04d}", n) for n in range(1, 30)))
    start, outcome = threading.Barrier(2), list[object]()

    def work() -> None:
        try:
            start.wait(timeout=10)
            outcome.append(history.receive(ctx(asked.a), asked.account, "history", chunk, 1))
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(type(error).__name__)
        finally:
            connection.close()

    workers = [threading.Thread(target=work) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=120)
    assert outcome == [("PROCESSED", None)] * 2, outcome
    with tenant_scope(ctx(asked.a)):
        assert Contact.objects.count() == Conversation.objects.count() == 29
        assert Message.objects.count() == HistoryChunk.objects.count() * 29 == 29


# --- Topes: miles de mensajes en tiempo, lo absurdo fuera, contactos acotados -------------------


def test_thousands_of_messages_import_within_a_task_and_an_oversized_chunk_is_refused(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = [customer(f"5191{n:07d}", n, *(sim.said(f"R{k}", wamid=f"wamid.B{n}.{k}",
            business=True, at=sim.AT + k) for k in range(9))) for n in range(400)]  # fmt: skip
    clock = iter(range(10**6))  # cada hilo «tarda» un segundo: la pasada se corta y sigue
    monkeypatch.setattr(history, "_now", lambda: float(next(clock)))
    monkeypatch.setattr(history, "BUDGET", 150.0)
    assert send(sim.chunk(*many)) == {"FAILED": 1}  # `RATE_LIMITED`: sin gastar un intento
    assert migrator.execute(TALLY).fetchone()[3] == 0  # type: ignore[index]  # sin terminar
    monkeypatch.setattr(history, "_now", time.monotonic)
    monkeypatch.setattr(history, "BUDGET", 20.0)
    for _ in range(10):  # cada pasada, dentro del reclamo de la tarea; sigue donde quedó
        migrator.execute("UPDATE webhook_ingress SET next_attempt_at = now()")
        began = time.monotonic()
        done = ingress.process()
        assert time.monotonic() - began < ingress.LEASE_SECONDS
        if done == {"PROCESSED": 1}:
            break
        assert done == {"FAILED": 1}
    assert migrator.execute(TALLY).fetchone() == (4000, 400, 400, 1)
    monkeypatch.setattr(history, "MESSAGES_MAX", 3)
    assert send(sim.chunk(sim.conversation(1), sim.conversation(2), order=2)) == {"IGNORED": 1}
    assert {r["ignored_reason"] for r in rows(migrator).values()} == {None, "CHUNK_TOO_LARGE"}
    monkeypatch.setattr(history, "MESSAGES_MAX", 30_000)
    monkeypatch.setattr(history, "THREADS_MAX", 1)
    assert send(sim.chunk(sim.conversation(3), customer("51900000009", 1), order=3)) == {
        "IGNORED": 1
    }
    assert migrator.execute(TALLY).fetchone() == (4000, 400, 400, 1)


def test_new_contacts_stop_at_the_import_cap_and_known_ones_still_import(
    asked: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "CONTACTS_MAX", 2)
    assert send(sim.chunk(customer("51900000002", 1), customer("51900000003", 1))) == {
        "PROCESSED": 1
    }
    later = sim.chunk(customer("51900000004", 2), customer("51900000002", 2), order=2)
    assert send(later) == {"PROCESSED": 1}
    with tenant_scope(ctx(asked.a)):
        assert sorted(Contact.objects.values_list("primary_phone_e164", flat=True)) == [
            "+51900000002", "+51900000003",
        ]  # fmt: skip
        assert Message.objects.count() == 3  # el conocido, sí; el nuevo, no
        made = HistoryChunk.objects.order_by("chunk_order").values_list("contacts", flat=True)
        assert list(made) == [2, 0]


# --- El rechazo del negocio -------------------------------------------------------------------


def test_a_refusal_leaves_declined_once_and_only_where_history_was_asked_for(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.declined())
    assert ingress.process() == {"PROCESSED": 1}
    seen = account(asked.a, asked.account)
    assert (seen.history_sync_state, seen.history_sync_progress) == ("DECLINED", 0)
    assert migrator.execute(
        "SELECT changes::text FROM audit_logs WHERE action = 'channel_account.history_declined'"
    ).fetchall() == [('{"history_sync_state": ["REQUESTED", "DECLINED"]}',)]  # fmt: skip
    assert history.receive(ctx(asked.a), asked.account, "history_declined",
                           {"errors": [{"code": 2593109}]}, 1) == ("PROCESSED", None)  # fmt: skip
    assert send(sim.chunk(sim.conversation(1))) == {"IGNORED": 1}  # rechazado: nada entra
    other = {"errors": [{"code": 131000}]}  # otro error: nada cambia
    assert history.receive(ctx(asked.a), asked.account, "history_declined", other, 1) == (
        "IGNORED", "HISTORY_ERROR",
    )  # fmt: skip
    migrator.execute("UPDATE channel_accounts SET history_sync_state = 'NOT_REQUESTED'")
    refusal = {"errors": [{"code": 2593109}]}
    assert history.receive(ctx(asked.a), asked.account, "history_declined", refusal, 1) == (
        "IGNORED", "NOT_AUTHORIZED",
    )  # fmt: skip
    assert account(asked.a, asked.account).history_sync_state == "NOT_REQUESTED"


# --- La base protege lo que la aplicación promete -----------------------------------------------


def test_the_database_keeps_history_out_of_live_and_unasked_conversations(
    talk: SimpleNamespace, migrator: DB
) -> None:
    org, convo = talk.crm.a, talk.conversation
    shape = {"origin": "HISTORY", "direction": "INBOUND", "sender_type": "CONTACT",
             "delivery_status": None}  # fmt: skip
    migrator.execute("UPDATE channel_accounts SET history_sync_state = 'REQUESTED'")
    assert insert(org, convo, **shape) == "messages_history_guard"  # la conversación viva
    migrator.execute("UPDATE conversations SET status = 'CLOSED', closed_at = now()"
                     " WHERE id = %s", [convo.pk])  # fmt: skip
    for state in ("NOT_REQUESTED", "DECLINED", "EXPIRED"):  # sin pedir, tampoco en una cerrada
        migrator.execute("UPDATE channel_accounts SET history_sync_state = %s", [state])
        assert insert(org, convo, **shape) == "messages_history_guard", state
    migrator.execute("UPDATE channel_accounts SET history_sync_state = 'IN_PROGRESS'")
    for wrong in (
        {"sender_type": "SYSTEM", "direction": "OUTBOUND", "delivery_status": "SENT"},
        {"direction": "INTERNAL", "sender_type": "SYSTEM", "message_type": "NOTE"},
    ):
        assert insert(org, convo, **shape | wrong) == "messages_history_guard", wrong
    assert insert(org, convo, **shape) is None
    assert insert(talk.crm.b, convo, **shape) is not None  # otra organización: ni la ve
    migrator.execute("UPDATE channel_accounts SET deleted_at = now()")
    assert insert(org, convo, **shape) == "messages_history_guard"


def test_the_history_state_is_coexistence_only_and_the_chunks_are_insert_only(
    asked: SimpleNamespace, migrator: DB
) -> None:
    assert send(sim.chunk(sim.conversation(1))) == {"PROCESSED": 1}
    plain = account_cloud = coex(asked.b, number="100000000000099", waba="100000000000098")
    migrator.execute("UPDATE channel_accounts SET connection_mode = 'CLOUD_API',"
                     " coexistence_onboarded_at = NULL WHERE id = %s", [plain])  # fmt: skip
    with tenant_scope(ctx(asked.b)):
        assert not HistoryChunk.objects.exists()  # RLS: lo de A no se ve desde B
        with pytest.raises(IntegrityError) as refused, transaction.atomic():
            ChannelAccount.objects.filter(pk=account_cloud).update(history_sync_state="REQUESTED")
    cause: Any = refused.value.__cause__
    assert cause.diag.constraint_name == "channel_accounts_history_ck"  # como `crm_app`
    for sql in ("UPDATE history_chunks SET progress = 1", "DELETE FROM history_chunks"):
        with tenant_scope(ctx(asked.a)), pytest.raises(ProgrammingError) as denied:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
        assert getattr(denied.value.__cause__, "sqlstate", None) == "42501", sql
