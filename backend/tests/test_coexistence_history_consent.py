"""F7-13j2 (ADR-032 §8, D-COEX-05): la palabra de baja o de alta del historial, su cola propia y
su pasada acotada, el prefijo `hist:` reservado y el enlace desde la conversación viva.
PostgreSQL real con `crm_app`; los trozos, del simulador."""

import itertools
import time
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from apps.contacts.commands import create_contact
from apps.contacts.consents import grant_consent
from apps.contacts.models import Contact
from apps.conversations import history, inbound, ingress, tasks
from apps.conversations.models import Conversation
from core.tenancy.scope import tenant_scope
from tests import test_conversation_scopes as scopes
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER
from tests.test_coexistence_echoes import insert
from tests.test_coexistence_history import TALLY, asked, empty_copy, imported, send
from tests.test_coexistence_webhook import coex, events
from tests.test_contacts_api import real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_self_context import signed
from tests.test_webhook_ingress import deliver, force, rows

__all__ = ["asked", "channel", "real_stack"]  # las fixtures, para pytest
crm, inbox = scopes.crm, scopes.inbox
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
CONSENT = "SELECT status, source, evidence->>'message_id' FROM contact_consents"
WA = "WHATSAPP"
NUMBER2, WABA2 = "100000000000099", "100000000000098"


def convos(org: Any) -> set[str]:
    with tenant_scope(ctx(org)):
        return set(Conversation.objects.values_list("status", flat=True))


def word(text: str, at: int, n: int, **kw: Any) -> dict[str, Any]:
    return sim.chunk(sim.thread(sim.said(text, wamid=f"wamid.K{n}", at=at)), **kw)


# --- D-COEX-05 ----------------------------------------------------------------------------------


def other(chunk: dict[str, Any]) -> dict[str, int]:
    """Un trozo para la segunda cuenta de coexistencia de A (otro número y otro WABA)."""
    value = sim.numbered(history=[chunk])
    value["metadata"] = value["metadata"] | {"phone_number_id": NUMBER2}
    post(sim.signed("history", value, waba_id=WABA2))
    return ingress.process()


@pytest.mark.parametrize("how", ["one", "stop_first", "alta_first", "accounts", "accounts_back"])
def test_a_history_stop_ends_revoked_in_one_chunk_or_two_in_any_order_and_account(
    how: str, asked: SimpleNamespace, migrator: DB
) -> None:
    """Regla conservadora (F7-13j2): sin fila previa, una baja del historial queda aunque el
    cliente escribiera después un alta en el historial; un trozo o dos, en cualquier orden."""
    coex(asked.a, number=NUMBER2, waba=WABA2, history_sync_state="REQUESTED")
    stop = sim.said("STOP", wamid="wamid.K1", at=sim.AT - 900)
    alta = sim.said("alta", wamid="wamid.K2", at=sim.AT)
    first, second = (stop, alta) if how in ("stop_first", "accounts") else (alta, stop)
    if how == "one":
        assert send(sim.chunk(sim.thread(stop, alta))) == {"PROCESSED": 1}
    elif how.startswith("accounts"):
        assert send(sim.chunk(sim.thread(first))) == other(sim.chunk(sim.thread(second))) == {
            "PROCESSED": 1}  # fmt: skip
    else:
        assert send(sim.chunk(sim.thread(first), phase=int(first is stop))) == {"PROCESSED": 1}
        assert send(sim.chunk(sim.thread(second), phase=int(second is stop))) == {"PROCESSED": 1}
    (pk,) = [m.pk for m in imported(asked.a) if m.external_message_id == "hist:wamid.K1"]
    assert migrator.execute(CONSENT).fetchall() == [("REVOKED", "KEYWORD_STOP", str(pk))]
    sent = "SELECT count(*) FROM messages WHERE origin <> 'HISTORY'"
    assert migrator.execute(sent).fetchone() == (0,) and events(migrator) == ["consent.revoked"]
    migrator.execute("UPDATE webhook_ingress SET event_key = event_key || ':old'")
    assert send(sim.chunk(sim.thread(stop, alta))) == {"PROCESSED": 1}  # repetido: nada cambia
    assert migrator.execute("SELECT count(*) FROM contact_consent_events").fetchone() == (1,)


