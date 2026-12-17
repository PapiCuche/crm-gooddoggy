"""F7-13d20 (#1422): dentro de una entrega, los ítems de WhatsApp se procesan en el orden en que
llegan, no en el de su clave (un HMAC desde F7-13d11). La inserción sigue en orden de clave (el de
los bloqueos); el id, que ordena el reclamo y de ahí el chat, es el de la llegada (`0099`).

Los casos con el HMAC corren con dos claves maestras distintas (`any_kek`, en `conftest`), y cada
uno comprueba antes que, con esa clave, el orden de las claves no es el de llegada: no pueden pasar
por suerte.
PostgreSQL real con `crm_app` y el simulador de Meta; ids y teléfonos sintéticos."""

import threading
import time
import uuid
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.core.management import call_command
from django.db import DataError, IntegrityError, ProgrammingError, connection, transaction
from psycopg.types.json import Jsonb

from apps.conversations import ingress
from apps.conversations.models import Message
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import PHONE_NUMBER_ID, WABA_ID
from tests.test_coexistence_echoes import echo, talk
from tests.test_contacts_api import crm, real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import deliver, rows
from tests.test_whatsapp_account import make

__all__ = ["channel", "crm", "real_stack", "talk"]  # las fixtures, para pytest
DB = psycopg.Connection[Any]
DATABASE = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
MINE = import_module("apps.conversations.migrations.0099_ingress_arrival_ids")
WITH_ID = "SELECT public.webhook_ingress_insert_with_id(%s, %s, %s, %s, %s, %s, %s)"
ARGS = "text, text, text, text, text, jsonb"
SIGNATURES = (f"webhook_ingress_insert({ARGS})", f"webhook_ingress_insert_with_id({ARGS}, uuid)")


def against_arrival(keys: list[str]) -> list[str]:
    """Las claves, tras comprobar que con la clave maestra vigente su orden no es el de llegada."""
    assert sorted(keys) != keys, "con esta clave el caso pasaría por suerte: cambia los wamid"
    return keys


def by_id(migrator: DB) -> list[str]:
    return [k for (k,) in migrator.execute("SELECT event_key FROM webhook_ingress ORDER BY id")]


