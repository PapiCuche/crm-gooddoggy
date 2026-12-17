"""F7-13d9 (#1376; ADR-032 §10): un `contact_sync` o un `other` de WhatsApp no deja en
`webhook_ingress` ningún resumen sin clave de su payload (`0092`; la `0093` reescribe lo que ya
estaba), la deduplicación de los reenvíos de Meta sigue igual y la imagen anterior guarda lo mismo.
PostgreSQL real con `crm_app` y `crm_migrator`; nada llama a Meta."""

import hashlib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection
from psycopg.types.json import Jsonb

from apps.conversations import ingress
from apps.conversations.meta_webhook import parse
from tests.conftest import migrator_conninfo
from tests.meta_sim import coexistence as sim
from tests.meta_sim.webhooks import BSUID, CUSTOMER, PHONE_NUMBER_ID, WABA_ID, Delivery
from tests.test_coexistence_keyed_digests import old_key
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator

__all__ = ["channel"]  # la fixture, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
REHASH = import_module("apps.conversations.migrations.0093_ingress_rehash_from_key").REHASH
FUNCTIONS = ("webhook_ingress_insert", "webhook_ingress_refuse")
PAYLOAD_HASH = "encode(sha256(convert_to(payload::text, 'UTF8')), 'hex')"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def other() -> Delivery:
    """Un campo pequeño que no se procesa (`other`), con el teléfono y el BSUID del cliente."""
    person = {"wa_id": CUSTOMER, "user_id": BSUID, "value": "stop", "timestamp": sim.AT}
    return sim.signed("user_preferences", sim.numbered(user_preferences=[person]))


def hashes(migrator: DB) -> dict[str, tuple[str, str, str | None]]:
    """Por clave: clase, `payload_hash` y el resumen sin clave del payload (si aún está)."""
    sql = f"SELECT event_key, kind, payload_hash, {PAYLOAD_HASH} FROM webhook_ingress"  # noqa: S608
    return {r[0]: r[1:] for r in migrator.execute(sql).fetchall()}


def unkeyed(found: dict[str, tuple[str, str, str | None]]) -> list[str]:
    """Las claves de WhatsApp (`wa:`) de `contact_sync` u `other` cuyo hash no es el de su clave."""
    small = ("contact_sync", "other")
    return [
        k
        for k, (kind, h, _) in found.items()
        if k.startswith("wa:") and kind in small and h != sha(f"meta:{k}")
    ]


def test_no_reader_can_check_a_known_bsuid_or_phone_against_those_rows(migrator: DB) -> None:
    message = sim.echoes(sim.echo())
    for delivery in (sim.contacts(sim.contact()), other(), message):
        assert post(delivery).status_code == 200
    (refused,) = parse(sim.contacts(sim.contact("remove")).body).items
    assert ingress.refuse(refused, "22023") is True
    found = hashes(migrator)
    assert sorted(v[0] for v in found.values()) == ["contact_sync", "contact_sync", "echo", "other"]
    assert unkeyed(found) == []
    for key, (_, stored, plain) in found.items():
        assert stored != plain, key  # F7-13d10 (#1388): todas las clases
    # Lo que la clave aún dice en claro: el número del negocio, la acción y la hora (ADR-032 §10).
    contact, _, preferences = sorted(k for k, v in found.items() if v[0] != "echo")
    assert re.fullmatch(rf"wa:contact:{PHONE_NUMBER_ID}:[0-9a-f]{{32}}:add:{sim.AT}", contact)
    assert re.fullmatch(r"wa:user_preferences:[0-9a-f]{32}", preferences)
    known = {BSUID, CUSTOMER, sha(BSUID), sha(CUSTOMER), sha(BSUID)[:32], sha(CUSTOMER)[:32]}
    listed = ingress.listing()  # `crm_app`: solo por la función, y sin nada comprobable
    assert len(listed) == 4 and {r[12] for r in listed} == {v[1] for v in found.values()}
    for row in listed:
        assert row[12] == sha(f"meta:{row[2]}") and not any(k in row[2] for k in known)


def test_meta_resends_are_still_one_row_before_and_after_processing(migrator: DB) -> None:
    deliveries = (sim.contacts(sim.contact()), other())
    for delivery in deliveries * 2:
        assert post(delivery).status_code == 200
    before = hashes(migrator)
    migrator.execute("UPDATE webhook_ingress SET status = 'PROCESSED', payload = NULL")
    for delivery in deliveries:
        assert post(delivery).status_code == 200
    assert {k: v[1] for k, v in hashes(migrator).items()} == {k: v[1] for k, v in before.items()}
    assert len(before) == 2 and unkeyed(before) == []


def test_two_connections_storing_the_same_contact_at_once_store_one_row(migrator: DB) -> None:
    (item,) = parse(sim.contacts(sim.contact()).body).items
    start = threading.Barrier(2)

    def store() -> int:
        try:
            start.wait(timeout=10)
            return ingress.store([item])
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(f.result() for f in [pool.submit(store), pool.submit(store)]) == [0, 1]
    assert list(hashes(migrator)) == [item.key] and unkeyed(hashes(migrator)) == []


