"""F7-13j5 (ADR-032 §8, D-COEX-05): los pendientes de la revisión de #1367 en la importación del
historial. Los empates del mismo segundo, las ramas sin prueba (las notas en el disparador, la
cuenta en `history_conversation_id`, la cola del rechazo), los hilos que se saltan sin gastar la
pasada, las cifras de todo el trozo y la dirección por el número de la cuenta. PostgreSQL real con
`crm_app`; los trozos, del simulador; el reloj de la pasada, inyectado."""

import itertools
import time
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from django.utils import timezone

from apps.contacts.commands import create_contact
from apps.contacts.models import Contact
from apps.conversations import history, inbound, ingress
from apps.conversations.models import ChannelAccount, Conversation, HistoryChunk
from core.tenancy.scope import tenant_scope
from tests import test_conversation_scopes as scopes
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER, DISPLAY_NUMBER
from tests.test_coexistence_echoes import insert
from tests.test_coexistence_history import asked, empty_copy, imported, send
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
AUDIT = "SELECT metadata FROM audit_logs WHERE action = 'channel_account.history_chunk'"


def word(text: str, at: int, n: int, **kw: Any) -> dict[str, Any]:
    return sim.chunk(sim.thread(sim.said(text, wamid=f"wamid.K{n}", at=at)), **kw)


def live(text: str, at: int, wamid: str) -> None:
    deliver(webhooks.text_message(text, wamid=wamid, at=at))
    assert ingress.process() == {"PROCESSED": 1}


def consent(migrator: DB) -> tuple[Any, ...]:
    return migrator.execute(CONSENT).fetchone()  # type: ignore[return-value]


def pk_of(org: Any, wamid: str) -> str:
    (pk,) = [m.pk for m in imported(org) if m.external_message_id == f"hist:{wamid}"]
    return str(pk)


# --- 1. Los empates del mismo segundo (D-COEX-05) ----------------------------------------------


def test_a_history_stop_then_a_live_alta_of_the_same_second_stays_revoked(
    asked: SimpleNamespace, migrator: DB
) -> None:
    at = int(time.time()) - 600
    assert send(word("STOP", at, 1)) == {"PROCESSED": 1}
    assert consent(migrator) == ("REVOKED", "KEYWORD_STOP", pk_of(asked.a, "wamid.K1"))
    live("alta", at, "wamid.LIVEA")  # en un empate, la baja
    assert consent(migrator) == ("REVOKED", "KEYWORD_STOP", pk_of(asked.a, "wamid.K1"))
    live("alta", at + 1, "wamid.LIVEB")  # un segundo después, sí
    assert consent(migrator)[:2] == ("GRANTED", "CUSTOMER_MESSAGE")


def test_a_live_stop_and_a_history_alta_of_the_same_second_stay_revoked(
    asked: SimpleNamespace, migrator: DB
) -> None:
    at = int(time.time()) - 600
    live("STOP", at, "wamid.LIVE1")
    assert send(word("alta", at, 1)) == {"PROCESSED": 1}  # en un empate, la baja
    assert consent(migrator)[:2] == ("REVOKED", "KEYWORD_STOP")
    assert send(word("alta", at + 1, 2, order=2)) == {"PROCESSED": 1}  # un segundo después, sí
    assert consent(migrator) == ("GRANTED", "CUSTOMER_MESSAGE", pk_of(asked.a, "wamid.K2"))


# --- 2. Las ramas sin prueba --------------------------------------------------------------------


def test_a_note_in_the_history_conversation_does_not_block_the_next_chunk(
    asked: SimpleNamespace,
) -> None:
    assert send(sim.chunk(sim.conversation(1))) == {"PROCESSED": 1}
    with tenant_scope(ctx(asked.a)):
        past = Conversation.objects.get()
    note = {"direction": "INTERNAL", "sender_type": "SYSTEM", "delivery_status": None,
            "message_type": "NOTE"}  # fmt: skip
    assert insert(asked.a, past, **note) is None
    assert send(sim.chunk(sim.conversation(2), order=2)) == {"PROCESSED": 1}
    with tenant_scope(ctx(asked.a)):
        assert Conversation.objects.count() == 1
    assert len(imported(asked.a)) == 4  # los dos hilos, en la misma conversación del historial


def test_a_refusal_is_claimed_only_by_the_history_queue(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.declined())
    assert ingress.process(history=False) == {}
    assert [r["status"] for r in rows(migrator).values()] == ["RECEIVED"]
    assert ingress.process(history=True) == {"PROCESSED": 1}
    with tenant_scope(ctx(asked.a)):
        assert ChannelAccount.objects.get(pk=asked.account).history_sync_state == "DECLINED"


