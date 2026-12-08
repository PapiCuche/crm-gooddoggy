"""MEDIA-12b (#1396): toda zona que la app acepta para una organización o una sucursal la conoce
PostgreSQL. Un nombre antiguo (`US/Eastern`) se guarda como la zona que nombra, con la misma hora,
al fijarlo y en las filas que ya lo tenían (`organizations/0015`). PostgreSQL real con `crm_app`,
sesión y motor de autorización. Datos ficticios."""

import datetime as dt
import threading
from importlib import import_module, resources
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection, transaction

from apps.organizations.branches import _timezones, branch_timezone, create_branch
from apps.organizations.zones import LEGACY_ZONES
from core.tenancy.scope import tenant_scope
from tests import test_authorization, test_self_context
from tests.conftest import migrator_conninfo
from tests.test_anti_escalation import audit
from tests.test_authorization import give
from tests.test_branch_writes import create, send
from tests.test_memberships import ctx
from tests.test_pipelines_tables import as_migrator
from tests.test_self_context import signed

world, real_stack = test_authorization.world, test_self_context.real_stack
type DB = psycopg.Connection[Any]
MIGRATION = "apps.organizations.migrations.0015_canonical_timezones"
ORG = "SELECT slug, timezone FROM organizations ORDER BY slug"
BRANCHES = "SELECT code, timezone FROM branches ORDER BY code"
OFFSETS = (  # el desfase que PostgreSQL da a cada zona en ese instante
    "SELECT z, (%s::timestamptz AT TIME ZONE z) - (%s::timestamptz AT TIME ZONE 'UTC')"
    " FROM unnest(%s::text[]) AS z"
)
DAY, START, END = dt.timedelta(days=1), dt.datetime(1970, 1, 1, tzinfo=dt.UTC), 2041


def changes(name: str) -> list[tuple[dt.datetime, Any]]:
    """Cada cambio de hora de la zona de 1970 a 2040, al segundo: un día tras otro y, donde
    cambia, se busca el segundo. Dos cambios el mismo día se verían como ninguno. Los datos, los del
    paquete `tzdata` (de donde sale la tabla) para las dos zonas: `ZoneInfo(name)` leería primero
    los del sistema, y los datos del sistema y los del paquete pueden no coincidir, en cualquier
    sentido (CI: `America/Winnipeg` del sistema y `Canada/Central` del paquete, #1400)."""
    with resources.files("tzdata.zoneinfo").joinpath(*name.split("/")).open("rb") as data:
        zone = ZoneInfo.from_file(data, key=name)

    def at(t: dt.datetime) -> tuple[Any, Any]:
        local = t.astimezone(zone)
        return local.utcoffset(), local.dst()

    found, t, state = [], START, at(START)
    while t.year < END:
        if (now := at(t + DAY)) != state:
            low, high = t, t + DAY
            while high - low > dt.timedelta(seconds=1):
                mid = low + (high - low) / 2
                low, high = (mid, high) if at(mid) == state else (low, mid)
            found.append((high, now))
            state = now
        t += DAY
    return found


def test_each_legacy_name_gives_the_same_time_as_its_zone_from_1970_to_2040() -> None:
    accepted, cache = _timezones(), dict[str, list[tuple[dt.datetime, Any]]]()
    for alias, zone in LEGACY_ZONES.items():
        assert alias in accepted and zone in accepted and zone not in LEGACY_ZONES, alias
        if zone not in cache:
            cache[zone] = changes(zone)
        assert changes(alias) == cache[zone], f"{alias} -> {zone}"
    assert len(cache["America/New_York"]) > 100  # sí ve el horario de verano
    assert changes("EST") == changes("America/Panama") == []  # `EST` nunca lo tuvo


