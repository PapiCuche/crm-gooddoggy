"""MEDIA-12 (C8 de ADR-054, D-MEDIA-07): el contador por organización de URLs firmadas de medios.
Sube una vez por URL emitida en las dos rutas (entrante: imagen, audio, PDF; saliente), nunca con
un rechazo, un fallo del almacén o una petición deshecha; falla cerrado; ninguna lectura espera a
otra; `crm_app` no puede borrar, reiniciar, elegir el día ni tocar otra organización; lo lee quien
tiene `audit.view`. PostgreSQL real con `crm_app` e hilos con su propia conexión."""

import datetime as dt
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from django.db import DatabaseError, connection
from django.test import Client
from django.utils import timezone
from psycopg import errors

from apps.conversations import media_views
from core.storage.memory import InMemoryStorage
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.test_authorization import give
from tests.test_conversations_api import BASE, UNAUTHENTICATED, crm, inbox, real_stack
from tests.test_member_branch import DENIED
from tests.test_memberships import ctx
from tests.test_message_media_api import attach, blobs, url_of
from tests.test_outbound_media_preview import file_url, sent
from tests.test_self_context import NOT_FOUND, reply, signed

__all__ = ["blobs", "crm", "inbox", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
READ = f"{BASE}media-views/"
ROWS = "SELECT organization_id, day, kind, issued FROM media_views ORDER BY id"
TOTALS = "SELECT kind, sum(issued)::int FROM media_views WHERE organization_id = %s GROUP BY kind"
SEED = "INSERT INTO media_views (organization_id, day, kind, issued) VALUES (%s, %s, %s, %s)"
TZ = "UPDATE organizations SET timezone = %s WHERE id = %s"


def totals(migrator: DB, org: UUID) -> dict[str, int]:
    return dict(migrator.execute(TOTALS, [org]).fetchall())


def today(zone: str) -> dt.date:
    return timezone.now().astimezone(ZoneInfo(zone)).date()


@pytest.fixture
def media(inbox: SimpleNamespace, migrator: DB, blobs: InMemoryStorage) -> SimpleNamespace:
    """Las cuatro URLs que se sirven a ana en su conversación (imagen, audio y PDF recibidos e
    imagen enviada), y una de B para luis."""
    convo = inbox.convs["ana"]
    image = attach(migrator, inbox.a, convo)
    audio = attach(migrator, inbox.a, convo, kind="AUDIO")
    pdf = attach(migrator, inbox.a, convo, kind="DOCUMENT")
    out = sent(migrator, blobs, inbox, convo)
    urls = {"IMAGE": url_of(convo, image.pk), "AUDIO": url_of(convo, audio.pk),
            "DOCUMENT": url_of(convo, pdf.pk), "SENT": file_url(convo, out.pk)}  # fmt: skip
    return SimpleNamespace(convo=convo, urls=urls, out=out)


# ---- primero, lo que nunca cuenta ----


def test_a_rejection_never_counts_and_no_view_is_audited(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    audits = migrator.execute("SELECT count(*) FROM audit_logs").fetchone()
    calls: list[str] = []  # ni intentado: una petición deshecha también borraría la cuenta
    real = media_views.count

    def spy(tenant: Any, kind: str) -> None:
        calls.append(kind)
        real(tenant, kind)

    monkeypatch.setattr(media_views, "count", spy)
    ana, vera, bea, luis = (signed(u) for u in (inbox.ana, inbox.vera, inbox.bea, inbox.luis))
    for url in media.urls.values():
        assert reply(Client().get(url)) == UNAUTHENTICATED
        assert reply(bea.get(url)) == DENIED
        assert ana.get(url + "?disposition=evil").status_code == 400
        assert reply(vera.get(url)) == NOT_FOUND  # fuera de su alcance
        assert reply(luis.get(url)) == NOT_FOUND  # de A, no de B
    assert reply(ana.get(url_of(media.convo, uuid4()))) == NOT_FOUND
    assert reply(ana.get(file_url(media.convo, uuid4()))) == NOT_FOUND
    assert reply(ana.get(file_url(inbox.convs["b"], media.out.pk))) == NOT_FOUND
    assert migrator.execute(ROWS).fetchall() == [] and calls == []
    for url in media.urls.values():  # y lo que sí se sirve, sin una fila de auditoría por vista
        assert ana.get(url).status_code == 200
    assert calls == ["IMAGE", "AUDIO", "DOCUMENT", "IMAGE"]
    assert migrator.execute("SELECT count(*) FROM audit_logs").fetchone() == audits


def test_a_storage_error_or_a_lost_blob_does_not_count(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB, blobs: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    ana = signed(inbox.ana)
    ana.raise_request_exception = False

    def broken(*args: Any, **kwargs: Any) -> str:
        raise OSError("almacén caído")

    blobs.delete(media.out.key)  # purgado: el mismo 404, sin contar
    assert reply(ana.get(media.urls["SENT"])) == NOT_FOUND
    monkeypatch.setattr(blobs, "presign_get", broken)
    for url in media.urls.values():
        assert ana.get(url).status_code in (404, 500)
    assert migrator.execute(ROWS).fetchall() == []


def test_it_fails_closed_without_the_url_in_the_answer_or_the_log(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    ana = signed(inbox.ana)
    ana.raise_request_exception = False
    monkeypatch.setattr(media_views, "COUNT", "SELECT 0 * length(%(kind)s)")  # no contó
    for url in media.urls.values():
        response = ana.get(url)
        assert response.status_code == 500 and b"http" not in response.content
    text = log_text(caplog)  # ni la URL firmada ni la clave del archivo
    assert "X-Amz" not in text and "Signature" not in text and media.out.key not in text
    # Solo el 500 de siempre (su ruta, como la de cualquier petición): el contador no escribe nada.
    assert {r.name for r in caplog.records} == {"django.request", "core.http"}
    assert migrator.execute(ROWS).fetchall() == []


# ---- lo que sí cuenta ----


def test_each_issued_url_counts_once_in_its_organization_day_and_kind(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB
) -> None:
    migrator.execute(TZ, ["Pacific/Kiritimati", inbox.a])  # UTC+14: su día casi nunca es el UTC
    ana = signed(inbox.ana)
    for url in media.urls.values():
        assert ana.get(url).status_code == 200
    assert ana.get(media.urls["AUDIO"] + "?disposition=inline").status_code == 200  # otra URL
    assert totals(migrator, inbox.a) == {"IMAGE": 2, "AUDIO": 2, "DOCUMENT": 1}
    assert {(o, d) for o, d, _, _ in migrator.execute(ROWS)} == {
        (inbox.a, today("Pacific/Kiritimati"))
    }
    assert len(migrator.execute(ROWS).fetchall()) == 3  # una fila por clase: nadie la tenía


def test_a_legacy_alias_zone_that_postgresql_does_not_know_counts_by_the_utc_day(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB
) -> None:
    """PostgreSQL 18 en Debian 13 no conoce `US/Eastern` (va en `tzdata-legacy`). La app lo guarda
    ya como `America/New_York` (MEDIA-12b, #1396), pero la imagen anterior aún puede guardarlo en
    la ventana de un despliegue o tras volver atrás: solo ese `22023` cae al día UTC; la URL se
    sirve y la lectura responde."""
    with pytest.raises(psycopg.errors.InvalidParameterValue):  # si un día lo conoce, sobra
        migrator.execute("SELECT now() AT TIME ZONE 'US/Eastern'")
    migrator.execute(TZ, ["US/Eastern", inbox.a])
    migrator.execute(TZ, ["Pacific/Kiritimati", inbox.b])  # canónica: su día local
    ana = signed(inbox.ana)
    assert ana.get(media.urls["IMAGE"]).status_code == 200
    utc = today("UTC")
    assert {(o, d) for o, d, _, _ in migrator.execute(ROWS)} == {(inbox.a, utc)}
    found = ana.get(READ)
    assert found.status_code == 200
    assert found.json() == [{"day": str(utc), "kind": "IMAGE", "urls_issued": 1}]
    with tenant_scope(ctx(inbox.b)) as tenant:
        media_views.count(tenant, "AUDIO")
    days = {o: d for o, d, _, _ in migrator.execute(ROWS)}
    assert days == {inbox.a: utc, inbox.b: today("Pacific/Kiritimati")}


def test_a_request_rolled_back_after_counting_leaves_no_count(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    with pytest.raises(LookupError), tenant_scope(ctx(inbox.a)) as tenant:
        media_views.count(tenant, "IMAGE")
        raise LookupError
    assert migrator.execute(ROWS).fetchall() == []


# ---- concurrencia: hilos reales, cada uno con su conexión ----


def later(target: Any) -> threading.Thread:
    def run() -> None:
        try:
            target()
        finally:
            connection.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_a_url_never_waits_for_another_request_that_holds_a_count(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB
) -> None:
    counted, release, answers = threading.Event(), threading.Event(), []
    with tenant_scope(ctx(inbox.a)) as tenant:  # una fila ya confirmada, que el primero retiene
        media_views.count(tenant, "IMAGE")

    def holder() -> None:  # cuenta y no confirma hasta que el otro haya terminado
        with tenant_scope(ctx(inbox.a)) as tenant:
            media_views.count(tenant, "IMAGE")
            counted.set()
            assert release.wait(30)

    held = later(holder)
    assert counted.wait(10)
    other = later(lambda: answers.append(signed(inbox.ana).get(media.urls["IMAGE"]).status_code))
    other.join(15)
    try:
        assert not other.is_alive() and answers == [200]  # sin esperar al primero
        with tenant_scope(ctx(inbox.a)) as tenant, connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '1s'")  # esperar sería un error, no un rato
            media_views.count(tenant, "IMAGE")
    finally:
        release.set()
        held.join(10)
    assert totals(migrator, inbox.a) == {"IMAGE": 4}
    assert len(migrator.execute(ROWS).fetchall()) == 2  # la retenida y otra, que luego se reusa


def test_concurrent_counts_add_up_without_deadlock_and_reuse_free_rows(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    n, gate, failures = 8, threading.Barrier(8), []
    with tenant_scope(ctx(inbox.a)) as tenant:  # una fila ya confirmada: uno la toma, el resto no
        media_views.count(tenant, "AUDIO")

    def one() -> None:
        try:
            gate.wait(10)
            with tenant_scope(ctx(inbox.a)) as tenant:
                media_views.count(tenant, "AUDIO")
                time.sleep(0.2)  # todos dentro a la vez
        except Exception as error:  # noqa: BLE001 — se informa abajo
            failures.append(error)

    threads = [later(one) for _ in range(n)]
    for thread in threads:
        thread.join(30)
    assert failures == [] and not any(t.is_alive() for t in threads)
    assert totals(migrator, inbox.a) == {"AUDIO": n + 1}
    rows = len(migrator.execute(ROWS).fetchall())
    assert 2 <= rows <= n + 1
    for _ in range(3):  # de uno en uno: suman en las filas que ya hay, no abren otras
        with tenant_scope(ctx(inbox.a)) as tenant:
            media_views.count(tenant, "AUDIO")
    assert totals(migrator, inbox.a) == {"AUDIO": n + 4}
    assert len(migrator.execute(ROWS).fetchall()) == rows


# ---- la base: lo que `crm_app` puede y no puede hacer ----


def raw(org: UUID, sql: str, args: Any = ()) -> Any:
    with tenant_scope(ctx(org)), connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall() if cursor.description else cursor.rowcount


def refused(org: UUID, sql: str, args: Any = ()) -> object:
    with pytest.raises(DatabaseError) as error:
        raw(org, sql, args)
    return type(error.value.__cause__)


def test_crm_app_only_adds_one_in_its_own_organization_on_a_day_the_database_sets(
    inbox: SimpleNamespace, migrator: DB
) -> None:
    a, b = inbox.a, inbox.b
    migrator.execute(TZ, ["Pacific/Pago_Pago", b])  # UTC-11: otro día que A (UTC-5)
    for org in (a, b):
        with tenant_scope(ctx(org)) as tenant:
            media_views.count(tenant, "IMAGE")
    before = migrator.execute(ROWS).fetchall()
    assert {(o, d) for o, d, _, _ in before} == {
        (a, today("America/Lima")),
        (b, today("Pacific/Pago_Pago")),
    }
    insert = "INSERT INTO media_views (organization_id, kind) VALUES (app_current_tenant(), %s)"
    assert raw(a, "SELECT organization_id FROM media_views") == [(a,)]  # RLS con FORCE
    assert raw(a, "UPDATE media_views SET issued = issued + 1 WHERE organization_id = %s", [b]) == 0
    assert refused(a, "INSERT INTO media_views (organization_id, kind) VALUES (%s, 'IMAGE')",
                   [b]) is errors.InsufficientPrivilege  # fmt: skip  # la política
    for sql, args in (
        ("INSERT INTO media_views (organization_id, kind, day) VALUES (%s, 'IMAGE', '2020-01-01')",
         [a]),
        ("INSERT INTO media_views (organization_id, kind, issued) VALUES (%s, 'IMAGE', 9)", [a]),
        ("INSERT INTO media_views (id, organization_id, kind) VALUES (uuidv7(), %s, 'IMAGE')",
         [a]),
        ("UPDATE media_views SET day = day - 1", []), ("UPDATE media_views SET kind = 'AUDIO'", []),
        ("UPDATE media_views SET organization_id = %s", [b]),
        ("DELETE FROM media_views", []), ("TRUNCATE media_views", []),
    ):  # fmt: skip
        assert refused(a, sql, args) is errors.InsufficientPrivilege, sql
    for sql in ("UPDATE media_views SET issued = issued + 2", "UPDATE media_views SET issued = 1",
                "UPDATE media_views SET issued = issued - 1"):  # fmt: skip
        raw(a, "UPDATE media_views SET issued = issued + 1")  # uno, sí
        assert refused(a, sql) is errors.CheckViolation, sql
    assert refused(a, insert, ["TEXT"]) is errors.CheckViolation
    assert raw(a, insert + " RETURNING day, issued", ["VIDEO"]) == [(today("America/Lima"), 1)]
    after = {(o, k): n for o, _, k, n in migrator.execute(ROWS)}
    assert after == {(a, "IMAGE"): 4, (b, "IMAGE"): 1, (a, "VIDEO"): 1}


# ---- la lectura ----


def test_the_read_needs_audit_view_and_shows_its_organization_30_days_without_counting(
    inbox: SimpleNamespace, media: SimpleNamespace, migrator: DB
) -> None:
    a, b = inbox.a, inbox.b
    ana, luis, vera = signed(inbox.ana), signed(inbox.luis), signed(inbox.vera)
    assert ana.get(media.urls["IMAGE"]).status_code == 200
    now = today("America/Lima")
    with migrator.transaction():  # otros días: solo el migrador, sin el disparador que pone hoy
        migrator.execute("ALTER TABLE media_views DISABLE TRIGGER media_views_guard")
        for org, days, kind, n in ((a, 29, "AUDIO", 7), (a, 30, "AUDIO", 99), (a, -1, "AUDIO", 99),
                                   (a, 0, "IMAGE", 5), (b, 0, "IMAGE", 40)):  # fmt: skip
            migrator.execute(SEED, [org, now - dt.timedelta(days=days), kind, n])
        migrator.execute("ALTER TABLE media_views ENABLE TRIGGER media_views_guard")
    rows = migrator.execute(ROWS).fetchall()
    assert reply(vera.get(READ)) == DENIED and reply(signed(inbox.bea).get(READ)) == DENIED
    assert reply(Client().get(READ)) == UNAUTHENTICATED
    assert reply(luis.get(READ)) == NOT_FOUND  # A no es suya
    found = ana.get(READ)
    assert found.status_code == 200 and found.json() == [
        {"day": str(now), "kind": "IMAGE", "urls_issued": 6},
        {"day": str(now - dt.timedelta(days=29)), "kind": "AUDIO", "urls_issued": 7},
    ]
    give(b, inbox.m_luis, {"audit.view": None})
    assert luis.get("/api/v1/o/org-b/conversations/media-views/").json() == [
        {"day": str(now), "kind": "IMAGE", "urls_issued": 40}
    ]
    assert migrator.execute(ROWS).fetchall() == rows  # leer no cuenta