def test_the_previous_image_writes_get_the_key_hash_too(migrator: DB) -> None:
    """Las dos imágenes llaman a las mismas funciones (ADR-033 §7): lo que escribe la de `main`,
    incluida una clave anterior a F7-13d4 en una vuelta atrás, guarda el hash de su clave."""
    row = sim.contact(at=sim.AT + 5)
    (item,) = parse(sim.contacts(row).body).items
    legacy = old_key(PHONE_NUMBER_ID, row)
    sql = "SELECT public.webhook_ingress_insert(%s, %s, %s, %s, %s, %s)"  # la llamada de `main`
    assert ingress._bound(sql, ["meta", legacy, "contact_sync", WABA_ID, PHONE_NUMBER_ID,
                                Jsonb(item.payload)])[0][0]  # fmt: skip
    assert ingress.store(parse(other().body).items) == 1
    found = hashes(migrator)
    assert legacy in found and len(found) == 2 and unkeyed(found) == []


def test_a_key_rotation_stores_the_resend_again_and_neither_row_keeps_a_payload_hash(
    migrator: DB, settings: Any
) -> None:
    assert post(sim.contacts(sim.contact())).status_code == 200
    settings.SECRETS_KEKS = settings.SECRETS_KEKS | {max(settings.SECRETS_KEKS) + 1: b"k" * 32}
    assert post(sim.contacts(sim.contact())).status_code == 200
    found = hashes(migrator)
    assert len(found) == 2 and unkeyed(found) == []
    assert all(stored != plain for _, stored, plain in found.values())


@pytest.mark.usefixtures("old_image")  # guarda sobre el esquema anterior (F7-13d20)
def test_the_rewrite_waits_for_an_open_writer_and_only_touches_whatsapp_contact_and_other(
    migrator: DB,
) -> None:
    """Hacia atrás vuelven los cuerpos de la `0088` (mismo OID); lo guardado con ellos y una fila
    sin confirmar mientras corre la `0093` pasan al hash de su clave; un mensaje y un `other` de
    Messenger no cambian; repetirla no cambia nada."""
    sql = (
        "SELECT proname, oid, prosrc, proacl::text FROM pg_proc WHERE proname = ANY(%s) ORDER BY 1"
    )
    now = migrator.execute(sql, [list(FUNCTIONS)]).fetchall()
    mine = import_module("apps.conversations.migrations.0092_ingress_hash_from_key")
    with as_migrator():
        call_command("migrate", "conversations", mine.Migration.dependencies[0][1], verbosity=0)
    back = migrator.execute(sql, [list(FUNCTIONS)]).fetchall()
    olds = [op.old.body.replace("%%", "%").strip() for op in mine.Migration.operations[1:3]]
    assert [r[2].strip() for r in back] == olds and [r[1] for r in back] == [r[1] for r in now]
    assert [r[3] for r in back] == [r[3] for r in now]
    for delivery in (sim.contacts(sim.contact()), other(), sim.echoes(sim.echo())):
        assert post(delivery).status_code == 200
    social = "SELECT public.webhook_ingress_insert_social('meta', 'fb:other:1', 'other',"
    migrator.execute(social + " 'MESSENGER', %s, %s)", [WABA_ID, Jsonb({"x": CUSTOMER})])
    assert len(unkeyed(hashes(migrator))) == 2
    with as_migrator():
        call_command("migrate", "conversations", "0092", verbosity=0)
    inserted, done = threading.Event(), threading.Event()

    def writer() -> None:  # una llamada que empezó con el cuerpo de la `0088` y no ha confirmado
        with (
            psycopg.connect(migrator_conninfo()) as db,
            psycopg.connect(migrator_conninfo()) as eye,
        ):
            db.execute(
                "INSERT INTO webhook_ingress (provider, event_key, kind, waba_id, payload,"
                " payload_hash) VALUES ('meta', 'wa:late', 'other', %s, '{}', %s)",
                [WABA_ID, sha("{}")],
            )
            inserted.set()
            waiting = "SELECT 1 FROM pg_locks WHERE NOT granted AND relation = %s::regclass"
            deadline = time.monotonic() + 3
            while (
                not eye.execute(waiting, ["webhook_ingress"]).fetchone()
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            db.commit()
            done.set()

    with ThreadPoolExecutor(1) as pool:
        late = pool.submit(writer)
        assert inserted.wait(timeout=10)
        with as_migrator():
            call_command("migrate", "conversations", "0093", verbosity=0)
        late.result()
    found = hashes(migrator)
    assert done.is_set() and "wa:late" in found and len(found) == 5 and unkeyed(found) == []
    assert (
        found["fb:other:1"][1] == found["fb:other:1"][2]
        and len({v[1] for v in found.values()}) == 5
    )
    echo = next(v for v in found.values() if v[0] == "echo")
    assert echo[1] == echo[2]
    with migrator.cursor() as cursor:
        for statement in REHASH[2:]:
            cursor.execute(statement)
        assert cursor.rowcount == 0  # idempotente
    assert {r[0]: r[2].strip() for r in migrator.execute(sql, [list(FUNCTIONS)])} == {
        op.name: op.body.replace("%%", "%").strip() for op in mine.Migration.operations[1:3]
    }
    with as_migrator():
        call_command("migrate", verbosity=0)
    assert migrator.execute(sql, [list(FUNCTIONS)]).fetchall() == now
