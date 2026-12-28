"""F7-13j3 (#1366; ADR-029 §3, ADR-032 §8): retomar un trozo del historial `DEAD` con un comando
auditado. Solo un `history` de WhatsApp en `DEAD` y con su payload vuelve a la cola; lo demás se
rechaza igual y sin cambiar nada. PostgreSQL real con `crm_app`; los trozos, del simulador."""

import io
import itertools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.db import ProgrammingError, connection, transaction

from apps.audit import platform
from apps.contacts.commands import create_contact
from apps.contacts.consents import grant_consent
from apps.conversations import history, ingress
from apps.conversations.management.commands import resume_history_chunk
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim.webhooks import CUSTOMER
from tests.test_coexistence_history import SAID, TALLY, asked, customer
from tests.test_contacts_api import real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import deliver, text

__all__ = ["asked", "channel", "real_stack"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
REASON = "trozo caído por un fallo ya corregido"
AUDIT = (
    "SELECT result, entity_id, metadata->>'previous_attempts', metadata->>'operator',"
    " metadata->>'reason', metadata::text FROM platform_audit_logs"
    " WHERE action = 'conversations.history_chunk.resumed' ORDER BY occurred_at, id"
)
CONSENT = "SELECT status, source FROM contact_consents"


def run(*args: str) -> tuple[Any, str, str]:
    """El comando como desde la terminal: (código de salida, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    command = resume_history_chunk.Command(stdout=out, stderr=err)
    code: Any = 0
    try:
        command.run_from_argv(["manage.py", "resume_history_chunk", *args, "--reason", REASON])
    except SystemExit as exit_:
        code = exit_.code
    return code, out.getvalue(), err.getvalue()


def table(migrator: DB) -> list[tuple[Any, ...]]:
    return migrator.execute("SELECT * FROM webhook_ingress ORDER BY id").fetchall()


def item(migrator: DB, item_id: UUID) -> dict[str, Any]:
    cursor = migrator.execute("SELECT * FROM webhook_ingress WHERE id = %s", [item_id])
    names = [c.name for c in cursor.description or []]
    return dict(zip(names, cursor.fetchone() or (), strict=True))


def ids(migrator: DB, kind: str = "history") -> list[UUID]:
    sql = "SELECT id FROM webhook_ingress WHERE kind = %s ORDER BY id"
    return [row[0] for row in migrator.execute(sql, [kind]).fetchall()]


def die(migrator: DB) -> UUID:
    """El único trozo pendiente agota sus intentos y queda `DEAD`, con su payload."""
    migrator.execute("UPDATE webhook_ingress SET attempts = 7 WHERE status = 'RECEIVED'")
    assert ingress.process(history=True) == {"DEAD": 1}
    (dead,) = migrator.execute("SELECT id FROM webhook_ingress WHERE status = 'DEAD'").fetchall()
    return UUID(str(dead[0]))


# --- Retomar: la siguiente pasada lo importa, una sola vez ---------------------------------------


def test_a_resumed_dead_chunk_is_imported_by_the_next_history_pass_once_and_audited(
    asked: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    first = sim.thread(sim.said(SAID, wamid="wamid.Q1", at=sim.AT - 10))
    post(sim.history(sim.chunk(first, customer("51900000002", 1))))
    dead = die(migrator)
    assert migrator.execute(TALLY).fetchone() == (0, 0, 0, 0)
    old_claim = (  # un reclamo viejo (se suelta) y un plazo conocido del pasado (se renueva)
        "UPDATE webhook_ingress SET claimed_until = now() + interval '1 hour',"
        " next_attempt_at = '2001-01-01T00:00:00Z' WHERE id = %s"
    )
    migrator.execute(old_claim, [dead])
    before = item(migrator, dead)
    assert run(str(dead)) == (0, f"Trozo {dead} retomado: 8 intentos a 0.\n", "")
    after = item(migrator, dead)
    assert (after["status"], after["attempts"], after["claimed_until"]) == ("FAILED", 0, None)
    assert after["received_at"] == before["received_at"]  # la purga de 90 días no se alarga
    assert after["payload"] == before["payload"]
    (now,) = migrator.execute("SELECT now()").fetchone() or (None,)
    assert before["next_attempt_at"] < after["next_attempt_at"] <= now  # vence ya, no en 2001
    audit = migrator.execute(AUDIT).fetchall()
    assert [row[:3] for row in audit] == [("SUCCESS", dead, "8")]
    assert audit[0][3] and audit[0][4] == REASON and SAID not in audit[0][5]
    assert ingress.process(history=False) == {}  # la cola del historial, no la otra
    assert ingress.process(history=True) == {"PROCESSED": 1}
    assert migrator.execute(TALLY).fetchone() == (2, 2, 2, 1)
    assert item(migrator, dead)["payload"] is None  # importado: vaciado como cualquier otro
    code, out, err = run(str(dead))  # otra vez: ya no está `DEAD`
    assert (code, out) == (1, "") and resume_history_chunk.REFUSED in err
    assert migrator.execute(TALLY).fetchone() == (2, 2, 2, 1)
    assert [row[0] for row in migrator.execute(AUDIT).fetchall()] == ["SUCCESS", "DENIED"]
    assert "meta.webhook.history_chunk_resumed" in caplog.text
    assert SAID not in caplog.text and CUSTOMER not in caplog.text


def test_a_chunk_partly_written_before_it_died_resumes_without_duplicates(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = itertools.count()  # un segundo por hilo: pasado `BUDGET`, cede a medias
    monkeypatch.setattr(history, "_now", lambda: float(next(ticks)))
    post(sim.history(sim.chunk(*(customer(f"5190000{n:04d}", n) for n in range(1, 31)))))
    assert ingress.process(history=True) == {"FAILED": 1}
    written = migrator.execute(TALLY).fetchone()
    assert written is not None and 0 < written[0] < 30
    migrator.execute("UPDATE webhook_ingress SET status = 'DEAD', attempts = 8")
    (dead,) = ids(migrator)
    monkeypatch.setattr(history, "_now", lambda: 0.0)
    assert run(str(dead))[0] == 0
    assert ingress.process(history=True) == {"PROCESSED": 1}
    assert migrator.execute(TALLY).fetchone() == (30, 30, 30, 1)


# --- Lo que la pasada retomada sigue respetando --------------------------------------------------


def test_a_resumed_chunk_of_an_account_that_closed_its_history_imports_nothing(
    asked: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    post(sim.history(sim.chunk(sim.conversation(1))))
    dead = die(migrator)
    migrator.execute("UPDATE channel_accounts SET history_sync_state = 'EXPIRED'")
    assert run(str(dead))[0] == 0
    assert ingress.process(history=True) == {"IGNORED": 1}  # E2 de D-COEX-02, en la pasada
    found = item(migrator, dead)
    assert (found["ignored_reason"], found["payload"]) == ("NOT_AUTHORIZED", None)
    assert migrator.execute(TALLY).fetchone() == (0, 0, 0, 0)
    # La puerta se mira antes del primer hilo: ni siquiera llega a intentar uno (la base, con
    # `messages_history_guard`, lo rechazaría igual: esa es la segunda línea).
    assert "meta.webhook.history_chunk_closed" not in caplog.text


def test_a_resumed_stop_never_overwrites_a_consent_the_store_recorded_after_it_died(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.history(sim.chunk(sim.thread(sim.said("STOP", wamid="wamid.K1", at=sim.AT)))))
    dead = die(migrator)
    with tenant_scope(ctx(asked.a)) as scope:
        mine = create_contact(scope, display_name="Rosa", primary_phone_e164=f"+{CUSTOMER}")
        grant_consent(scope, contact_id=mine.pk, channel="WHATSAPP", purpose="ALL_PROACTIVE",
                      source="AGENT_RECORDED")  # fmt: skip
    assert run(str(dead))[0] == 0
    assert ingress.process(history=True) == {"PROCESSED": 1}
    assert migrator.execute(TALLY).fetchone() == (1, 1, 1, 1)
    assert migrator.execute(CONSENT).fetchall() == [("GRANTED", "AGENT_RECORDED")]


# --- Solo un trozo `DEAD` con su payload: lo demás, el mismo rechazo y nada cambia -------------


def test_anything_but_a_dead_history_chunk_is_refused_identically_and_left_untouched(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.history(*(sim.chunk(sim.conversation(n), order=n) for n in range(1, 9))))
    deliver(text("wamid.LIVE1"))
    chunks, (live,) = ids(migrator), ids(migrator, "message")
    shapes = [  # cada uno, a un filtro de la función de distancia de ser retomable
        "status = 'DEAD', payload = NULL",  # rechazado al guardar (`REFUSED_*`)
        "status = 'FAILED', attempts = 3",
        "status = 'RECEIVED'",
        "status = 'PROCESSING', claimed_until = now() + interval '1 minute', attempts = 2",
        "status = 'DEAD', kind = 'history_declined'",
        "status = 'DEAD', provider = 'other'",
        "status = 'DEAD', platform = 'MESSENGER', waba_id = NULL, phone_number_id = NULL,"
        " routing_id = '100000000000001'",
        "status = 'IGNORED', payload = NULL",
    ]
    for pk, shape in zip(chunks, shapes, strict=True):
        migrator.execute(f"UPDATE webhook_ingress SET {shape} WHERE id = %s", [pk])  # noqa: S608
    other_kind = "UPDATE webhook_ingress SET status = 'DEAD', attempts = 8 WHERE id = %s"
    migrator.execute(other_kind, [live])  # otra clase, con su payload
    before = table(migrator)
    tried = [*map(str, chunks), str(live), str(uuid4()), "no-es-un-id"]
    seen = {run(one) for one in tried}
    assert seen == {(1, "", f"CommandError: {resume_history_chunk.REFUSED}\n")}
    assert table(migrator) == before
    results = [row[0] for row in migrator.execute(AUDIT).fetchall()]
    assert results == ["DENIED"] * len(tried)  # cada intento, auditado; ninguno con su payload
    with transaction.atomic():  # como `crm_app`, por la función: lo mismo
        assert {ingress.resume_history(pk) for pk in [*chunks, live]} == {None}
    assert table(migrator) == before


def test_the_app_role_cannot_resume_or_touch_the_ingress_rows_without_the_function(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.history(sim.chunk(sim.conversation(1))))
    dead = die(migrator)
    for sql in (
        "UPDATE webhook_ingress SET status = 'FAILED', attempts = 0",
        "SELECT payload FROM webhook_ingress",
    ):
        with pytest.raises(ProgrammingError) as denied, transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql)
        assert getattr(denied.value.__cause__, "sqlstate", None) == "42501", sql
    assert item(migrator, dead)["status"] == "DEAD"
    grants = migrator.execute(
        "SELECT p.proowner::regrole::text, p.prosecdef, p.proconfig,"
        " has_function_privilege('crm_app', p.oid, 'EXECUTE'),"
        " has_function_privilege('public', p.oid, 'EXECUTE')"
        " FROM pg_proc p WHERE p.proname = 'webhook_ingress_resume_history'"
    ).fetchall()
    assert grants == [("crm_migrator", True, ["search_path=pg_catalog, public, pg_temp"], True,
                       False)]  # fmt: skip


def test_without_its_audit_row_the_chunk_is_not_resumed(
    asked: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    post(sim.history(sim.chunk(sim.conversation(1))))
    dead = die(migrator)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("auditoría caída")

    monkeypatch.setattr(platform, "record", broken)
    with pytest.raises(RuntimeError):
        run(str(dead))
    assert (item(migrator, dead)["status"], item(migrator, dead)["attempts"]) == ("DEAD", 8)


def test_two_operators_resuming_the_same_chunk_at_once_resume_it_once(
    asked: SimpleNamespace, migrator: DB
) -> None:
    post(sim.history(sim.chunk(sim.conversation(1))))
    dead = die(migrator)
    start = threading.Barrier(2)

    def work(_: int) -> int | None:
        try:
            start.wait(timeout=10)
            with transaction.atomic():
                return ingress.resume_history(dead)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:  # dos conexiones; una excepción de un hilo sube aquí
        won = list(pool.map(work, range(2)))
    assert sorted(won, key=lambda found: found is not None) == [None, 8]
    assert (item(migrator, dead)["status"], item(migrator, dead)["attempts"]) == ("FAILED", 0)
