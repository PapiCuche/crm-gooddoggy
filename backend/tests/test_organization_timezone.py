"""F11-11 (#1217): `organizations.timezone`, su cambio por quien administra la organización (con
auditoría) y el horario de las automatizaciones en esa zona. PostgreSQL real con `crm_app`, sesión
y motor de autorización. Datos ficticios."""

import datetime as dt
from collections import Counter
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from django.db import IntegrityError
from django.test import Client

from apps.access.catalog import ROLE_TEMPLATES
from apps.automations import quote_rule, sweep
from apps.organizations import branches
from apps.organizations.branches import set_organization_timezone
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests import test_authorization, test_automations_sweep, test_self_context
from tests.logs import log_text
from tests.test_anti_escalation import audit, race
from tests.test_authorization import give
from tests.test_automations_sweep import answer, events, runs, tick, waiting
from tests.test_branch_writes import DENIED, send
from tests.test_conversations_awaiting_reply import app_conninfo
from tests.test_memberships import ctx
from tests.test_self_context import NOT_FOUND, reply, signed

world, crm, w = test_authorization.world, test_automations_sweep.crm, test_automations_sweep.w
step_one_only = test_automations_sweep.step_one_only  # autouse: el paso 2 tiene sus pruebas
real_stack = test_self_context.real_stack  # autouse: middleware y sesión reales
pytestmark = pytest.mark.usefixtures("tenant_db")
type DB = psycopg.Connection[Any]
URL = "/api/v1/o/{}/organization/"
ZONES = "SELECT slug, name, timezone, xmin::text FROM organizations ORDER BY slug"
SET_ZONE = "UPDATE organizations SET timezone = %s WHERE id = %s"


def patch(client: Client, body: Any, org: str = "org-a") -> Any:
    return send(client, "patch", URL.format(org), body)


@pytest.fixture
def owner(world: Any) -> Client:
    give(world.a, world.membership, {"organization.view": None, "organization.manage": None})
    return signed(world.ana)


def test_the_old_image_writes_still_fit_and_the_table_takes_only_zone_shapes(
    orgs: dict[str, Any], migrator: DB
) -> None:
    assert {row[2] for row in migrator.execute(ZONES)} == {"America/Lima"}  # el INSERT de conftest
    new = uuid4()
    with psycopg.connect(app_conninfo(), autocommit=True) as app:  # `crm_app`, como en producción
        app.execute(  # lo que escribe `create_organization` de main, sin la columna
            "INSERT INTO organizations (id, slug, name, status, created_at)"
            " VALUES (%s, 'org-c', 'Org C', 'ACTIVE', now())", [new],
        )  # fmt: skip
        app.execute("UPDATE organizations SET name = 'C', status = 'TRIAL' WHERE id = %s", [new])
        found = app.execute("SELECT timezone FROM organizations WHERE id = %s", [new])
        assert found.fetchone() == ("America/Lima",)
        for good in ("UTC", "Etc/GMT+5", "America/Port-au-Prince", "America/New_York"):
            app.execute(SET_ZONE, [good, new])
        for bad in ("", "../etc/passwd", "/etc/localtime", " UTC", "UTC;", "5/Zone", "Ñu/Ñoa"):
            with pytest.raises(psycopg.errors.CheckViolation) as caught:
                app.execute(SET_ZONE, [bad, new])
            assert caught.value.diag.constraint_name == "organizations_timezone_ck"
        with pytest.raises(psycopg.errors.NotNullViolation):
            app.execute(SET_ZONE, [None, new])
        with pytest.raises(psycopg.errors.StringDataRightTruncation):
            app.execute(SET_ZONE, ["A" * 65, new])
    assert migrator.execute("SELECT timezone FROM organizations WHERE id = %s", [new]).fetchone() \
        == ("America/New_York",)  # fmt: skip


def test_the_owner_changes_the_zone_once_and_it_is_audited(
    world: Any, owner: Client, migrator: DB
) -> None:
    body = {"timezone": "America/New_York", "organization_id": str(world.b), "name": "Otra"}
    assert reply(patch(owner, body)) == (200, b'{"timezone":"America/New_York"}')
    changes = {"timezone": ["America/Lima", "America/New_York"]}
    assert audit(migrator) == [
        ("organization.timezone_changed", "organization", world.a, changes, {}, world.ana.pk)
    ]
    stored = migrator.execute(ZONES).fetchall()
    assert [row[:3] for row in stored] == [
        ("org-a", "Org A", "America/New_York"), ("org-b", "Org B", "America/Lima"),
    ]  # fmt: skip
    assert patch(owner, {"timezone": "America/New_York"}).status_code == 200
    assert migrator.execute(ZONES).fetchall() == stored  # la misma zona: ni un `UPDATE`
    assert len(audit(migrator)) == 1