@pytest.fixture
def inserted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Las claves en el orden en que se mandan a insertar (la sentencia sigue ese orden: `ORDER BY
    a.n`), que es el de los bloqueos."""
    found: list[str] = []
    real = ingress._insert_all

    def spy(pairs: list[Any]) -> int:
        found.extend(i.key for _, i in pairs)
        return real(pairs)

    monkeypatch.setattr(ingress, "_insert_all", spy)
    return found


def chat(org: Any) -> list[str]:
    """Los cuerpos en el orden del chat (`-id`, `api/messages.py`), del más antiguo al último."""
    with tenant_scope(ctx(org)):
        return list(Message.objects.order_by("-id").values_list("body", flat=True))[::-1]


def v7(ms: int, variant: int = 0b10) -> UUID:
    return UUID(int=(ms << 80) | (0x7 << 76) | (variant << 62) | 12345)


def item(kind: str, key: str) -> SimpleNamespace:
    return SimpleNamespace(kind=kind, key=key, waba_id=WABA_ID, phone_number_id=None,
                           payload={"id": key})  # fmt: skip


def test_ids_grow_in_arrival_order_with_statuses_last_even_in_one_frozen_millisecond(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = time.time_ns()
    monkeypatch.setattr(uuid, "_last_timestamp_v7", None)  # se restauran: ningún id de 2027 después
    monkeypatch.setattr(uuid, "_last_counter_v7", None)
    monkeypatch.setattr(time, "time_ns", lambda: frozen)  # un solo milisegundo
    kinds = ["status", "message", "echo", "status", "message", "other"] * 50
    ids = ingress.arrival_ids([SimpleNamespace(kind=k) for k in kinds])
    first = [i for i, k in zip(ids, kinds, strict=True) if k != "status"]
    last = [i for i, k in zip(ids, kinds, strict=True) if k == "status"]
    assert len(set(ids)) == len(ids) and {i.time for i in ids} == {frozen // 1_000_000}
    assert first == sorted(first) and last == sorted(last) and max(first) < min(last)
    assert all(i.version == 7 for i in ids)


def test_ids_grow_even_if_another_thread_made_the_generator_go_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = iter([v7(5), v7(3), v7(9), v7(1)])  # dos hilos del proceso pueden cruzarse
    monkeypatch.setattr(ingress, "new_id", lambda: next(made))
    found = ingress.arrival_ids([SimpleNamespace(kind="message")] * 4)
    assert found == [v7(1), v7(3), v7(5), v7(9)]


@DATABASE
def test_the_insert_keeps_key_order_and_the_id_follows_arrival(
    migrator: DB, inserted: list[str]
) -> None:
    """Se inserta en orden de clave (el de los bloqueos, también el de la imagen anterior); el id
    es el de la llegada, salvo los estados, que van después de lo demás. Un eco ya no pasa delante
    de un mensaje que llegó antes."""
    arrived = [item("status", "wa:status:a:read"), item("message", "wa:msg:z"),
               item("echo", "wa:echo:y"), item("message", "wa:msg:b"),
               item("status", "wa:status:0:sent")]  # fmt: skip
    assert ingress.store(arrived) == 5
    assert by_id(migrator) == ["wa:msg:z", "wa:echo:y", "wa:msg:b", "wa:status:a:read",
                               "wa:status:0:sent"]  # fmt: skip
    assert inserted == sorted(i.key for i in arrived)


@DATABASE
def test_a_customer_s_messages_show_in_arrival_order_under_any_key(
    any_kek: str, crm: SimpleNamespace, migrator: DB, inserted: list[str]
) -> None:
    make(crm.a)
    wamids = [f"wamid.SIMARR{n:06d}" for n in range(6)]
    keys = against_arrival([webhooks.key("msg", w) for w in wamids])
    deliver(*[webhooks.text_message(f"Mensaje {n}", wamid=w) for n, w in enumerate(wamids)])
    assert by_id(migrator) == keys and inserted == sorted(keys)
    assert ingress.process() == {"PROCESSED": 6}
    assert chat(crm.a) == [f"Mensaje {n}" for n in range(6)]


@DATABASE
def test_the_new_contacts_cap_holds_back_the_last_senders_under_any_key(
    any_kek: str, crm: SimpleNamespace, migrator: DB, settings: Any
) -> None:
    make(crm.a)
    settings.INBOUND_NEW_CONTACTS_PER_MINUTE = 2
    wamids = [f"wamid.SIMCAP{n:06d}" for n in range(5)]
    keys = against_arrival([webhooks.key("msg", w) for w in wamids])
    assert set(sorted(keys)[:2]) != set(keys[:2]), "con esta clave el tope pasaría por suerte"
    deliver(*[webhooks.text_message("Hola", wamid=w, sender=f"5190000040{n}")
              for n, w in enumerate(wamids)])  # fmt: skip
    assert ingress.process() == {"PROCESSED": 2, "FAILED": 3}
    waiting = {k for k, r in rows(migrator).items() if r["status"] == "FAILED"}
    assert waiting == set(keys[2:])


@DATABASE
def test_an_echo_after_a_customer_message_in_one_delivery_shows_after_it(
    any_kek: str, talk: SimpleNamespace
) -> None:
    """Antes, `wa:echo:` iba siempre delante de `wa:msg:`; ahora manda la llegada."""
    said = webhooks.text_message("Del cliente", wamid="wamid.SIMARRIN01", at=int(time.time()) - 20)
    phone = sim.echoes(echo(wamid="wamid.SIMARRECHO1", body="Desde el teléfono")).json
    body = phone | {"entry": [{"id": WABA_ID, "changes": [
        {"field": "messages", "value": webhooks.value(messages=[said])},
        *phone["entry"][0]["changes"],
    ]}]}  # fmt: skip
    assert post(webhooks.deliver(webhooks.encode(body))).status_code == 200
    assert ingress.process() == {"PROCESSED": 2}
    assert chat(talk.crm.a)[-2:] == ["Del cliente", "Desde el teléfono"]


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
    args = ["meta", "wa:msg:k", "message", WABA_ID, None, Jsonb({"id": "k"}), bad]
    with pytest.raises(DataError) as error, transaction.atomic():
        ingress._bound(WITH_ID, args)
    assert error.value.__cause__.sqlstate == "22000"  # type: ignore[union-attr]
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (0,)


@DATABASE
def test_the_function_takes_a_v7_of_now_once_per_key_as_crm_app(migrator: DB) -> None:
    now = int(time.time() * 1000)
    early, late = v7(now - 4 * 60_000), v7(now + 4 * 60_000)

    def call(key: str, id_: Any, kind: str = "message") -> Any:
        args = ["meta", key, kind, WABA_ID, None, Jsonb({"id": f"p-{key}"}), id_]
        return ingress._bound(WITH_ID, args)

    assert call("wa:msg:k", early) == [(early,)]
    assert call("wa:msg:k", late) == [(None,)]  # otro id, la misma clave: no duplica
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        call("wa:msg:j", early)  # el id de otra fila: error, nunca en silencio
    assert error.value.__cause__.diag.constraint_name == "webhook_ingress_pkey"  # type: ignore[union-attr]
    assert call("wa:msg:j", late) == [(late,)]
    with pytest.raises(DataError) as refused, transaction.atomic():  # la validación de siempre
        call("wa:msg:x", v7(now), kind="otra")
    assert refused.value.__cause__.sqlstate == "22023"  # type: ignore[union-attr]
    with pytest.raises(ProgrammingError) as denied, transaction.atomic():
        with connection.cursor() as cursor:  # `crm_app` sigue sin tocar la tabla
            cursor.execute("UPDATE webhook_ingress SET id = %s", [v7(now)])
    assert denied.value.__cause__.sqlstate == "42501"  # type: ignore[union-attr]
    assert by_id(migrator) == ["wa:msg:k", "wa:msg:j"]


@DATABASE
def test_a_bad_id_from_the_app_is_a_503_never_a_dead_item(
    migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Meta reintenta lo que no recibe un 200 (hasta 7 días); un fallo así no se registra `DEAD`."""
    monkeypatch.setattr(ingress, "new_id", uuid4)
    delivery = webhooks.text_delivery("Hola", wamid="wamid.SIMARR503")
    assert post(delivery).status_code == 503
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (0,)
    monkeypatch.undo()
    assert post(delivery).status_code == 200 and len(rows(migrator)) == 1


