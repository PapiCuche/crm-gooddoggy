"""F7-13d10 (#1388; ADR-032 §10): ninguna fila de WhatsApp, de ninguna clase, guarda en
`payload_hash` un resumen sin clave de su payload (`0094`; la `0095` reescribe lo que ya había), así
que ese hash ya no deja comprobar el teléfono de un cliente. La deduplicación de los reenvíos de
Meta sigue igual y la imagen anterior guarda lo mismo. PostgreSQL real con `crm_app` y
`crm_migrator`; nada llama a Meta."""

import base64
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
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER, PHONE_NUMBER_ID, WABA_ID
from tests.test_ingress_hash_from_key import hashes, other, sha
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator

__all__ = ["channel"]  # la fixture, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
MINE = import_module("apps.conversations.migrations.0094_ingress_hash_from_key_all_kinds")
PREVIOUS = import_module("apps.conversations.migrations.0092_ingress_hash_from_key")
REHASH = import_module("apps.conversations.migrations.0095_ingress_rehash_all_kinds").REHASH
LATEST = import_module("apps.conversations.migrations.0097_ingress_keyed_wamid")
ARRIVAL = import_module("apps.conversations.migrations.0099_ingress_arrival_ids")  # F7-13d20
FUNCTIONS = ["webhook_ingress_insert", "webhook_ingress_refuse"]
PROCS = "SELECT proname, oid, prosrc, proacl::text FROM pg_proc WHERE proname = ANY(%s) ORDER BY 1"
KINDS = {"message", "status", "echo", "history", "history_declined", "contact_sync", "account",
         "other"}  # fmt: skip
# Un `wamid` sintético con la forma del ejemplo de la documentación de Meta: base64 de un registro
# que lleva el teléfono del cliente en claro (aquí el del simulador; nunca uno real).
RECORD = b"\x1c\x18\x0b" + CUSTOMER.encode() + b"\x15\x02\x00\x11\x18\x12SIMSTATUS000000001\x00"
WAMID = "wamid." + base64.b64encode(RECORD).decode()
CALL = "SELECT public.webhook_ingress_insert(%s, %s, %s, %s, %s, %s)"  # la llamada de `main`
# Lo que haría quien lee la tabla: rehacer el payload de un `status` con cada teléfono candidato.
GUESS = (
    "SELECT encode(sha256(convert_to(%s::jsonb::text, 'UTF8')), 'hex') = payload_hash"
    " FROM webhook_ingress WHERE event_key = %s"
)


def keyless(migrator: DB) -> list[str]:
    """Las claves de WhatsApp cuyo `payload_hash` no es el `sha256` de `meta:<clave>`."""
    sql = "SELECT event_key, payload_hash FROM webhook_ingress WHERE platform = 'WHATSAPP'"
    return sorted(k for k, h in migrator.execute(sql).fetchall() if h != sha(f"meta:{k}"))


def deliveries() -> list[webhooks.Delivery]:
    status = webhooks.status_delivery(WAMID, "delivered")
    return [webhooks.text_delivery(), status, *sim.catalogue().values(), other()]


def status_item() -> Any:
    (item,) = parse(webhooks.status_delivery(WAMID, "delivered").body).items
    return item


def test_no_whatsapp_kind_keeps_a_payload_hash_that_confirms_the_phone(migrator: DB) -> None:
    for delivery in deliveries():
        assert post(delivery).status_code == 200
    (refused,) = parse(webhooks.status_delivery("wamid.SIMREFUSED1", "read").body).items
    assert ingress.refuse(refused, "22023") is True
    found = hashes(migrator)
    assert {v[0] for v in found.values()} == KINDS and keyless(migrator) == []
    assert all(stored != plain for _, stored, plain in found.values())  # `crm_migrator`
    listed = ingress.listing(limit=200)  # `crm_app`: solo por la función
    assert len(listed) == len(found) and all(r[12] == sha(f"meta:{r[2]}") for r in listed)
    # Un `status`: con el teléfono correcto entre los candidatos, ninguno coincide.
    candidates = [CUSTOMER, *(f"5190000000{n}" for n in range(2, 10))]
    for item in (status_item(), refused):
        for phone in candidates:
            guess = Jsonb(ingress.clean(item.payload) | {"recipient_id": phone})
            assert migrator.execute(GUESS, [guess, item.key]).fetchone() == (False,), phone
    assert WAMID not in status_item().key  # desde F7-13d11 (#1389), un HMAC del `wamid`


