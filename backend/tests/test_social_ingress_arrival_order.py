"""F7b-04f (#1426): dentro de una entrega, los ítems de Instagram y Messenger se procesan en el
orden en que llegan, no en el de su clave (`fb:msg:<cuenta>:<mid>`, `ig:…`), como WhatsApp desde
F7-13d20. La inserción sigue en orden de clave (el de los bloqueos); el id, que ordena el reclamo y
de ahí el chat, es el de la llegada (`0105`). Cada caso comprueba antes que el orden de las claves
no es el de llegada: no puede pasar por suerte.
PostgreSQL real con `crm_app` y el simulador de Meta; ids sintéticos."""

import logging
import threading
import time
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.core.management import call_command
from django.db import DataError, IntegrityError, ProgrammingError, connection, transaction
from psycopg.types.json import Jsonb

from apps.conversations import ingest_alerts, ingress
from apps.conversations.models import Message
from core.ids import new_id
from core.observability import reporting
from core.tenancy.scope import tenant_scope
from tests.meta_sim import social, webhooks
from tests.meta_sim.social import CHANNELS, INSTAGRAM, MESSENGER, PAGE_ID
from tests.test_conversations_tables import world
from tests.test_ingress_arrival_order import v7
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator
from tests.test_social_inbound import social_world
from tests.test_webhook_ingress import rows

__all__ = ["channel", "social_world", "world"]  # las fixtures, para pytest
DB = psycopg.Connection[Any]
DATABASE = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
MINE = import_module("apps.conversations.migrations.0105_social_ingress_arrival_ids")
LATEST = import_module("apps.conversations.migrations.0106_social_other_hash_from_key")
WITH_ID = "SELECT public.webhook_ingress_insert_social_with_id(%s, %s, %s, %s, %s, %s, %s)"
OLD = "SELECT public.webhook_ingress_insert_social(%s, %s, %s, %s, %s, %s)"
ARGS = "text, text, text, text, text, jsonb"
SIGNATURES = (
    f"webhook_ingress_insert_social({ARGS})",
    f"webhook_ingress_insert_social_with_id({ARGS}, uuid)",
)
NAMES = {MESSENGER: "fb", INSTAGRAM: "ig"}
ALERT = ingest_alerts.ID_EVENT


def by_id(migrator: DB) -> list[str]:
    return [k for (k,) in migrator.execute("SELECT event_key FROM webhook_ingress ORDER BY id")]


def against_arrival(keys: list[str]) -> list[str]:
    assert sorted(keys) != keys, "en orden de clave el caso pasaría por suerte"
    return keys


def key(net: social.Channel, tag: str, mid: str) -> str:
    return f"{NAMES[net]}:{tag}:{net.account}:{mid}"


def chat(org: Any) -> list[str]:
    """Los cuerpos en el orden del chat (`-id`, `api/messages.py`), del más antiguo al último."""
    with tenant_scope(ctx(org)):
        return list(Message.objects.order_by("-id").values_list("body", flat=True))[::-1]