@pytest.mark.parametrize(
    "value",
    ["", "Marte/Olympus", "Factory", "localtime", "America", "../etc/passwd", "A" * 65, None, 5,
     ["UTC"], {"zone": "UTC"}, False, " UTC", "UTC ", "America/Lima\n", {}],
)  # fmt: skip
def test_a_zone_that_is_not_iana_is_a_400_without_echo_or_write(
    world: Any, owner: Client, migrator: DB, value: Any
) -> None:
    before = migrator.execute(ZONES).fetchall()  # `{}`: el cuerpo sin `timezone` (F11-11b)
    refused = patch(owner, value if value == {} else {"timezone": value})
    assert refused.status_code == 400 and refused.json()["code"] == "VALIDATION_ERROR"
    assert list(refused.json()["fields"]) == ["timezone"]
    assert not isinstance(value, str) or len(value) < 4 or value not in refused.content.decode()
    assert migrator.execute(ZONES).fetchall() == before and audit(migrator) == []


def test_only_who_manages_the_organization_changes_it_and_only_its_own(
    world: Any, migrator: DB
) -> None:
    holders = {t.code for t in ROLE_TEMPLATES if "organization.manage" in t.grants}
    assert holders == {"owner"}  # el Administrador de plantilla, no
    before, body = migrator.execute(ZONES).fetchall(), {"timezone": "UTC"}
    assert patch(Client(), body).status_code == 401
    client = signed(world.ana)
    assert reply(patch(client, body)) == DENIED
    give(world.a, world.membership, {"organization.view": None, "settings.manage": None,
                                     "branches.manage": None})  # fmt: skip
    assert reply(patch(client, body)) == DENIED  # leer o administrar otras cosas no basta
    give(world.a, world.membership, {"organization.manage": None})
    for org in ("org-b", "no-existe"):
        assert reply(patch(client, body, org)) == NOT_FOUND
    for method in ("put", "post", "delete"):
        assert reply(send(client, method, URL.format("org-a"), body)) == DENIED
    assert migrator.execute(ZONES).fetchall() == before and audit(migrator) == []
    assert patch(client, body).json() == body


def test_who_sees_the_organization_reads_its_zone_and_nothing_else(
    world: Any, migrator: DB
) -> None:
    migrator.execute(SET_ZONE, ["America/New_York", world.b])  # la de B no se ve desde A
    assert Client().get(URL.format("org-a")).status_code == 401
    client = signed(world.ana)
    assert reply(client.get(URL.format("org-a"))) == DENIED  # sin `organization.view`
    give(world.a, world.membership, {"automations.view": None, "settings.manage": None})
    assert reply(client.get(URL.format("org-a"))) == DENIED
    admin = next(t for t in ROLE_TEMPLATES if t.code == "admin")  # sin `organization.manage`
    grants: dict[str, str | None] = {**admin.grants}
    give(world.a, world.membership, grants)
    assert reply(client.get(URL.format("org-a"))) == (200, b'{"timezone":"America/Lima"}')
    assert reply(patch(client, {"timezone": "UTC"})) == DENIED  # la ve y no la cambia
    for org in ("org-b", "no-existe"):
        assert reply(client.get(URL.format(org))) == NOT_FOUND
    assert audit(migrator) == []


def test_two_changes_at_once_queue_and_each_audits_what_it_found(world: Any, migrator: DB) -> None:
    def to(zone: str) -> tuple[Any, Any]:
        return world.ana, lambda tenant: set_organization_timezone(tenant, zone)

    race(world.a, {"first": to("UTC"), "second": to("America/New_York")}, hold="first")
    assert [row[3] for row in audit(migrator)] == [
        {"timezone": ["America/Lima", "UTC"]}, {"timezone": ["UTC", "America/New_York"]},
    ]  # fmt: skip
    race(world.a, {"first": to("UTC"), "second": to("UTC")}, hold="first")
    assert len(audit(migrator)) == 3  # el segundo ya la encontró así: ni escribe ni audita


