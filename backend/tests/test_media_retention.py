"""MEDIA-10 (#1272; ADR-054 §8, D-MEDIA-06, C2): la purga de los medios por antigüedad, con
PostgreSQL real como `crm_app`: solo lo vencido de los dos propósitos y de la organización del
scope;
el blob antes que la marca; un borrado fallido o una caída nunca dejan una fila sin marca sobre un
blob borrado; dos purgas a la vez, cada una con su conexión; una auditoría por tanda con ids y
conteos; el 404 único; apagada no consulta; la guarda de la base; la migración en ida y vuelta."""

import io
import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext

from apps.conversations import retention, scan, tasks
from config.settings import base
from core import storage
from core.storage.memory import InMemoryStorage
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.test_automations_foundation import as_app, refused
from tests.test_conversations_api import BASE, crm, inbox, real_stack
from tests.test_memberships import ctx
from tests.test_message_media_api import FILE, attach, blobs, url_of
from tests.test_outbound_media_preview import file_url, sent
from tests.test_pipelines_tables import as_migrator
from tests.test_self_context import NOT_FOUND, reply, signed

__all__ = ["blobs", "crm", "inbox", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
MARKS = "SELECT id, purge_started_at IS NOT NULL, purged_at IS NOT NULL FROM files"
AUDIT = (
    "SELECT organization_id, actor_type, entity_type, entity_id, changes, metadata FROM audit_logs"
    " WHERE action = 'media.purged' ORDER BY occurred_at, id"
)
CHECK = "23514"  # `files_purge_guard`: check_violation


def age(migrator: DB, days: int, file: UUID, message: UUID | None = None) -> None:
    sql = "UPDATE {} SET created_at = now() - make_interval(days => %s) WHERE id = %s"
    migrator.execute(sql.format("files"), [days, file])
    if message is not None:
        migrator.execute(sql.format("messages"), [days, message])


def received(inbox: Any, migrator: DB, store: InMemoryStorage, org: UUID, convo: UUID,
             days: int, message_days: int | None = None, **kw: Any) -> SimpleNamespace:  # fmt: skip
    """Un medio recibido con su blob, de `days` días (su mensaje, de `message_days`)."""
    made = attach(migrator, org, convo, **kw)
    key = migrator.execute("SELECT storage_key FROM files WHERE id = %s", [made.attempt])
    made.key, made.file = key.fetchone()[0], made.attempt  # type: ignore[index]
    store.put(made.key, io.BytesIO(b"x"), content_type="image/jpeg", content_length=1)
    age(migrator, message_days or days, made.file, made.message)
    age(migrator, days, made.file)
    return made


def shipped(inbox: Any, migrator: DB, store: InMemoryStorage, convo: UUID, days: int,
            message_days: int | None = None, **kw: Any) -> SimpleNamespace:  # fmt: skip
    made = sent(migrator, store, inbox, convo, **kw)
    age(migrator, message_days or days, made.file, made.pk)
    age(migrator, days, made.file)
    return made


def marks(migrator: DB) -> dict[UUID, tuple[bool, bool]]:
    return {pk: (claimed, purged) for pk, claimed, purged in migrator.execute(MARKS).fetchall()}


def audits(migrator: DB) -> list[Any]:
    return migrator.execute(AUDIT).fetchall()


@pytest.fixture
def on(settings: Any) -> None:
    settings.MEDIA_PURGE_MODE = "on"


# ---- primero, lo que nunca purga ----


def test_off_by_default_never_queries_and_a_period_under_the_floor_is_refused(
    inbox: SimpleNamespace, migrator: DB, settings: Any, caplog: pytest.LogCaptureFixture
) -> None:
    assert (base.MEDIA_PURGE_MODE, base.MEDIA_RETENTION_DAYS, base.MEDIA_RETENTION_FLOOR) == (
        "off", 365, 365,
    )  # fmt: skip
    entry = base.CELERY_BEAT_SCHEDULE["conversations.purge_media"]
    assert entry["task"] == "conversations.purge_media" and entry["options"] == {"expires": 3600}
    connection.ensure_connection()
    for mode, days in (("off", 365), ("OFF", 365), ("on", 364), ("dry_run", 30)):
        settings.MEDIA_PURGE_MODE, settings.MEDIA_RETENTION_DAYS = mode, days
        with CaptureQueriesContext(connection) as queries:
            assert set(retention.purge().values()) == {0}
        assert len(queries) == 0
        with CaptureQueriesContext(connection) as queries:  # la tarea: solo su chequeo de contexto
            assert set(tasks.purge_media().values()) == {0}
        assert [q["sql"] for q in queries if "current_setting" not in q["sql"]] == []
    assert "media.purge_refused" in log_text(caplog)
    for days in (0, 364):  # y la función misma, antes de consultar nada
        with pytest.raises(ValueError, match="365"):
            retention.purge_batch(ctx(inbox.a), days)
        with pytest.raises(ValueError, match="365"):
            retention.simulate(ctx(inbox.a), days)


def test_only_expired_media_of_both_purposes_in_the_scope_organization_is_purged(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, on: None,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    convo, other = inbox.convs["ana"], inbox.convs["b"]
    gone_in = received(inbox, migrator, blobs, inbox.a, convo, 400)
    gone_out = shipped(inbox, migrator, blobs, convo, 366)
    kept = {
        "young": received(inbox, migrator, blobs, inbox.a, convo, 364).file,
        "new message": received(inbox, migrator, blobs, inbox.a, convo, 400, message_days=10).file,
        "queued": shipped(inbox, migrator, blobs, convo, 400, delivery_status="QUEUED").file,
        "sending": shipped(inbox, migrator, blobs, convo, 400, delivery_status="SENDING").file,
        "other org": received(inbox, migrator, blobs, inbox.b, other, 400).file,
        "new sent message": shipped(inbox, migrator, blobs, convo, 400, message_days=10).file,
    }
    for purpose, days in (("quote-pdf", 900), ("message-media", 364)):  # sin mensaje
        orphan = uuid4()
        migrator.execute(FILE, [orphan, inbox.a, storage.tenant_key(inbox.a, purpose, orphan),
                                "application/pdf", "0" * 64, purpose, "CLEAN"])  # fmt: skip
        age(migrator, days, orphan)
        kept[purpose] = orphan
    assert retention.purge_batch(ctx(inbox.a), 365) == (2, 2, 0)
    assert retention.purge_batch(ctx(inbox.a), 365) == (0, 0, 0)  # nada más: idempotente
    found = marks(migrator)
    assert found[gone_in.file] == found[gone_out.file] == (True, True)
    assert {found[pk] for pk in kept.values()} == {(False, False)}
    assert not blobs.head(gone_in.key) and not blobs.head(gone_out.key)
    assert len(blobs.objects) == 6  # los de `kept` con blob (los huérfanos no tenían)
    rows = audits(migrator)
    assert rows == [(inbox.a, "SYSTEM", "file", None, {}, {
        "count": 2, "purposes": {"message-media": 1, "message-media-out": 1},
        "file_ids": sorted([str(gone_in.file), str(gone_out.file)]),
    })]  # fmt: skip
    assert gone_in.key not in str(rows) and gone_out.key not in str(rows)
    # el chat: el mensaje sigue, dice PURGED y nunca se sirve (el 404 único de un ausente)
    ana = signed(inbox.ana)
    shown = {r["id"]: r for r in ana.get(f"{BASE}{convo}/messages/").json()["results"]}
    for message in (gone_in.message, gone_out.pk):
        assert shown[str(message)]["attachment"]["status"] == "PURGED"
        assert shown[str(message)]["attachment"]["available"] is False
        assert shown[str(message)]["body"]
    assert reply(ana.get(url_of(convo, gone_in.pk))) == NOT_FOUND
    assert reply(ana.get(file_url(convo, gone_out.pk))) == NOT_FOUND
    assert reply(ana.get(url_of(convo, uuid4()))) == NOT_FOUND
    # la tarea recorre todas las organizaciones, cada una en su scope: ahora la de B
    done = tasks.purge_media()
    assert (done["claimed"], done["purged"], done["failed"], done["errors"]) == (1, 1, 0, 0)
    assert marks(migrator)[kept["other org"]] == (True, True)
    assert [row[0] for row in audits(migrator)] == [inbox.a, inbox.b]
    assert "media.purge_done" in log_text(caplog) and "org/" not in log_text(caplog)


def test_a_failed_delete_stays_claimed_never_served_and_is_retried_later(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    convo = inbox.convs["ana"]
    made = received(inbox, migrator, blobs, inbox.a, convo, 400)
    fine = received(inbox, migrator, blobs, inbox.a, convo, 400)
    real = blobs.delete

    def broken(key: str) -> None:
        if key == made.key:
            raise OSError("storage down")
        real(key)

    monkeypatch.setattr(blobs, "delete", broken)
    assert retention.purge_batch(ctx(inbox.a), 365) == (2, 1, 1)
    assert marks(migrator)[made.file] == (True, False) and blobs.head(made.key)
    assert marks(migrator)[fine.file] == (True, True) and not blobs.head(fine.key)
    assert [row[5]["file_ids"] for row in audits(migrator)] == [[str(fine.file)]]
    assert reply(signed(inbox.ana).get(url_of(convo, made.pk))) == NOT_FOUND  # el blob sigue: no
    assert "media.purge_delete_failed" in log_text(caplog) and made.key not in log_text(caplog)
    monkeypatch.setattr(blobs, "delete", real)
    assert retention.purge_batch(ctx(inbox.a), 365) == (0, 0, 0)  # antes de `RETRY_SECONDS`, no
    monkeypatch.setattr(retention, "RETRY_SECONDS", 0)
    assert retention.purge_batch(ctx(inbox.a), 365) == (1, 1, 0)
    assert marks(migrator)[made.file] == (True, True) and not blobs.head(made.key)
    assert [row[5]["count"] for row in audits(migrator)] == [1, 1]


def test_a_stale_claim_taken_over_by_another_pass_is_marked_and_counted_once(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = received(inbox, migrator, blobs, inbox.a, inbox.convs["ana"], 400)
    monkeypatch.setattr(retention, "RETRY_SECONDS", 0)  # el reclamo de la primera ya vence
    real, inner = blobs.delete, list[Any]()

    def slow(key: str) -> None:  # mientras la primera borra, otra pasada la adelanta entera
        if not inner:
            inner.append(None)
            inner[0] = retention.purge_batch(ctx(inbox.a), 365)
        real(key)

    monkeypatch.setattr(blobs, "delete", slow)
    assert retention.purge_batch(ctx(inbox.a), 365) == (1, 0, 0)  # ya marcado: no lo cuenta
    assert inner == [(1, 1, 0)] and marks(migrator)[made.file] == (True, True)
    assert [row[5]["file_ids"] for row in audits(migrator)] == [[str(made.file)]]


class Crash(BaseException):  # el proceso cae: nada lo atrapa
    pass


@pytest.mark.parametrize("where", ["delete", "mark"])
def test_a_crash_mid_batch_never_leaves_an_unmarked_row_on_a_deleted_blob(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch, where: str,
) -> None:  # fmt: skip
    convo = inbox.convs["ana"]
    first, second = (received(inbox, migrator, blobs, inbox.a, convo, 400) for _ in range(2))
    real = blobs.delete

    def dies(key: str) -> None:
        real(key)
        raise Crash

    def mark_dies(*args: Any, **kwargs: Any) -> None:
        raise Crash

    monkeypatch.setattr(*((blobs, "delete", dies) if where == "delete" else
                          (retention, "record", mark_dies)))  # fmt: skip
    with pytest.raises(Crash):
        retention.purge_batch(ctx(inbox.a), 365)
    found = marks(migrator)
    for made in (first, second):  # reclamado (ya no se sirve), con su blob o sin él
        assert found[made.file] == (True, False)
    assert len(blobs.objects) == (1 if where == "delete" else 0)
    assert audits(migrator) == []
    monkeypatch.undo()
    monkeypatch.setattr(storage, "storage", lambda: blobs)
    monkeypatch.setattr(retention, "RETRY_SECONDS", 0)
    assert retention.purge_batch(ctx(inbox.a), 365) == (2, 2, 0)  # borrar otra vez no falla
    assert set(marks(migrator).values()) == {(True, True)} and blobs.objects == {}
    assert [row[5]["count"] for row in audits(migrator)] == [2]


def test_two_purges_at_once_claim_mark_and_count_each_file_exactly_once(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    convo = inbox.convs["ana"]
    files = {received(inbox, migrator, blobs, inbox.a, convo, 400).file for _ in range(8)}
    gate, results, errors = threading.Barrier(2), [], []
    real, deleted = blobs.delete, []

    def slow(key: str) -> None:
        deleted.append(key)
        threading.Event().wait(0.02)  # las dos tandas, a la vez entre reclamo y marca
        real(key)

    monkeypatch.setattr(blobs, "delete", slow)

    def run() -> None:
        try:
            gate.wait()
            results.append(retention.purge_batch(ctx(inbox.a), 365, limit=5))
        except BaseException as error:  # noqa: BLE001 — se comprueba abajo
            errors.append(error)
        finally:
            connection.close()  # cada hilo, su conexión

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == [] and len(results) == 2
    # QA-FLAKY-03 (#1441): el reparto depende de cómo se intercalen los dos `SKIP LOCKED` ([3, 5]
    # o [4, 4], ambos válidos); la invariante es que entre las dos reclaman, borran, marcan y
    # cuentan cada archivo una sola vez, sin pasar de `limit` ni fallar ninguno.
    assert all(claimed == purged <= 5 and failed == 0 for claimed, purged, failed in results)
    assert sum(r[0] for r in results) == 8
    assert len(deleted) == len(set(deleted)) == 8  # ningún blob se borra dos veces
    assert set(marks(migrator).values()) == {(True, True)} and blobs.objects == {}
    counted = [pk for row in audits(migrator) for pk in row[5]["file_ids"]]
    assert sorted(counted) == sorted(map(str, files))  # cada uno, en una sola auditoría
    assert sum(row[5]["count"] for row in audits(migrator)) == 8


def test_a_dry_run_counts_what_is_due_and_writes_nothing(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage, settings: Any,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    settings.MEDIA_PURGE_MODE = "dry_run"
    convo = inbox.convs["ana"]
    received(inbox, migrator, blobs, inbox.a, convo, 400)
    shipped(inbox, migrator, blobs, convo, 400)
    received(inbox, migrator, blobs, inbox.a, convo, 30)
    result = tasks.purge_media()
    assert (result["due"], result["claimed"], result["purged"]) == (2, 0, 0)
    assert set(marks(migrator).values()) == {(False, False)} and len(blobs.objects) == 3
    assert audits(migrator) == []
    text = log_text(caplog)
    assert "media.purge_simulated" in text and str(inbox.a) in text and "org/" not in text
    # su transacción es de solo lectura: ni un error en la consulta podría escribir
    monkeypatch.setattr(retention, "SIMULATE", "UPDATE files SET size_bytes = 1 RETURNING "
                        "purpose, 1 -- %(days)s")  # fmt: skip
    with pytest.raises(DatabaseError) as raised:
        retention.simulate(ctx(inbox.a), 365)
    assert raised.value.__cause__.sqlstate == "25006"  # type: ignore[union-attr]


def test_the_database_guards_the_purge_marks_for_crm_app(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    convo, a = inbox.convs["ana"], inbox.a
    old = received(inbox, migrator, blobs, a, convo, 400).file
    young = received(inbox, migrator, blobs, a, convo, 364).file
    theirs = received(inbox, migrator, blobs, inbox.b, inbox.convs["b"], 400).file
    quote = uuid4()
    key = storage.tenant_key(a, "quote-pdf", quote)
    as_app(
        a,
        "INSERT INTO files (id, organization_id, storage_key, original_name, mime_type, "
        "size_bytes, sha256, purpose, scan_status) VALUES (%s, %s, %s, 'q.pdf', "
        "'application/pdf', 1, %s, 'quote-pdf', 'PENDING')",
        [quote, a, key, "0" * 64],
    )
    as_app(a, "UPDATE files SET scan_status = 'CLEAN', scan_checked_at = now() WHERE id = %s",
           [quote])  # lo que escribe la imagen anterior sigue pasando  # fmt: skip
    age(migrator, 900, quote)
    born = uuid4()  # `crm_app` tampoco inserta un archivo ya viejo: nace con la hora de la base
    as_app(a, "INSERT INTO files (id, organization_id, storage_key, original_name, mime_type, "
           "size_bytes, sha256, purpose, scan_status, created_at) VALUES (%s, %s, %s, 'v.jpg', "
           "'image/jpeg', 1, %s, 'message-media', 'CLEAN', now() - interval '900 days')",
           [born, a, storage.tenant_key(a, "message-media", born), "0" * 64])  # fmt: skip
    fresh = "SELECT created_at > now() - interval '1 minute' FROM files WHERE id = %s"
    assert migrator.execute(fresh, [born]).fetchone() == (True,)
    claim = "UPDATE files SET purge_started_at = {} WHERE id = %s"
    assert refused(a, claim.format("now()"), [born]) == CHECK
    assert (
        refused(
            a,
            "INSERT INTO files (id, organization_id, storage_key, original_name, "
            "mime_type, size_bytes, sha256, purpose, scan_status, purge_started_at) "
            "SELECT gen_random_uuid(), organization_id, storage_key || 'x', 'n', mime_type,"
            " 1, sha256, purpose, 'CLEAN', now() FROM files WHERE id = %s",
            [old],
        )
        == CHECK
    )
    assert refused(a, claim.format("now()"), [young]) == CHECK  # menos de 365 días
    assert refused(a, claim.format("now()"), [quote]) == CHECK  # otro propósito
    assert refused(a, claim.format("now() - interval '1 hour'"), [old]) == CHECK
    assert refused(a, "UPDATE files SET purged_at = now() WHERE id = %s", [old]) == CHECK
    assert (
        refused(
            a, "UPDATE files SET created_at = created_at - interval '1 year' WHERE id = %s", [young]
        )
        == CHECK
    )  # no se envejece para purgar antes
    assert as_app(a, claim.format("now()"), [theirs]) == 0  # RLS: el de B ni se ve
    assert as_app(a, claim.format("now()"), [old]) == 1
    for sql in ("UPDATE files SET purge_started_at = NULL WHERE id = %s",
                "UPDATE files SET storage_key = storage_key || 'x' WHERE id = %s",
                "UPDATE files SET purpose = 'quote-pdf' WHERE id = %s"):  # fmt: skip
        assert refused(a, sql, [old]) == CHECK
    assert as_app(a, "UPDATE files SET purged_at = now() WHERE id = %s", [old]) == 1
    for sql in ("UPDATE files SET purged_at = NULL WHERE id = %s",
                "UPDATE files SET purged_at = now() WHERE id = %s",
                "UPDATE files SET purge_started_at = now() WHERE id = %s"):  # fmt: skip
        assert refused(a, sql, [old]) == CHECK
    assert marks(migrator)[theirs] == (False, False)


def test_the_scanner_skips_a_claimed_file(
    inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage
) -> None:
    pending = received(inbox, migrator, blobs, inbox.a, inbox.convs["ana"], 400, scan="PENDING")

    def stale() -> list[UUID]:
        with tenant_scope(ctx(inbox.a)) as tenant:
            return scan.stale(tenant, 10)

    assert stale() == [pending.file]  # sin reclamo, el barredor lo vería
    migrator.execute("UPDATE files SET scan_checked_at = NULL WHERE id = %s", [pending.file])
    as_app(inbox.a, "UPDATE files SET purge_started_at = now() WHERE id = %s", [pending.file])
    assert stale() == []
    assert scan.scan(inbox.a, pending.file, 1) == ("SKIPPED", None)


def test_the_migrations_go_back_and_forth(migrator: DB) -> None:
    def state() -> Any:
        return migrator.execute(
            "SELECT count(*) FILTER (WHERE attname IN ('purge_started_at', 'purged_at')),"
            " (SELECT count(*) FROM pg_trigger WHERE tgname = 'files_purge_guard'),"
            " (SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
            "  WHERE c.relname = 'files_purge_idx' AND i.indisvalid)"
            " FROM pg_attribute WHERE attrelid = 'files'::regclass AND NOT attisdropped"
        ).fetchone()

    assert state() == (2, 1, 1)
    try:
        with as_migrator():
            call_command("migrate", "files", "0005", verbosity=0)
        assert state() == (0, 0, 0)
    finally:
        with as_migrator():
            call_command("migrate", verbosity=0)
    assert state() == (2, 1, 1)