@pytest.fixture
def inserted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Las claves en el orden en que se mandan a insertar (`ORDER BY a.n`): el de los bloqueos."""
    found: list[str] = []
    real = ingress._insert_all

    def spy(pairs: list[Any]) -> int:
        found.extend(i.key for _, i in pairs)
        return real(pairs)

    monkeypatch.setattr(ingress, "_insert_all", spy)
    return found


class Spy:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any], list[str]]] = []

    def capture_message(self, message: str, context: Any = None, fingerprint: Any = None) -> None:
        self.messages.append((message, dict(context or {}), list(fingerprint or [])))


@pytest.fixture
def reported(monkeypatch: pytest.MonkeyPatch) -> Spy:
    """Un reporte espía, el aviso del proceso sin dar y el reloj monótono en 1000."""
    spy = Spy()
    monkeypatch.setattr(reporting, "reporter", lambda: spy)
    monkeypatch.setattr(ingest_alerts, "_id_alerted", None)
    monkeypatch.setattr(ingest_alerts, "_now", lambda: 1000.0)
    return spy


@DATABASE
@pytest.mark.parametrize("net", CHANNELS, ids=["messenger", "instagram"])
def test_a_customer_s_messages_show_in_arrival_order_although_their_mids_sort_the_other_way(
    social_world: SimpleNamespace, migrator: DB, inserted: list[str], net: social.Channel
) -> None:
    mids = [f"m_SIMARR{n:06d}" for n in (9, 5, 1)]
    keys = against_arrival([key(net, "msg", m) for m in mids])
    events = [social.text(net, f"Mensaje {n}", mid=m) for n, m in enumerate(mids)]
    assert post(social.signed(net, *events)).status_code == 200
    assert by_id(migrator) == keys and inserted == sorted(keys)
    assert ingress.process() == {"PROCESSED": 3}
    assert chat(social_world.a) == ["Mensaje 0", "Mensaje 1", "Mensaje 2"]


@DATABASE
@pytest.mark.parametrize("net", CHANNELS, ids=["messenger", "instagram"])
def test_a_delete_after_its_message_and_an_early_read_follow_arrival_with_statuses_last(
    social_world: SimpleNamespace, migrator: DB, inserted: list[str], net: social.Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """`del` < `msg` por clave: antes el borrado se procesaba delante de su mensaje. ADR-035 §5:
    un borrado no borra lo ya registrado (se cuenta), en cualquier orden. Una lectura que llega
    antes se reclama después de lo demás, como en WhatsApp."""
    mid = "m_SIMARRDEL001"
    seen = social.read(net, mid=mid)
    said, gone = social.text(net, "Lo borro", mid=mid), social.flagged(net, "is_deleted", mid=mid)
    arrived = [seen, said, gone]
    assert post(social.signed(net, *arrived)).status_code == 200
    read = next(k for k in rows(migrator) if ":read:" in k)
    message, deleted = key(net, "msg", mid), key(net, "del", mid)
    assert inserted == sorted([read, message, deleted]) == [deleted, message, read]
    assert by_id(migrator) == [message, deleted, read]
    claimed: list[UUID] = []
    real = ingress.claim

    def spy(*args: Any, **kwargs: Any) -> list[Any]:
        batch = real(*args, **kwargs)
        claimed.extend(c.id for c in batch)
        return batch

    monkeypatch.setattr(ingress, "claim", spy)
    ingress.process()
    found = {k: (r["status"], r["ignored_reason"]) for k, r in rows(migrator).items()}
    assert found[message] == ("PROCESSED", None) and found[deleted] == ("IGNORED", "DELETED")
    assert chat(social_world.a) == ["Lo borro"]  # el mensaje sigue: el borrado solo se cuenta
    ids = {r["id"]: k for k, r in rows(migrator).items()}
    assert [ids[i] for i in claimed] == [message, deleted, read]  # reclamados en ese orden


@DATABASE
@pytest.mark.parametrize(
    "bad",
    [None, uuid4(), "variant", "past", "future", UUID(int=0), "v1"],
    ids=["null", "v4", "variant", "past", "future", "nil", "v1"],
)
def test_the_function_refuses_an_id_that_is_not_a_v7_of_now_as_crm_app(
    bad: Any, migrator: DB
) -> None:
    """`22000`: un fallo de la aplicación, no del ítem; la ruta responde 503 y nada se guarda."""
    now = int(time.time() * 1000)
    bad = {"variant": v7(now, 0b11), "past": v7(now - 6 * 60_000), "future": v7(now + 6 * 60_000),
           "v1": UUID("c232ab00-9414-11ec-b3c8-9f6bdeced846")}.get(bad, bad)  # fmt: skip
    args = ["meta", "fb:msg:k", "message", "MESSENGER", PAGE_ID, Jsonb({"mid": "k"}), bad]
    with pytest.raises(DataError) as error, transaction.atomic():
        ingress._bound(WITH_ID, args)
    assert error.value.__cause__.sqlstate == "22000"  # type: ignore[union-attr]
    assert "22000" not in ingress.REFUSABLE
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (0,)


@DATABASE
def test_the_function_takes_a_v7_of_now_once_per_key_as_crm_app(migrator: DB) -> None:
    now = int(time.time() * 1000)
    early, late = v7(now - 4 * 60_000), v7(now + 4 * 60_000)

    def call(key: str, id_: Any, kind: str = "message", platform: str = "MESSENGER") -> Any:
        args = ["meta", key, kind, platform, PAGE_ID, Jsonb({"mid": f"p-{key}"}), id_]
        return ingress._bound(WITH_ID, args)

    assert call("fb:msg:k", early) == [(early,)]
    assert call("fb:msg:k", late) == [(None,)]  # el reenvío de Meta con otro id: no duplica
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        call("fb:msg:j", early)  # el id de otra fila: error, nunca en silencio
    assert error.value.__cause__.diag.constraint_name == "webhook_ingress_pkey"  # type: ignore[union-attr]
    assert call("fb:msg:j", late) == [(late,)]
    for key_, kind, platform in (("fb:msg:x", "otra", "MESSENGER"), ("ig:msg:x", "message",
                                 "MESSENGER"), ("fb:msg:x", "message", "WHATSAPP")):  # fmt: skip
        with pytest.raises(DataError) as refused, transaction.atomic():  # la validación de 0040
            call(key_, v7(now), kind, platform)
        assert refused.value.__cause__.sqlstate == "22023"  # type: ignore[union-attr]
    with pytest.raises(ProgrammingError) as denied, transaction.atomic():
        with connection.cursor() as cursor:  # `crm_app` sigue sin tocar la tabla
            cursor.execute("UPDATE webhook_ingress SET id = %s", [v7(now)])
    assert denied.value.__cause__.sqlstate == "42501"  # type: ignore[union-attr]
    assert by_id(migrator) == ["fb:msg:k", "fb:msg:j"]


@DATABASE
def test_a_bad_id_from_the_app_is_a_503_and_an_alert_never_a_dead_item(
    social_world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    reported: Spy, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Meta reintenta Instagram y Messenger 36 h (ADR-035 §4): un fallo así no queda `DEAD`, se
    responde 503 y avisa `meta.alert.ingress_id_refused` (solo cifras, como `clock_skew`)."""
    caplog.set_level(logging.DEBUG)
    delivery = social.signed(MESSENGER, social.text(MESSENGER, "Hola privado", mid="m_SIMARR503"))
    monkeypatch.setattr(ingress, "new_id", uuid4)
    assert post(delivery).status_code == 503 and post(delivery).status_code == 503
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (0,)
    assert reported.messages == [(ALERT, {"items": 1}, [ALERT])]  # una vez por calma y proceso
    logged = [r for r in caplog.records if ALERT in str(r.msg)]
    assert len(logged) == 1 and logged[0].levelno == logging.ERROR
    text = " ".join(str(r.__dict__) for r in caplog.records)
    assert "m_SIMARR503" not in text and "privado" not in text and social.PSID not in text
    monkeypatch.setattr(ingest_alerts, "_now", lambda: 1000.0 + ingest_alerts.SKEW_QUIET)
    assert post(delivery).status_code == 503 and len(reported.messages) == 2  # pasada la calma
    monkeypatch.setattr(ingress, "new_id", new_id)
    assert post(delivery).status_code == 200 and len(rows(migrator)) == 1
    assert post(delivery).status_code == 200 and len(rows(migrator)) == 1  # el reenvío: igual
    assert len(reported.messages) == 2