def test_the_live_chat_never_links_the_history_of_another_account(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    """El mismo contacto, con historial en otra cuenta que el Owner sí ve: el enlace es `null`
    por la cuenta, no por el alcance; el de la misma cuenta, sí."""
    base, mine = "/api/v1/o/org-a/conversations/", inbox.convs["vera"]
    with tenant_scope(ctx(inbox.a)):
        convo = Conversation.objects.get(pk=mine)
        other = ChannelAccount.objects.create(
            platform="SANDBOX", name="Otra", external_account_id=f"o-{inbox.a}"
        )
    elsewhere = empty_copy(inbox.a, convo)
    with tenant_scope(ctx(inbox.a)):
        Conversation.objects.filter(pk=elsewhere.pk).update(channel_account_id=other.pk)
    migrator.execute("ALTER TABLE messages DISABLE TRIGGER messages_history_guard")
    try:  # la cuenta de prueba no es de coexistencia: solo aquí, la fila a mano
        migrator.execute(
            "INSERT INTO messages (id, organization_id, conversation_id, channel_account_id,"
            " origin, direction, sender_type, message_type, body, external_message_id,"
            " created_at, dispatch_attempts) SELECT gen_random_uuid(), organization_id, id,"
            " channel_account_id, 'HISTORY', 'INBOUND', 'CONTACT', 'TEXT', 'x', 'hist:w', now(),"
            " 0 FROM conversations WHERE id = %s", [elsewhere.pk],
        )  # fmt: skip
    finally:
        migrator.execute("ALTER TABLE messages ENABLE TRIGGER messages_history_guard")
    ana = signed(inbox.ana)
    assert ana.get(f"{base}{elsewhere.pk}/").status_code == 200  # la ve
    assert ana.get(f"{base}{mine}/").json()["history_conversation_id"] is None


# --- 3. Los hilos que se saltan no gastan la pasada ni cuentan como avance ----------------------


def skipped(asked: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Dos teléfonos de contactos borrados, tres nuevos sin sitio en el tope (0) y uno conocido."""
    monkeypatch.setattr(history, "CONTACTS_MAX", 0)
    with tenant_scope(ctx(asked.a)) as scope:
        for phone in ("+51900000011", "+51900000012"):
            gone = create_contact(scope, display_name="x", primary_phone_e164=phone)
            Contact.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
        create_contact(scope, display_name="Rosa", primary_phone_e164="+51900000019")
    return [f"519000000{n}" for n in (11, 12, 13, 14, 15, 19)]


def test_skipped_threads_take_no_lock_and_burn_no_budget(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cada bloqueo de un teléfono «cuesta» 15 s del reloj inyectado: antes, los cinco hilos
    saltados agotaban la pasada sin escribir nada (`CHUNK_STALLED` y, al final, `DEAD`)."""
    phones, clock, locked = skipped(asked, monkeypatch), [0.0], list[str]()
    monkeypatch.setattr(history, "_now", lambda: clock[0])

    def lock(alias: str, key: str) -> None:
        clock[0] += 15
        locked.append(key.rsplit(":", 1)[1])
        real(alias, key)

    real = inbound._lock
    monkeypatch.setattr(inbound, "_lock", lock)
    threads = [sim.thread(sim.said("Hola", wamid=f"wamid.S{p}", phone=p), phone=p) for p in phones]
    assert send(sim.chunk(*threads)) == {"PROCESSED": 1}
    assert locked == ["+51900000019"]  # solo el hilo que se escribe
    (figures,) = migrator.execute(AUDIT).fetchone()  # type: ignore[misc]
    assert (figures["deleted"], figures["contact_cap"], figures["threads"]) == (2, 3, 1)
    assert figures["contacts"] == 0  # Rosa ya existía: el historial no la creó
    assert [m.external_message_id for m in imported(asked.a)] == ["hist:wamid.S51900000019"]


def test_a_skipped_thread_is_not_progress_so_a_stuck_pass_still_spends_an_attempt(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin avance real, la pasada gasta un intento aunque haya hilos saltados: nunca cede para
    siempre con `RATE_LIMITED`."""
    phones = skipped(asked, monkeypatch)
    clock = itertools.count(0, 25)  # ya pasado el tope antes del primer hilo que se escribe
    monkeypatch.setattr(history, "_now", lambda: next(clock))
    threads = [sim.thread(sim.said("Hola", wamid=f"wamid.S{p}", phone=p), phone=p) for p in phones]
    post(sim.history(sim.chunk(*threads)))
    assert ingress.process(history=True) == {"FAILED": 1}
    (row,) = rows(migrator).values()
    assert row["attempts"] == 1
    assert migrator.execute("SELECT reason FROM webhook_failures").fetchall() == [
        ("CHUNK_STALLED",)
    ]


# --- 4. Las cifras de todo el trozo -------------------------------------------------------------


def test_a_chunk_written_in_three_passes_audits_the_whole_chunk(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = itertools.count(0, 15)  # un hilo por pasada
    monkeypatch.setattr(history, "_now", lambda: next(clock))
    phones = [f"5190000002{n}" for n in range(3)]
    live("Hola", int(time.time()) - 60, "wamid.LIVE0")  # llegó en vivo: no es del historial
    said = [sim.thread(sim.said("Hola", wamid=f"wamid.F{p}", phone=p),
                       *([sim.said("Hola", wamid="wamid.LIVE0")] if p == phones[0] else []),
                       phone=p) for p in phones]  # fmt: skip
    post(sim.history(sim.chunk(*said)))
    for n in range(3):
        assert ingress.process(history=True) == ({"PROCESSED": 1} if n == 2 else {"FAILED": 1})
        (row,) = [r for r in rows(migrator).values() if r["kind"] == "history"]
        force(migrator, row["event_key"], "next_attempt_at = now()")
    with tenant_scope(ctx(asked.a)):
        chunk = HistoryChunk.objects.get()
    assert (chunk.threads, chunk.messages, chunk.contacts) == (3, 3, 3)
    (figures,) = migrator.execute(AUDIT).fetchone()  # type: ignore[misc]
    assert {k: figures[k] for k in ("threads", "messages", "contacts")} == {
        "threads": 3, "messages": 3, "contacts": 3}  # fmt: skip


# --- 5. La dirección, con el número de la cuenta ------------------------------------------------


def numbered(migrator: DB, shown: str) -> None:
    migrator.execute("UPDATE channel_accounts SET display_identifier = %s", [shown])


def shaped(wamid: str, **fields: Any) -> dict[str, Any]:
    return {"id": wamid, "timestamp": str(sim.AT), "type": "text", "text": {"body": "Hola"}} | (
        fields)  # fmt: skip


SHAPES = {
    "wamid.D1": {"from": f"+{DISPLAY_NUMBER[:2]} {DISPLAY_NUMBER[2:]}"},  # el negocio, con formato
    "wamid.D2": {"from": DISPLAY_NUMBER, "from_user_id": webhooks.BSUID},  # con BSUID: el cliente
    "wamid.D3": {"from": "51900000077"},  # un tercer número válido (D-1455-1)
    "wamid.D4": {},  # sin `from` ni BSUID
    "wamid.D5": {"from": "abc"},  # un `from` que no es un número
    "wamid.D6": {"from": f"+{CUSTOMER}"},  # el cliente, con formato
}


@pytest.mark.parametrize(
    ("shown", "business"),
    [("+51 900-000-000", {"wamid.D1", "wamid.D3"}), ("", {"wamid.D3"}), ("tienda", {"wamid.D3"})],
)
def test_the_business_is_the_account_number_only_when_it_is_known(
    shown: str, business: set[str], asked: SimpleNamespace, migrator: DB
) -> None:
    numbered(migrator, shown)
    said = [shaped(k, **v) for k, v in SHAPES.items()]
    assert send(sim.chunk(sim.thread(*said))) == {"PROCESSED": 1}
    found = {str(m.external_message_id)[5:]: m.direction for m in imported(asked.a)}
    assert found == {k: "OUTBOUND" if k in business else "INBOUND" for k in SHAPES}


def test_a_business_alta_with_a_formatted_from_never_lifts_a_stop(
    asked: SimpleNamespace, migrator: DB
) -> None:
    """La revisión de #1367: un `from` del negocio que no se normaliza contaba como del cliente."""
    numbered(migrator, f"+{DISPLAY_NUMBER}")
    now = int(time.time())
    live("STOP", now - 7200, "wamid.LIVE1")
    alta = shaped("wamid.A1", **{"from": f"+{DISPLAY_NUMBER}", "timestamp": str(now - 3600)})
    alta["text"] = {"body": "alta"}
    assert send(sim.chunk(sim.thread(alta))) == {"PROCESSED": 1}
    assert [m.direction for m in imported(asked.a)] == ["OUTBOUND"]
    assert consent(migrator)[:2] == ("REVOKED", "KEYWORD_STOP")


@pytest.mark.parametrize("sender", ["bsuid", "phone", "formatted"])
def test_an_account_number_edited_to_the_customers_still_counts_the_customers_stop(
    sender: str, asked: SimpleNamespace, migrator: DB
) -> None:
    """Un administrador puede editar `display_identifier`: aunque sea el teléfono del cliente, lo
    que el cliente escribió sigue siendo suyo y su baja revoca."""
    numbered(migrator, f"+{CUSTOMER}")
    stop = sim.said("STOP", wamid="wamid.K1", at=sim.AT)
    if sender != "bsuid":
        del stop["from_user_id"]
    if sender == "formatted":
        stop["from"] = f"+{CUSTOMER[:2]} {CUSTOMER[2:5]}-{CUSTOMER[5:]}"
    assert send(sim.chunk(sim.thread(stop))) == {"PROCESSED": 1}
    assert [m.direction for m in imported(asked.a)] == ["INBOUND"]
    assert consent(migrator) == ("REVOKED", "KEYWORD_STOP", pk_of(asked.a, "wamid.K1"))
