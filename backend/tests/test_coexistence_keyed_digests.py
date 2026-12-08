"""F7-13d4 (#1360; ADR-032 §10): ninguna clave de la ingesta permite comprobar un BSUID sin la clave
del servidor, un contacto ya guardado con la clave anterior (`sha256` sin clave) no entra otra vez
con la nueva, y la `0088` cambia las tres funciones con `CREATE OR REPLACE`. PostgreSQL real con
`crm_app`; nada llama a Meta."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection, transaction
from psycopg.types.json import Jsonb

from apps.conversations import ingress
from apps.conversations.meta_webhook import parse
from core import sealed
from tests.meta_sim import coexistence as sim
from tests.meta_sim.webhooks import BSUID, CUSTOMER, PHONE_NUMBER_ID, WABA_ID, encode
from tests.test_coexistence_contacts_sync import ask, audits, people, send
from tests.test_coexistence_echoes import talk
from tests.test_coexistence_webhook import events
from tests.test_contacts_api import crm, real_stack
from tests.test_meta_webhook import channel, post
from tests.test_pg_temp_shadowing import FIXED
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import rows

__all__ = ["channel", "crm", "real_stack", "talk"]  # las fixtures, para pytest
DB = psycopg.Connection[Any]
DATABASE = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
FUNCTIONS = ("webhook_ingress_insert", "webhook_ingress_refuse", "webhook_ingress_mark")
OTHER_NUMBER = "100000000000008"


def stored(migrator: DB) -> int:
    return int(migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone()[0])  # type: ignore[index]


def old_key(number: str, row: dict[str, Any]) -> str:
    """La clave de F7-13f a F7-13d5, copiada del código anterior: el `sha256` sin clave."""
    user, when = row["contact"]["user_id"], row["metadata"]["timestamp"]
    who = hashlib.sha256(user.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return f"wa:contact:{number}:{who}:{row['action']}:{when}"


def item(row: dict[str, Any]) -> Any:
    """El ítem que la imagen nueva saca de ese contacto (con su payload minimizado)."""
    (found,) = parse(sim.contacts(row).body).items
    return found


def legacy(row: dict[str, Any], number: str = PHONE_NUMBER_ID) -> bool:
    """La imagen anterior guarda ese contacto con su clave y el payload que ella guardaba."""
    stored = item(row).payload
    return ingress.insert("contact_sync", old_key(number, row), WABA_ID, number, stored)


# --- Las claves: con clave del servidor, nunca comprobables con un BSUID conocido ---------------


def test_no_ingress_key_lets_a_known_bsuid_or_phone_be_checked() -> None:
    plain = hashlib.sha256(BSUID.encode()).hexdigest()[:32]
    keys = [i.key for d in sim.catalogue().values() for i in parse(d.body).items]
    assert len(keys) > 15
    for key in keys:
        assert BSUID not in key and CUSTOMER not in key and plain not in key, key
    contact = item(sim.contact())
    who = sealed.digest("ingress.wa_contact", BSUID.encode())
    assert contact.key == f"wa:contact:{PHONE_NUMBER_ID}:{who}:add:{sim.AT}"


def test_a_small_unknown_field_with_user_ids_gets_a_keyed_digest_too() -> None:
    person = {"wa_id": CUSTOMER, "user_id": BSUID, "value": "stop", "timestamp": sim.AT}
    change = {"field": "user_preferences", "value": sim.numbered(user_preferences=[person])}
    entry = {"id": WABA_ID, "changes": [change]}
    body = {"object": "whatsapp_business_account", "entry": [entry]}
    (found,) = parse(encode(body)).items
    text = json.dumps(change, sort_keys=True).encode()
    assert found.kind == "other" and hashlib.sha256(text).hexdigest()[:32] not in found.key
    assert found.key == f"wa:user_preferences:{sealed.digest('ingress.wa_other', text)}"


# --- La transición: lo guardado con la clave anterior no entra otra vez -------------------------


@DATABASE
@pytest.mark.parametrize(
    "row",
    [
        sim.contact(),
        sim.contact("remove", user_id="usuário-ñ-😀", at=sim.AT + 1),  # no ASCII
        sim.contact(phone=None, at=sim.AT + 2) | {"metadata": {"timestamp": sim.AT + 2}},  # número
    ],
    ids=["ascii", "unicode", "numeric_time"],
)
def test_a_contact_stored_with_the_old_key_is_not_stored_again_with_the_new(
    row: dict[str, Any], migrator: DB
) -> None:
    assert legacy(row) is True and legacy(row) is False  # la imagen anterior, como siempre
    new = item(row)
    assert new.key != old_key(PHONE_NUMBER_ID, row)
    assert ingress.store([new]) == 0 and ingress.refuse(new, "22023") is False
    assert post(sim.contacts(row)).status_code == 200
    assert list(rows(migrator)) == [old_key(PHONE_NUMBER_ID, row)]


@DATABASE
def test_only_the_same_contact_number_action_and_time_of_the_old_key_count(migrator: DB) -> None:
    assert legacy(sim.contact()) is True
    others = [sim.contact("remove"), sim.contact(at=sim.AT + 1), sim.contact(user_id="otro")]
    assert ingress.store([item(r) for r in others]) == 3
    (same,) = parse(sim.contacts(sim.contact()).body).items
    moved = ingress.insert("contact_sync", same.key, WABA_ID, OTHER_NUMBER, same.payload)
    message = ingress.insert("message", same.key + "m", WABA_ID, PHONE_NUMBER_ID, same.payload)
    assert moved is message is True  # otro número; otra clase nunca se mira
    sql = "SELECT public.webhook_ingress_insert('otro', %s, 'contact_sync', %s, %s, %s)"
    args = [same.key, WABA_ID, PHONE_NUMBER_ID, Jsonb(same.payload)]  # otro proveedor
    assert ingress._bound(sql, args)[0][0] is not None
    assert stored(migrator) == 7


@DATABASE
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"contact": "x", "action": "add"},
        {"contact": {}, "action": "add"},
        {"contact": {"user_id": BSUID}, "action": "add"},  # sin `metadata`
        {"contact": {"user_id": BSUID}, "metadata": {"timestamp": 1}},  # sin `action`
        {"contact": {"user_id": [1]}, "action": "add", "metadata": []},
    ],
)
def test_an_odd_or_incomplete_payload_never_matches_nor_raises(payload: dict[str, Any]) -> None:
    for number in (PHONE_NUMBER_ID, None):
        key = f"wa:contact:x:{number}:{len(str(payload))}"
        assert ingress.insert("contact_sync", key, WABA_ID, number, payload) is True
        refused = SimpleNamespace(key=key + "r", kind="contact_sync", waba_id=WABA_ID,
                                  phone_number_id=number, payload=payload)  # fmt: skip
        assert ingress.refuse(refused, "22023") is True


@DATABASE
def test_an_old_and_a_new_image_storing_the_same_contact_at_once_store_it_twice(
    migrator: DB,
) -> None:
    """La ventana del despliegue o de una vuelta atrás, con dos conexiones reales: ninguna ve la
    fila sin confirmar de la otra, así que se guarda dos veces (lo peor; la libreta no escribe nada
    del CRM, ver la prueba de la rotación). Nunca se bloquean ni fallan."""
    row, inside, done = sim.contact(), threading.Event(), threading.Event()

    def old() -> bool:
        try:
            with transaction.atomic():
                stored = legacy(row)
                inside.set()
                assert done.wait(timeout=10)
            return stored
        finally:
            connection.close()

    def new() -> int:
        try:
            assert inside.wait(timeout=10)
            return ingress.store([item(row)])
        finally:
            done.set()
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(old), pool.submit(new)
        assert (first.result(), second.result()) == (True, 1)
    assert stored(migrator) == 2


@DATABASE
def test_after_a_key_rotation_a_repeated_contact_is_processed_again_and_changes_nothing(
    talk: SimpleNamespace, migrator: DB, settings: Any
) -> None:
    """Rotar la clave maestra (ADR-022 §5) cambia el resumen: un contacto que Meta repite a
    través de la rotación entra otra vez. Se procesa otra vez y no escribe nada del CRM."""
    ask(migrator)
    before = people(talk.crm.a)
    migrator.execute("DELETE FROM outbox_events")
    assert send(sim.contact()) == {"PROCESSED": 1}
    settings.SECRETS_KEKS = settings.SECRETS_KEKS | {max(settings.SECRETS_KEKS) + 1: b"k" * 32}
    assert send(sim.contact()) == {"PROCESSED": 1}
    assert stored(migrator) == 3  # el mensaje de la conversación y el contacto dos veces
    assert people(talk.crm.a) == before and len(audits(migrator)) == 1
    assert events(migrator) == []


# --- `CREATE OR REPLACE`: el mismo OID, propietario, permisos y `search_path`; vuelve atrás ------


@DATABASE
def test_the_three_functions_are_replaced_in_place_both_ways(migrator: DB) -> None:
    sql = (
        "SELECT p.proname, p.oid, p.prosrc, p.prosecdef, pg_get_userbyid(p.proowner),"
        " p.proconfig::text, p.proacl::text, has_function_privilege('crm_app', p.oid, 'EXECUTE'),"
        " has_function_privilege('public', p.oid, 'EXECUTE') FROM pg_proc p"
        " WHERE p.proname = ANY(%s) ORDER BY p.proname"
    )
    now = migrator.execute(sql, [list(FUNCTIONS)]).fetchall()
    mine = import_module("apps.conversations.migrations.0088_coexistence_keyed_digests")
    with as_migrator():
        call_command("migrate", "conversations", mine.Migration.dependencies[0][1], verbosity=0)
        old = migrator.execute(sql, [list(FUNCTIONS)]).fetchall()
        call_command("migrate", "conversations", "0088", verbosity=0)  # la `0092` vuelve a cambiar
        mid = migrator.execute(sql, [list(FUNCTIONS)]).fetchall()
        call_command("migrate", verbosity=0)
    assert migrator.execute(sql, [list(FUNCTIONS)]).fetchall() == now and len(now) == 3
    bodies = {op.name: op for op in mine.Migration.operations if hasattr(op, "old")}
    for before, after in zip(old, mid, strict=True):
        op = bodies[after[0]]
        sent = (op.old.body.replace("%%", "%").strip(), op.body.replace("%%", "%").strip())
        assert (before[2].strip(), after[2].strip()) == sent  # `%%` llega como `%`
        assert before[:2] == after[:2] and before[3:] == after[3:]  # mismo OID, dueño, permisos
        assert after[3:6] == (True, "crm_migrator", f'{{"{FIXED[0]}"}}')
        assert after[7:] == (True, False)
    changed = [a[0] for b, a in zip(old, mid, strict=True) if b[2] != a[2]]
    assert changed == ["webhook_ingress_insert", "webhook_ingress_refuse"]