def test_only_a_22000_store_failure_raises_the_id_alert(reported: Spy) -> None:
    ingest_alerts.store_failed("40P01", 3)
    ingest_alerts.store_failed(None, 3)
    assert reported.messages == []
    ingest_alerts.store_failed("22000", 3)
    ingest_alerts.store_failed("22000", 3)
    assert reported.messages == [(ALERT, {"items": 3}, [ALERT])]


@DATABASE
def test_the_old_function_takes_a_database_id_of_now_and_stays_idempotent(migrator: DB) -> None:
    """La imagen anterior (ADR-033 §7) sigue llamando a la de seis argumentos, sin id."""
    before = migrator.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
    args = ["meta", "fb:msg:old", "message", "MESSENGER", PAGE_ID, Jsonb({"mid": "o"})]
    assert ingress._bound(OLD, args)[0][0] is not None
    assert ingress._bound(OLD, args) == [(None,)]
    (found,) = migrator.execute(
        "SELECT uuid_extract_version(id), uuid_extract_timestamp(id) >= date_trunc("
        "'milliseconds', %s::timestamptz) FROM webhook_ingress",
        [before],
    ).fetchall()
    assert found == (7, True)


@DATABASE
def test_two_overlapping_deliveries_never_deadlock_with_each_other_or_the_old_image(
    migrator: DB,
) -> None:
    """Conexiones reales: dos entregas nuevas con las mismas claves en órdenes opuestos y la
    imagen anterior (seis argumentos, en orden de clave) a la vez: sin `40P01`, cada clave una
    vez."""
    forward = [social.text(MESSENGER, "Hola", mid=f"m_SIMOVL{n:05d}") for n in range(200)]
    keys = [key(MESSENGER, "msg", m["message"]["mid"]) for m in forward]
    deliveries = [social.signed(MESSENGER, *events) for events in (forward, forward[::-1])]
    start, outcome = threading.Barrier(3), []

    def new(delivery: webhooks.Delivery) -> None:
        try:
            start.wait(timeout=10)
            outcome.append(post(delivery).status_code)
        finally:
            connection.close()

    def old() -> None:  # lo que hacía `store` antes: en orden de clave, con la función anterior
        try:
            start.wait(timeout=10)
            with transaction.atomic():
                for k in sorted(keys):
                    ingress._bound(OLD, ["meta", k, "message", "MESSENGER", PAGE_ID, Jsonb({})])
            outcome.append(200)
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(getattr(error.__cause__, "sqlstate", type(error).__name__))
        finally:
            connection.close()

    threads = [threading.Thread(target=new, args=(d,)) for d in deliveries]
    threads.append(threading.Thread(target=old))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert outcome == [200] * 3 and sorted(rows(migrator)) == sorted(keys)