@pytest.mark.parametrize("how", ["one", "stop_first", "alta_first", "accounts", "accounts_back"])
def test_with_a_live_stop_before_the_import_any_history_stop_still_ends_revoked(
    how: str, asked: SimpleNamespace, migrator: DB
) -> None:
    """Con una baja en vivo anterior: ninguna alta del historial gana a una baja del historial,
    en un trozo o en dos, en cualquier orden o cuenta (la revisión de #1367)."""
    coex(asked.a, number=NUMBER2, waba=WABA2, history_sync_state="REQUESTED")
    now = int(time.time())
    deliver(webhooks.text_message("STOP", wamid="wamid.LIVE1", at=now - 7200))
    assert ingress.process() == {"PROCESSED": 1}
    stop = sim.said("STOP", wamid="wamid.K1", at=now - 5400)
    alta = sim.said("alta", wamid="wamid.K2", at=now - 3600)
    first, second = (stop, alta) if how in ("stop_first", "accounts") else (alta, stop)
    if how == "one":
        assert send(sim.chunk(sim.thread(stop, alta))) == {"PROCESSED": 1}
    elif how.startswith("accounts"):
        assert send(sim.chunk(sim.thread(first))) == other(sim.chunk(sim.thread(second))) == {
            "PROCESSED": 1}  # fmt: skip
    else:
        assert send(sim.chunk(sim.thread(first), phase=int(first is stop))) == {"PROCESSED": 1}
        assert send(sim.chunk(sim.thread(second), phase=int(second is stop))) == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchone()[:2] == ("REVOKED", "KEYWORD_STOP")  # type: ignore[index]


@pytest.mark.parametrize("alta_first", [True, False])
def test_a_newer_live_alta_wins_over_an_older_history_stop_in_either_order(
    alta_first: bool, asked: SimpleNamespace, migrator: DB
) -> None:
    """La última palabra del cliente es el alta en vivo: la baja más vieja del historial no la
    pisa, aunque la fila guarde como evidencia un alta importada (la revisión de #1367)."""
    now = int(time.time())
    deliver(webhooks.text_message("STOP", wamid="wamid.LIVE0", at=now - 7200))
    assert ingress.process() == {"PROCESSED": 1}
    chunks = [sim.chunk(sim.thread(sim.said("STOP", wamid="wamid.K1", at=now - 5400)), phase=1),
              sim.chunk(sim.thread(sim.said("alta", wamid="wamid.K2", at=now - 3600)))]  # fmt: skip
    first, second = chunks[::-1] if alta_first else chunks
    assert send(first) == {"PROCESSED": 1}
    deliver(webhooks.text_message("alta", wamid="wamid.LIVEA", at=now - 60))
    assert ingress.process() == {"PROCESSED": 1}
    assert send(second) == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchone()[:2] == ("GRANTED", "CUSTOMER_MESSAGE")  # type: ignore[index]


def test_a_history_stop_and_a_live_alta_of_the_same_second_end_revoked(
    asked: SimpleNamespace, migrator: DB
) -> None:
    at = int(time.time()) - 600
    deliver(webhooks.text_message("alta", wamid="wamid.LIVEA", at=at))
    assert ingress.process() == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchone()[:2] == ("GRANTED", "CUSTOMER_MESSAGE")  # type: ignore[index]
    assert send(word("STOP", at, 1)) == {"PROCESSED": 1}  # en un empate, la baja
    assert migrator.execute(CONSENT).fetchone()[:2] == ("REVOKED", "KEYWORD_STOP")  # type: ignore[index]
    assert send(word("STOP", at - 60, 2, order=2)) == {"PROCESSED": 1}
    deliver(webhooks.text_message("alta", wamid="wamid.LIVEB", at=at + 60))  # una posterior, sí
    assert ingress.process() == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchone()[:2] == ("GRANTED", "CUSTOMER_MESSAGE")  # type: ignore[index]


def test_a_history_alta_lifts_only_an_older_live_stop_and_never_with_a_clipped_time(
    asked: SimpleNamespace, migrator: DB
) -> None:
    assert send(word("alta", sim.AT, 2)) == {"PROCESSED": 1}  # sin fila: no concede
    assert migrator.execute(CONSENT).fetchall() == []
    now = int(time.time())
    deliver(webhooks.text_message("STOP", wamid="wamid.LIVE1", at=now - 7200))  # antes de importar
    assert ingress.process() == {"PROCESSED": 1}
    assert send(word("alta", now + 86400, 3, order=2)) == {"PROCESSED": 1}  # futura: recortada
    assert migrator.execute(CONSENT).fetchone()[:2] == ("REVOKED", "KEYWORD_STOP")  # type: ignore[index]
    assert send(word("alta", now - 3600, 4, order=3)) == {"PROCESSED": 1}
    (pk,) = [m.pk for m in imported(asked.a) if m.external_message_id == "hist:wamid.K4"]
    assert migrator.execute(CONSENT).fetchall() == [("GRANTED", "CUSTOMER_MESSAGE", str(pk))]
    deliver(webhooks.text_message("STOP", wamid="wamid.LIVE2", at=now - 30))  # la del revisor
    assert ingress.process() == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchone()[:2] == ("REVOKED", "KEYWORD_STOP")  # type: ignore[index]