def test_meta_resends_are_still_one_row_before_and_after_processing(migrator: DB) -> None:
    some = [webhooks.text_delivery(), webhooks.status_delivery(WAMID, "delivered"),
            sim.echoes(sim.echo())]  # fmt: skip
    for delivery in some * 2:
        assert post(delivery).status_code == 200
    before = hashes(migrator)
    migrator.execute("UPDATE webhook_ingress SET status = 'PROCESSED', payload = NULL")
    for delivery in some:
        assert post(delivery).status_code == 200
    (stored,) = parse(some[1].body).items
    assert ingress.refuse(stored, "22023") is False  # nunca toca una fila guardada
    assert {k: v[1] for k, v in hashes(migrator).items()} == {k: v[1] for k, v in before.items()}
    assert len(before) == 3 and keyless(migrator) == []


def test_the_payload_never_changes_the_hash_of_a_key(migrator: DB) -> None:
    """La misma clave con otro payload (otro teléfono) guarda el mismo hash: no depende de él."""
    key = "wa:status:wamid.SIMSAME:read"
    found = []
    for phone in (CUSTOMER, "51900000002"):
        args = ["meta", key, "status", WABA_ID, PHONE_NUMBER_ID, Jsonb({"recipient_id": phone})]
        assert ingress._bound(CALL, args)[0][0]
        found.append(hashes(migrator)[key][1])
        migrator.execute("DELETE FROM webhook_ingress WHERE event_key = %s", [key])
    assert found[0] == found[1] == sha(f"meta:{key}")


def test_two_connections_storing_the_same_status_at_once_store_one_row(migrator: DB) -> None:
    (item,) = parse(webhooks.status_delivery(WAMID, "read").body).items
    start = threading.Barrier(2)

    def store() -> int:
        try:
            start.wait(timeout=10)
            return ingress.store([item])
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(f.result() for f in [pool.submit(store), pool.submit(store)]) == [0, 1]
    assert list(hashes(migrator)) == [item.key] and keyless(migrator) == []


def test_the_previous_image_writes_get_the_key_hash_too(migrator: DB) -> None:
    """Las dos imágenes llaman a las mismas funciones con los mismos argumentos (ADR-033 §7)."""
    (status,) = parse(webhooks.status_delivery(WAMID, "sent").body).items
    (message,) = parse(webhooks.text_delivery().body).items
    for item in (status, message):
        args = ["meta", item.key, item.kind, WABA_ID, PHONE_NUMBER_ID, Jsonb(item.payload)]
        assert ingress._bound(CALL, args)[0][0]
    refuse = "SELECT public.webhook_ingress_refuse(%s, %s, %s, %s, %s, %s, %s)"
    args = ["meta", "wa:status:wamid.SIMOLD:read", "status", WABA_ID, None, Jsonb({}), "REFUSED"]
    assert ingress._bound(refuse, args)[0][0]
    assert len(hashes(migrator)) == 3 and keyless(migrator) == []