@DATABASE
def test_the_migration_adds_the_function_and_wraps_the_old_one_in_place_both_ways(
    migrator: DB,
) -> None:
    procs = (
        "SELECT p.oid, p.prosrc, p.proacl::text, p.prosecdef, pg_get_userbyid(p.proowner),"
        " p.proconfig FROM pg_proc p WHERE p.oid = ANY(SELECT to_regprocedure(s)"
        " FROM unnest(%s::text[]) AS s) ORDER BY p.pronargs"
    )
    now = migrator.execute(procs, [list(SIGNATURES)]).fetchall()
    with as_migrator():
        call_command("migrate", "conversations", MINE.Migration.dependencies[0][1], verbosity=0)
        back = migrator.execute(procs, [list(SIGNATURES)]).fetchall()
        call_command("migrate", verbosity=0)
    again = migrator.execute(procs, [list(SIGNATURES)]).fetchall()
    assert len(now) == 2 and len(back) == 1 and again[0] == now[0] and again[1][1:] == now[1][1:]
    assert back[0][0] == now[0][0]  # mismo OID: nunca deja de existir
    assert back[0][1].strip() == MINE.INSERT.body.replace("%%", "%").strip()
    assert now[0][1].strip() == MINE.WRAPPER.strip() and "uuidv7()" in MINE.WRAPPER
    latest = LATEST.Migration.operations[1].body  # F7b-04e (`0106`) la vuelve a cambiar
    assert now[1][1].strip() == latest.replace("%%", "%").strip()
    for found in (*now, *back):  # solo `crm_app` ejecuta (nunca PUBLIC), como sus hermanas
        assert set(found[2].strip("{}").split(",")) == {
            "crm_migrator=X/crm_migrator", "crm_app=X/crm_migrator"
        }  # fmt: skip
        assert found[3:] == (True, "crm_migrator", ["search_path=pg_catalog, public, pg_temp"])