def test_a_crm_change_after_the_history_word_is_never_overwritten(
    asked: SimpleNamespace, migrator: DB
) -> None:
    with tenant_scope(ctx(asked.a)) as scope:
        mine = create_contact(scope, display_name="Rosa", primary_phone_e164=f"+{CUSTOMER}")
        grant_consent(scope, contact_id=mine.pk, channel=WA, purpose="ALL_PROACTIVE",
                      source="AGENT_RECORDED")  # fmt: skip
    assert send(word("STOP", sim.AT, 1)) == {"PROCESSED": 1}
    assert migrator.execute(CONSENT).fetchall() == [("GRANTED", "AGENT_RECORDED", None)]


# --- Lo que el historial no hace ----------------------------------------------------------------


def test_a_deleted_contact_is_not_revived_and_a_message_without_sender_is_the_customers(
    asked: SimpleNamespace, migrator: DB
) -> None:
    with tenant_scope(ctx(asked.a)) as scope:
        gone = create_contact(scope, display_name="x", primary_phone_e164="+51900000009")
        Contact.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
    bare = {"id": "wamid.B1", "timestamp": str(sim.AT), "type": "text", "text": {"body": "Hola"}}
    by_user = sim.said("Hola", wamid="wamid.B2", phone=None, at=sim.AT + 1)
    shop = sim.said("Dime", wamid="wamid.B3", business=True, at=sim.AT + 2)
    lost = sim.thread(sim.said("Hola", wamid="wamid.B4", phone="51900000009"), phone="51900000009")
    assert send(sim.chunk(sim.thread(bare, by_user, shop), lost)) == {"PROCESSED": 1}
    found = {m.external_message_id: m.direction for m in imported(asked.a)}
    assert found == {"hist:wamid.B1": "INBOUND", "hist:wamid.B2": "INBOUND",
                     "hist:wamid.B3": "OUTBOUND"}  # fmt: skip
    audit = "SELECT metadata->>'deleted' FROM audit_logs WHERE action LIKE '%history_chunk'"
    assert migrator.execute(audit).fetchall() == [("1",)]


def test_id_limits_invisible_text_and_complete_at_exactly_100(asked: SimpleNamespace) -> None:
    longest, over = "w" * history.ID_MAX, "w" * (history.ID_MAX + 1)
    invisible = sim.said("​​", wamid="wamid.INV", at=sim.AT)
    thread = sim.thread(sim.said("a", wamid=longest), sim.said("b", wamid=over), invisible)
    assert send(sim.chunk(thread, progress=100)) == {"PROCESSED": 1}
    found = {m.external_message_id: m for m in imported(asked.a)}
    assert set(found) == {f"hist:{longest}", "hist:wamid.INV"}  # 200 con el prefijo; 201, no
    assert (found["hist:wamid.INV"].message_type, found["hist:wamid.INV"].body) == (
        "UNSUPPORTED", history.GENERIC)  # fmt: skip
    with tenant_scope(ctx(asked.a)):
        account = Conversation.objects.get().channel_account
    assert (account.history_sync_state, account.history_sync_progress) == ("COMPLETE", 100)


# --- La pasada acotada y la cola propia ---------------------------------------------------------