@DATABASE
def test_the_old_function_takes_a_database_id_of_now_and_stays_idempotent(migrator: DB) -> None:
    """La imagen anterior (ADR-033 §7) sigue llamando a la de seis argumentos, sin id."""
    before = migrator.execute("SELECT clock_timestamp()").fetchone()[0]  # type: ignore[index]
    assert ingress.insert("message", "wa:msg:old", WABA_ID, PHONE_NUMBER_ID, {"id": "o"}) is True
    assert ingress.insert("message", "wa:msg:old", WABA_ID, PHONE_NUMBER_ID, {"id": "o"}) is False
    (found,) = migrator.execute(
        "SELECT id, uuid_extract_version(id), uuid_extract_timestamp(id) >= date_trunc("
        "'milliseconds', %s::timestamptz) FROM webhook_ingress",
        [before],
    ).fetchall()
    assert found[1:] == (7, True)


@DATABASE
def test_two_overlapping_deliveries_never_deadlock_with_each_other_or_the_old_image(
    migrator: DB,
) -> None:
    """Conexiones reales: dos entregas nuevas con las mismas claves en órdenes opuestos y la
    imagen anterior (seis argumentos, en orden de clave) a la vez: sin `40P01`, cada clave una
    vez."""
    forward = [webhooks.text_message("Hola", wamid=f"wamid.SIMOVL{n:05d}") for n in range(200)]
    keys = [webhooks.key("msg", m["id"]) for m in forward]
    bodies = [webhooks.encode(webhooks.envelope(webhooks.value(messages=m)))
              for m in (forward, forward[::-1])]  # fmt: skip
    start, outcome = threading.Barrier(3), []

    def new(raw: bytes) -> None:
        try:
            start.wait(timeout=10)
            outcome.append(post(webhooks.deliver(raw)).status_code)
        finally:
            connection.close()

    def old() -> None:  # lo que hacía `store` antes: en orden de clave, con la función anterior
        try:
            start.wait(timeout=10)
            with transaction.atomic():
                for key in sorted(keys):
                    ingress.insert("message", key, WABA_ID, PHONE_NUMBER_ID, {"id": key})
            outcome.append(200)
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(getattr(error.__cause__, "sqlstate", type(error).__name__))
        finally:
            connection.close()

    threads = [threading.Thread(target=new, args=(raw,)) for raw in bodies]
    threads.append(threading.Thread(target=old))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert outcome == [200] * 3 and len(rows(migrator)) == 200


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
    assert now[0][1].strip() == MINE.WRAPPER.strip()
    assert now[1][1].strip() == MINE.ARRIVAL.body.replace("%%", "%").strip()
    for found in (*now, *back):  # solo `crm_app` ejecuta (nunca PUBLIC), como sus hermanas
        assert set(found[2].strip("{}").split(",")) == {
            "crm_migrator=X/crm_migrator", "crm_app=X/crm_migrator"
        }  # fmt: skip
        assert found[3:] == (True, "crm_migrator", ["search_path=pg_catalog, public, pg_temp"])