def test_every_zone_the_app_accepts_is_one_postgresql_knows(migrator: DB) -> None:
    """Si un `tzdata` o una imagen de PostgreSQL nuevos dejan una zona fuera, falla aquí: sin esto,
    `media_views_today()` volvería a contar esa organización por el día UTC. Y PostgreSQL le da el
    desfase de `zoneinfo` en invierno y en verano: un nombre que también fuera una abreviatura de
    PostgreSQL (`CET`) tomaría su desfase fijo. Instantes de 2025, para que la diferencia de versión
    entre el `tzdata` del sistema y el de la imagen no cuente."""
    known = {row[0] for row in migrator.execute("SELECT name FROM pg_timezone_names")}
    zones = sorted({branch_timezone(zone) for zone in _timezones()})
    missing = [zone for zone in zones if zone not in known]
    assert missing == [], (
        f"add them to LEGACY_ZONES in apps/organizations/zones.py, with a NEW data migration"
        f" (organizations 0015 already ran): {missing}"
    )
    for instant in (
        dt.datetime(2025, 1, 15, 12, tzinfo=dt.UTC),
        dt.datetime(2025, 7, 15, 12, tzinfo=dt.UTC),
    ):
        found = migrator.execute(OFFSETS, [instant, instant, zones]).fetchall()
        wrong = [(z, o) for z, o in found if o != instant.astimezone(ZoneInfo(z)).utcoffset()]
        assert len(found) == len(zones) and wrong == [], (instant, wrong)
    for zone in ("US/Eastern", "Asia/Calcutta", "CET", "EST5EDT"):  # el `22023` de MEDIA-12
        migrator.execute("SELECT now() AT TIME ZONE %s", [branch_timezone(zone)])


@pytest.mark.usefixtures("tenant_db")
def test_a_legacy_name_is_stored_as_its_zone_and_audited_so(world: Any, migrator: DB) -> None:
    give(world.a, world.membership, {"organization.view": None, "organization.manage": None,
                                     "branches.manage": None})  # fmt: skip
    ana, url = signed(world.ana), "/api/v1/o/org-a/organization/"
    saved = send(ana, "patch", url, {"timezone": "US/Eastern"})
    assert (saved.status_code, saved.json()) == (200, {"timezone": "America/New_York"})
    assert send(ana, "patch", url, {"timezone": "America/New_York"}).status_code == 200
    assert send(ana, "patch", url, {"timezone": "EST5EDT"}).status_code == 200  # la misma
    for wrong in ("us/eastern", "US/Eastern ", "US/Eastern/", "US"):  # nada más se afloja
        assert send(ana, "patch", url, {"timezone": wrong}).status_code == 400
    made = create(ana, {"code": "CAL", "name": "Calcuta", "timezone": "Asia/Calcutta"})
    assert made.json()["timezone"] == "Asia/Kolkata"
    path = f"/api/v1/o/org-a/branches/{made.json()['id']}/"
    assert send(ana, "patch", path, {"timezone": "Japan"}).json()["timezone"] == "Asia/Tokyo"
    row = "SELECT xmin::text, updated_at FROM branches"
    before = migrator.execute(row).fetchall()
    again = send(ana, "patch", path, {"timezone": "Japan"})  # el alias de la que ya tiene
    assert (again.status_code, again.json()["timezone"]) == (200, "Asia/Tokyo")
    assert migrator.execute(row).fetchall() == before  # ni un `UPDATE`
    assert migrator.execute(ORG).fetchall() == [
        ("org-a", "America/New_York"),
        ("org-b", "America/Lima"),
    ]
    assert migrator.execute(BRANCHES).fetchall() == [("CAL", "Asia/Tokyo")]
    rows = audit(migrator)
    assert rows[0][:4] == ("organization.timezone_changed", "organization", world.a,
                           {"timezone": ["America/Lima", "America/New_York"]})  # fmt: skip
    assert rows[1][0] == "branch.created" and rows[1][3]["timezone"] == [None, "Asia/Kolkata"]
    assert rows[2][0] == "branch.updated" and rows[2][3] == {
        "timezone": ["Asia/Kolkata", "Asia/Tokyo"]
    }
    assert len(rows) == 3  # la misma zona, por su nombre antiguo o no: ni escribe ni audita