@pytest.mark.usefixtures("old_image")  # guarda sobre el esquema anterior (F7-13d20)
def test_the_rewrite_waits_for_an_open_writer_and_leaves_social_rows(migrator: DB) -> None:
    """Hacia atrás vuelven los cuerpos de la `0092` (mismo OID y permisos); lo guardado con ellos
    y una fila sin confirmar mientras corre la `0095` pasan al hash de su clave; un `other` de
    Messenger solo cambia con la `0107` (F7b-04e); repetirla no cambia nada y fija los dos
    plazos."""
    now = migrator.execute(PROCS, [FUNCTIONS]).fetchall()
    with as_migrator():
        call_command("migrate", "conversations", "0093", verbosity=0)
    back = migrator.execute(PROCS, [FUNCTIONS]).fetchall()
    olds = [op.body.replace("%%", "%").strip() for op in PREVIOUS.Migration.operations[1:3]]
    assert [r[2].strip() for r in back] == olds and [(r[1], r[3]) for r in back] == [
        (r[1], r[3]) for r in now
    ]
    for delivery in (webhooks.text_delivery(), webhooks.status_delivery(WAMID, "read"), other()):
        assert post(delivery).status_code == 200
    social = "SELECT public.webhook_ingress_insert_social('meta', 'fb:other:1', 'other',"
    migrator.execute(social + " 'MESSENGER', %s, %s)", [WABA_ID, Jsonb({"x": CUSTOMER})])
    assert len(keyless(migrator)) == 2  # el mensaje y el estado; el `other` ya tenía la clave
    inserted, done = threading.Event(), threading.Event()

    def writer() -> None:  # una llamada que empezó con el cuerpo de la `0092` y no ha confirmado
        with (
            psycopg.connect(migrator_conninfo()) as db,
            psycopg.connect(migrator_conninfo()) as eye,
        ):
            db.execute(
                "INSERT INTO webhook_ingress (provider, event_key, kind, waba_id, payload,"
                " payload_hash) VALUES ('meta', 'wa:status:late:read', 'status', %s, '{}', %s)",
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
            call_command("migrate", verbosity=0)
        late.result()
    found = hashes(migrator)
    assert done.is_set() and "wa:status:late:read" in found and keyless(migrator) == []
    assert found["fb:other:1"][1] == sha("meta:fb:other:1") and len(found) == 5  # 0107 (F7b-04e)
    with psycopg.connect(migrator_conninfo()) as db, db.cursor() as cursor:
        for statement in REHASH:
            cursor.execute(statement)
        assert cursor.rowcount == 0  # idempotente
        timeouts = [
            db.execute(f"SHOW {s}").fetchone() for s in ("lock_timeout", "statement_timeout")
        ]
        assert timeouts == [("5s",), ("15s",)]
        db.rollback()
    assert migrator.execute(PROCS, [FUNCTIONS]).fetchall() == now
    assert {r[0]: r[2].strip() for r in now} == {
        op.name: op.body.replace("%%", "%").strip() for op in LATEST.Migration.operations[1:3]
    } | {"webhook_ingress_insert": ARRIVAL.WRAPPER}  # los de la última que los cambia


def test_a_rewrite_that_times_out_leaves_the_new_bodies_and_the_previous_image_working(
    migrator: DB,
) -> None:
    """Si la `0095` no consigue el bloqueo a tiempo, falla sola: la `0094` queda aplicada y la
    imagen anterior sigue guardando, ya con el hash de la clave; repetirla después termina."""
    with as_migrator():
        call_command("migrate", "conversations", "0093", verbosity=0)
    applied = "SELECT name FROM django_migrations WHERE app = 'conversations' AND name >= '0094'"
    applied += " AND name < '0096'"  # MEDIA-12: la 0096 llega después
    with psycopg.connect(migrator_conninfo()) as holder:  # un escritor que no confirma en 5 s
        holder.execute(
            "INSERT INTO webhook_ingress (provider, event_key, kind, waba_id, payload,"
            " payload_hash) VALUES ('meta', 'wa:msg:held', 'message', %s, '{}', %s)",
            [WABA_ID, sha("{}")],
        )
        with as_migrator(), pytest.raises(Exception) as failed:
            call_command("migrate", verbosity=0)
        assert getattr(failed.value.__cause__, "sqlstate", None) == "55P03"  # lock_not_available
        assert [r[0] for r in migrator.execute(applied).fetchall()] == [
            MINE.__name__.rsplit(".", 1)[1]
        ]
        holder.rollback()
    (status,) = parse(webhooks.status_delivery(WAMID, "read").body).items
    args = ["meta", status.key, "status", WABA_ID, PHONE_NUMBER_ID, Jsonb(status.payload)]
    assert ingress._bound(CALL, args)[0][0] and keyless(migrator) == []
    with as_migrator():
        call_command("migrate", verbosity=0)
    assert "0095_ingress_rehash_all_kinds" in {r[0] for r in migrator.execute(applied).fetchall()}