def test_a_long_chunk_pauses_and_resumes_without_relocking_what_it_wrote(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, locked, real = itertools.count(0, 15), list[str](), inbound._lock  # 15 s por lectura
    monkeypatch.setattr(history, "_now", lambda: next(clock))
    monkeypatch.setattr(inbound, "_lock", lambda alias, key: (locked.append(key), real(alias, key)))  # type: ignore[func-returns-value]
    phones = [f"5190000001{n}" for n in range(3)]
    post(sim.history(sim.chunk(*(sim.thread(sim.said("Hola", wamid=f"wamid.P{p}", phone=p),
                                            phone=p) for p in phones))))  # fmt: skip
    for n, phone in enumerate(phones):
        assert history.BUDGET + 15 < ingress.LEASE_SECONDS  # cada pasada, dentro de su reclamo
        done = ingress.process(history=True)
        (row,) = rows(migrator).values()
        assert done == ({"PROCESSED": 1} if n == 2 else {"FAILED": 1}), n
        assert row["attempts"] == (1 if n == 2 else 0)  # ceder no gasta un intento
        assert [k.rsplit(":", 1)[1] for k in locked] == [f"+{phone}"]  # solo el hilo nuevo
        assert migrator.execute(TALLY).fetchone()[3] == (n == 2)  # type: ignore[index]
        locked.clear()
        force(migrator, row["event_key"], "next_attempt_at = now()")
    assert migrator.execute("SELECT count(*) FROM webhook_failures").fetchone() == (0,)


def test_a_chunk_that_never_advances_spends_its_attempts_and_ends_dead(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = itertools.count(0, 25)  # ya pasado el tope antes del primer hilo
    monkeypatch.setattr(history, "_now", lambda: next(clock))
    post(sim.history(sim.chunk(sim.conversation(1))))
    migrator.execute("UPDATE webhook_ingress SET attempts = 6")
    assert ingress.process(history=True) == {"FAILED": 1}
    (row,) = rows(migrator).values()
    assert row["attempts"] == 7  # este sí lo gasta
    assert migrator.execute("SELECT reason FROM webhook_failures").fetchall() == [
        ("CHUNK_STALLED",)
    ]
    force(migrator, row["event_key"], "next_attempt_at = now()")
    assert ingress.process(history=True) == {"DEAD": 1}


def test_each_queue_claims_only_its_kind_and_a_claim_hides_the_item_from_the_other(
    asked: SimpleNamespace, migrator: DB
) -> None:
    big = sim.chunk(*(sim.conversation(n) for n in range(1, 41)))
    post(sim.history(big))
    post(sim.history(sim.chunk(sim.conversation(50), order=2)))
    deliver(webhooks.text_message("Hola", wamid="wamid.LIVE"))
    real, opened = history.receive, list[str]()
    with pytest.MonkeyPatch.context() as patch:  # la tarea en vivo nunca abre un trozo
        patch.setattr(history, "receive", lambda *a: (opened.append("x"), real(*a))[1])  # type: ignore[func-returns-value]
        assert tasks.process_webhook_ingress() == {"PROCESSED": 1}  # solo el entrante
        assert opened == [] and convos(asked.a) == {"PENDING"}  # la viva, sin historial
        deliver(webhooks.text_message("Otra", wamid="wamid.LIVE2"))
        assert tasks.process_history_ingress() == {"PROCESSED": 1}  # un trozo, nada vivo
    assert sorted((r["kind"], r["status"]) for r in rows(migrator).values()) == [
        ("history", "PROCESSED"), ("history", "RECEIVED"), ("message", "PROCESSED"),
        ("message", "RECEIVED")]  # fmt: skip
    assert tasks.process_history_ingress() == {"PROCESSED": 1}
    assert tasks.process_history_ingress() == {}  # solo queda lo vivo: nunca lo toma
    assert tasks.process_webhook_ingress() == {"PROCESSED": 1}
    post(sim.history(sim.chunk(sim.conversation(2), order=2)))
    assert [c.kind for c in ingress.claim(5)] == ["history"]  # la función anterior (despliegue)
    assert ingress.claim(5, history=True) == ingress.claim(5, history=False) == []  # reclamado
    migrator.execute("UPDATE webhook_ingress SET claimed_until = now() - interval '1 second'"
                     " WHERE status = 'PROCESSING'")  # fmt: skip
    assert [c.kind for c in ingress.claim(5, history=True)] == ["history"]
    assert ingress.claim(5) == []  # y al revés
    routes, beat = settings.CELERY_TASK_ROUTES, settings.CELERY_BEAT_SCHEDULE
    assert routes["conversations.process_history_ingress"] == {"queue": "media"}
    assert beat["conversations.process_history_ingress"]["options"] == {"expires": 15}


def test_the_guard_looks_up_live_messages_by_index_not_by_scanning_the_history(
    asked: SimpleNamespace, migrator: DB
) -> None:
    """F7-13j2: la comprobación de `messages_history_guard` («nada vivo en la conversación») usa el
    índice parcial de lo vivo: no recorre los miles de mensajes importados de la conversación."""
    said = [sim.said(f"m{i}", wamid=f"wamid.G{i}", at=sim.AT - 9000 + i) for i in range(2000)]
    assert send(sim.chunk(sim.thread(*said))) == {"PROCESSED": 1}
    migrator.execute("ANALYZE messages")
    with tenant_scope(ctx(asked.a)), connection.cursor() as cursor:
        past = Conversation.objects.get()
        cursor.execute(
            "EXPLAIN (ANALYZE, COSTS OFF) SELECT 1 FROM public.messages m WHERE m.conversation_id"
            " = %s AND m.organization_id = %s AND m.origin <> 'HISTORY'"
            " AND m.direction <> 'INTERNAL'", [past.pk, asked.a],
        )  # fmt: skip
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert "messages_live_conversation_idx" in plan and "Rows Removed by Filter" not in plan, plan


# --- `hist:` reservado --------------------------------------------------------------------------


def test_a_live_id_in_the_history_space_is_refused_by_the_parser_and_the_database(
    asked: SimpleNamespace, migrator: DB
) -> None:
    deliver(webhooks.text_message("Hola", wamid="hist:wamid.Z"))
    post(webhooks.status_delivery("hist:wamid.Z", "read"))
    post(sim.echoes(sim.echo(wamid="hist:wamid.E")))
    assert rows(migrator) == {}
    post(sim.echoes(sim.echo("revoke", wamid="wamid.R", target="hist:wamid.Z")))
    assert ingress.process() == {"IGNORED": 1}
    assert [r["ignored_reason"] for r in rows(migrator).values()] == ["BAD_CHANGE"]
    deliver(webhooks.text_message("Hola", wamid="wamid.OK"))
    assert ingress.process() == {"PROCESSED": 1}
    with tenant_scope(ctx(asked.a)):
        live = Conversation.objects.get()
    assert insert(asked.a, live, external_message_id="hist:wamid.Q") == "messages_hist_prefix_ck"
    for live_shape in ({}, {"external_message_id": "wamid.Q2"},  # lo que escribe la imagen anterior
                  {"origin": "PHONE_APP", "sender_type": "BUSINESS_APP", "external_message_id":
                   "wamid.Q3"}):  # fmt: skip
        assert insert(asked.a, live, **live_shape) is None, live_shape
    mine = empty_copy(asked.a, live)  # y su historial, en la conversación del historial
    shape: dict[str, Any] = {"origin": "HISTORY", "direction": "INBOUND", "sender_type": "CONTACT",
             "delivery_status": None, "external_message_id": "hist:wamid.Q4"}  # fmt: skip
    assert insert(asked.a, mine, **shape) is None
    assert insert(asked.a, live, **shape | {"external_message_id": "hist:w5"}) == (
        "messages_history_guard")  # fmt: skip


# --- El enlace desde la conversación viva ---------------------------------------------------------


def test_the_live_chat_links_the_history_only_for_who_sees_both(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    base = "/api/v1/o/org-a/conversations/"
    live = inbox.convs["vera"]
    with tenant_scope(ctx(inbox.a)):
        convo = Conversation.objects.get(pk=live)
    past = empty_copy(inbox.a, convo).pk
    migrator.execute("ALTER TABLE messages DISABLE TRIGGER messages_history_guard")
    try:  # la cuenta de prueba no es de coexistencia: solo aquí, la fila a mano
        migrator.execute(
            "INSERT INTO messages (id, organization_id, conversation_id, channel_account_id,"
            " origin, direction, sender_type, message_type, body, external_message_id,"
            " created_at, dispatch_attempts) SELECT gen_random_uuid(), organization_id, id,"
            " channel_account_id, 'HISTORY', 'INBOUND', 'CONTACT', 'TEXT', 'x', 'hist:w', now(),"
            " 0 FROM conversations WHERE id = %s", [past],
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE messages ENABLE TRIGGER messages_history_guard")
    vera, ana = signed(inbox.vera), signed(inbox.ana)
    assert vera.get(f"{base}{live}/").json()["history_conversation_id"] == str(past)
    assert vera.get(f"{base}{past}/").json()["history_conversation_id"] is None  # ella misma
    with tenant_scope(ctx(inbox.a)):
        Conversation.objects.filter(pk=past).update(assigned_user_id=inbox.sam.pk)
    assert vera.get(f"{base}{live}/").json()["history_conversation_id"] is None  # no la ve
    assert ana.get(f"{base}{live}/").json()["history_conversation_id"] == str(past)
    assert vera.get(f"{base}{inbox.convs['sam']}/").status_code == 404  # sin la viva, nada