def seed(world: Any, migrator: DB) -> dict[str, Any]:
    """Un alias en `org-a` y en una de sus sucursales; zonas canónicas en las demás y en `org-b`."""
    ids = {}
    for org, code in ((world.a, "OLD"), (world.a, "NEW"), (world.b, "ALIEN")):
        with tenant_scope(ctx(org)) as tenant:
            ids[code] = create_branch(tenant, code=code, name=code.title()).pk
    up = "UPDATE {} SET timezone = %s WHERE id = %s"
    migrator.execute(up.format("organizations"), ["Europe/Kiev", world.a])
    migrator.execute(up.format("organizations"), ["Europe/Amsterdam", world.b])  # PG la conoce
    migrator.execute(up.format("branches"), ["GB", ids["OLD"]])
    migrator.execute(up.format("branches"), ["UTC", ids["ALIEN"]])
    migrator.execute("DELETE FROM audit_logs")
    return ids


@pytest.mark.usefixtures("tenant_db")
def test_the_migration_fixes_only_legacy_names_audits_each_once_and_backwards_does_nothing(
    world: Any, migrator: DB
) -> None:
    ids = seed(world, migrator)
    try:
        with as_migrator():
            call_command("migrate", "organizations", "0014", verbosity=0)
        assert migrator.execute(ORG).fetchall() == [
            ("org-a", "Europe/Kiev"),
            ("org-b", "Europe/Amsterdam"),
        ]
        with as_migrator():
            call_command("migrate", "organizations", "0015", verbosity=0)
        fixed = [("org-a", "Europe/Kyiv"), ("org-b", "Europe/Amsterdam")]
        branches = [("ALIEN", "UTC"), ("NEW", "America/Lima"), ("OLD", "Europe/London")]
        assert migrator.execute(ORG).fetchall() == fixed
        assert migrator.execute(BRANCHES).fetchall() == branches
        expected: list[tuple[Any, ...]] = [
            ("organization.timezone_changed", "organization", world.a,
             {"timezone": ["Europe/Kiev", "Europe/Kyiv"]}, {}, None),
            ("branch.updated", "branch", ids["OLD"],
             {"timezone": ["GB", "Europe/London"]}, {}, None),
        ]  # fmt: skip
        assert audit(migrator) == expected
        system = "SELECT actor_type, organization_id, entity_label FROM audit_logs ORDER BY action"
        assert migrator.execute(system).fetchall() == [("SYSTEM", world.a, None)] * 2
        with as_migrator():
            call_command("migrate", "organizations", "0014", verbosity=0)  # hacia atrás: nada
            assert migrator.execute(ORG).fetchall() == fixed
            call_command("migrate", "organizations", "0015", verbosity=0)  # otra vez: nada
        assert migrator.execute(BRANCHES).fetchall() == branches and audit(migrator) == expected
        with connection.schema_editor() as editor, pytest.raises(RuntimeError, match="BYPASSRLS"):
            import_module(MIGRATION).canonical(None, editor)  # `crm_app`: RLS le esconde todo
        limits = "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
        with as_migrator(), transaction.atomic(), connection.schema_editor() as editor:
            import_module(MIGRATION).canonical(None, editor)
            with connection.cursor() as cursor:
                cursor.execute(limits)
                assert cursor.fetchone() == ("5s", "15s")  # acotada, solo en su transacción
            transaction.set_rollback(True)
    finally:
        with as_migrator():
            call_command("migrate", "organizations", verbosity=0)


@pytest.mark.usefixtures("tenant_db")
def test_a_row_held_by_someone_else_makes_it_fail_whole_after_the_lock_timeout(
    world: Any, migrator: DB
) -> None:
    seed(world, migrator)
    held, go = threading.Event(), threading.Event()

    def hold() -> None:
        with psycopg.connect(migrator_conninfo()) as other:
            other.execute("SELECT 1 FROM organizations WHERE id = %s FOR UPDATE", [world.a])
            held.set()
            go.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        with as_migrator():
            call_command("migrate", "organizations", "0014", verbosity=0)
            with pytest.raises(Exception) as caught:
                call_command("migrate", "organizations", "0015", verbosity=0)
        assert isinstance(caught.value.__cause__, psycopg.errors.LockNotAvailable)
        assert migrator.execute(BRANCHES).fetchall()[2] == ("OLD", "GB")  # ni la sucursal
    finally:
        go.set()
        holder.join()
        with as_migrator():
            call_command("migrate", "organizations", verbosity=0)
    assert migrator.execute(ORG).fetchall()[0] == ("org-a", "Europe/Kyiv")