def test_the_command_validates_and_writes_all_or_nothing(
    world: Any, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_scope(ctx(world.a, world.ana)) as tenant:
        for bad in (None, 5, "Factory"):
            with pytest.raises(ValueError, match="timezone"):
                set_organization_timezone(tenant, bad)

        def unaudited(*args: Any, **kwargs: Any) -> None:
            raise IntegrityError("sin auditoría")

        monkeypatch.setattr(branches, "record", unaudited)
        with pytest.raises(IntegrityError, match="sin auditoría"):
            set_organization_timezone(tenant, "UTC")
    assert {row[2] for row in migrator.execute(ZONES)} == {"America/Lima"}  # deshecho


def at(w: Any, utc: str) -> Counter[str]:
    w.clock[0] = dt.datetime.fromisoformat(utc).replace(tzinfo=dt.UTC)
    return sweep.evaluate(TenantContext(w.a, "celery"))


def test_an_organization_in_new_york_sweeps_in_its_hours_across_dst(w: Any, migrator: DB) -> None:
    migrator.execute(SET_ZONE, ["America/New_York", w.a])
    waiting(w, assigned_user_id=w.vera.pk)
    assert at(w, "2030-03-09T13:30") == Counter()  # sábado 08:30 EST: cerrado
    assert at(w, "2030-03-11T13:30") == Counter(simulated=1)  # lunes 09:30 EDT (en Lima, 08:30)
    waiting(w, assigned_user_id=w.vera.pk)
    assert at(w, "2030-07-08T23:30") == Counter()  # lunes 19:30 EDT (en Lima, 18:30: abierto)
    assert at(w, "2030-11-04T23:30") == Counter(simulated=1)  # lunes 18:30 EST, ya sin DST
    migrator.execute(SET_ZONE, ["America/Lima", w.a])  # se relee en cada pasada
    waiting(w, assigned_user_id=w.vera.pk)
    assert at(w, "2031-07-08T13:30") == Counter()  # martes 08:30 en Lima (09:30 EDT)
    assert at(w, "2031-07-08T14:00") == Counter(simulated=1)  # 09:00 en Lima


def test_a_bad_stored_zone_fails_closed_once_per_pass_and_other_orgs_still_run(
    w: Any, migrator: DB, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    answered, failed = (waiting(w, assigned_user_id=w.vera.pk) for _ in range(2))
    test_automations_sweep.fails_once(monkeypatch, failed)  # un `FAILED` que toca reintentar
    assert tick(w) == Counter(simulated=1, failed=1)
    answer(w, answered)
    migrator.execute(  # las dos reglas en `SIMULATE`: una sola lectura y un solo `ERROR`
        "INSERT INTO automation_rules (organization_id, key, mode, params, version,"
        " simulate_since) VALUES (%s, %s, 'SIMULATE', '{}', 1, now())", [w.a, quote_rule.KEY],
    )  # fmt: skip
    migrator.execute(SET_ZONE, ["Marte/Olympus", w.a])  # la forma pasa el CHECK; la zona no abre
    waiting(w, assigned_user_id=w.vera.pk)
    before = runs(migrator)
    caplog.clear()
    w.clock[0] += dt.timedelta(days=7)  # lunes 12:00 en Lima: en horario con cualquier zona real
    a_side = sweep.evaluate(TenantContext(w.a, "celery"), (sweep.Pass, quote_rule.QuotePass))
    assert a_side == Counter(closed=1)  # lo que terminó se cierra; nada nuevo ni reintentos (M9)
    assert sorted(r[3] for r in runs(migrator)) == ["CLOSED", "FAILED"] and len(before) == 2
    assert migrator.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
    [bad] = events(caplog, "automations.bad_timezone")
    assert bad["organization_id"] == str(w.a) and "Marte" not in log_text(caplog)
    test_automations_sweep.rule(migrator, w.b)
    waiting(w, w.b)
    assert sweep.evaluate(TenantContext(w.b, "celery")) == Counter(no_recipient=1)  # B, sí
    migrator.execute("UPDATE automation_rules SET mode = 'OFF', simulate_since = NULL")
    retire = sweep.evaluate(TenantContext(w.a, "celery"), (sweep.Pass, quote_rule.QuotePass))
    assert retire == Counter(retired=1)  # el `FAILED`, retirado
    assert len(events(caplog, "automations.bad_timezone")) == 1  # en `OFF` no hay horario
