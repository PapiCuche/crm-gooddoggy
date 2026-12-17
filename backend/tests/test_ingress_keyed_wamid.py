"""F7-13d11 (#1389; ADR-032 §10): ninguna clave de WhatsApp lleva el `wamid` en claro (en la forma
de Meta, base64 de un registro con el teléfono). Un evento guardado con la clave anterior no entra
otra vez con la nueva (`0097`); el que entra otra vez (vuelta atrás, rotación de la clave maestra)
se procesa sin escribir nada; la `0098` quita el `wamid` de las filas de más de 8 días.
PostgreSQL real con `crm_app`; nada llama a Meta y todo `wamid` es sintético."""

import base64
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from django.core import mail
from django.core.management import call_command
from django.db import connection, transaction
from psycopg.types.json import Jsonb

from apps.conversations import ingress
from apps.conversations.meta_webhook import parse
from apps.conversations.models import Message
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER, PHONE_NUMBER_ID, WABA_ID
from tests.test_coexistence_echoes import echo, talk
from tests.test_contacts_api import crm, real_stack
from tests.test_ingress_hash_all_kinds import FUNCTIONS, PROCS
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import rows

__all__ = ["channel", "crm", "real_stack", "talk"]  # las fixtures, para pytest
DB = psycopg.Connection[Any]
DATABASE = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
MINE = import_module("apps.conversations.migrations.0097_ingress_keyed_wamid")
UNKEY = import_module("apps.conversations.migrations.0098_ingress_unkey_old_wamids")
# La forma de Meta: `wamid.` + base64 de un registro con el teléfono del cliente (sintético).
RECORD = b"\x1c\x18\x0b" + CUSTOMER.encode() + b"\x15\x02\x00\x12\x18\x14" + b"3EB0SIM0000000000001"
WAMID = "wamid." + base64.b64encode(RECORD).decode()
PREFIX = {"message": "msg", "status": "status", "echo": "echo"}
TIMEOUTS = (("lock", "5s"), ("statement", "15s"))


def delivery(kind: str, wamid: str = WAMID, state: str = "delivered") -> webhooks.Delivery:
    if kind == "echo":
        return sim.echoes(echo(wamid=wamid))
    if kind == "status":
        return webhooks.status_delivery(wamid, state)
    return webhooks.text_delivery("Hola", wamid=wamid)


def item(kind: str, wamid: str = WAMID, state: str = "delivered") -> Any:
    (found,) = parse(delivery(kind, wamid, state).body).items
    return found


def old_key(kind: str, wamid: str = WAMID, state: str = "delivered") -> str:
    """La clave hasta F7-13d10, copiada del código anterior: el `wamid` codificado, en claro."""
    found = f"wa:{PREFIX[kind]}:{quote(wamid, safe='')}"
    return f"{found}:{quote(state, safe='')}" if kind == "status" else found


def legacy(kind: str, wamid: str = WAMID, state: str = "delivered") -> bool:
    """La imagen anterior guarda ese evento con su clave y el mismo payload."""
    found = item(kind, wamid, state)
    return ingress.insert(kind, old_key(kind, wamid, state), WABA_ID, PHONE_NUMBER_ID,
                          found.payload)  # fmt: skip


@DATABASE
def test_no_whatsapp_key_nor_the_listing_carries_the_wamid_its_base64_or_the_phone(
    migrator: DB,
) -> None:
    for kind in PREFIX:
        assert post(delivery(kind)).status_code == 200
    keys = list(rows(migrator)) + [row[2] for row in ingress.listing()]  # tabla y listado
    keys += [i.key for d in sim.catalogue().values() for i in parse(d.body).items]
    encoded = base64.b64encode(RECORD).decode()
    secrets = (WAMID, encoded, encoded[:16], quote(encoded, safe="")[:16], CUSTOMER)
    assert len(keys) > 20 and len(rows(migrator)) == 3
    for key in keys:
        assert not any(found in key for found in secrets), key
    assert item("message").key == webhooks.key("msg", WAMID)  # el HMAC, calculado aparte


ODD = ["wamid.HBgM=-_.x==", "a/b+c=d", "50%", "%%41", "a:b", "ñ", "日本", "😀x", "a b\t\n",
       "~._-", "A" * 200, "ñ" * 200, "\u00ad\u200b", "'; SELECT 1 --", "\ufffd", "\\"]  # fmt: skip


@DATABASE
def test_the_sql_quote_is_python_quote_byte_for_byte(migrator: DB) -> None:
    generated = (
        ODD + [chr(c) for c in range(1, 0x250)] + [chr(c) * 3 for c in range(0x2000, 0x2100)]
    )
    sql = f"SELECT {MINE.quoted('v.x')} FROM (SELECT %s::text AS x) AS v"  # noqa: S608
    for value in generated:
        assert migrator.execute(sql, [value]).fetchone() == (quote(value, safe=""),), value
    assert migrator.execute(sql, [""]).fetchone() == (None,)  # vacío: nunca coincide con nada


@DATABASE
@pytest.mark.parametrize("kind", list(PREFIX))
@pytest.mark.parametrize("wamid", [WAMID, "wamid.HBgM=-_.x==", "a:b/ñ 😀", "ñ" * 50])
def test_an_event_stored_with_the_old_key_is_not_stored_again_with_the_new(
    kind: str, wamid: str, migrator: DB
) -> None:
    assert legacy(kind, wamid) is True and legacy(kind, wamid) is False  # la imagen anterior
    new = item(kind, wamid)
    assert new.key != old_key(kind, wamid)
    assert ingress.store([new]) == 0 and ingress.refuse(new, "22023") is False
    assert post(delivery(kind, wamid)).status_code == 200
    assert list(rows(migrator)) == [old_key(kind, wamid)]


@DATABASE
def test_only_the_same_provider_kind_and_state_of_the_old_key_count(migrator: DB) -> None:
    assert legacy("status") is True and legacy("message") is True
    others = [item("status", state="read"), item("echo"), item("message", WAMID + "x")]
    assert ingress.store(others) == 3
    new = item("message")
    sql = "SELECT public.webhook_ingress_insert('otro', %s, 'message', %s, %s, %s)"
    assert ingress._bound(sql, [new.key, WABA_ID, PHONE_NUMBER_ID, Jsonb(new.payload)])[0][0]
    assert ingress.insert("history", new.key, WABA_ID, PHONE_NUMBER_ID, new.payload) is True
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (7,)


@DATABASE
@pytest.mark.parametrize(
    "payload",
    [{}, {"id": 7}, {"id": None}, {"id": ""}, {"id": "x" * 201}, {"id": ["x"]},
     {"id": "zz", "status": 1}, {"id": "zz", "status": "y" * 33}, {"id": "zz", "status": None}],
)  # fmt: skip
def test_an_odd_payload_never_matches_nor_raises(payload: dict[str, Any], migrator: DB) -> None:
    for kind in PREFIX:
        for key in ("wa:msg:x", "wa:msg:", "wa:status:x:y", "wa:status:x:", "wa:echo:x"):
            ingress.insert(kind, key, WABA_ID, PHONE_NUMBER_ID, {"id": "x", "status": "y"})
        found = item(kind)
        assert ingress.insert(kind, found.key, WABA_ID, PHONE_NUMBER_ID, payload) is True
        refused = SimpleNamespace(key=found.key + "r", kind=kind, waba_id=WABA_ID,
                                  phone_number_id=PHONE_NUMBER_ID, payload=payload)  # fmt: skip
        assert ingress.refuse(refused, "22023") is True


@DATABASE
def test_an_id_that_clean_rewrote_does_not_match_its_old_key_and_enters_again() -> None:
    """`ingress.clean` cambia U+0000 por U+FFFD: no rehace la clave anterior, y nunca lanza."""
    assert ingress.insert("message", "wa:msg:a%00b", WABA_ID, None, {"id": "a"}) is True
    found = item("message", "a\x00b")
    assert ingress.insert("message", found.key, WABA_ID, None, found.payload) is True


@DATABASE
def test_an_old_and_a_new_image_storing_the_same_event_at_once_store_it_twice(
    migrator: DB,
) -> None:
    """La ventana del despliegue o de una vuelta atrás, con dos conexiones reales: ninguna ve la
    fila sin confirmar de la otra, así que se guarda dos veces; nunca se bloquean ni fallan. El
    procesador no lo aplica dos veces (`test_a_resend_that_enters_again_writes_nothing`)."""
    inside, done = threading.Event(), threading.Event()

    def old() -> bool:
        try:
            with transaction.atomic():
                saved = legacy("message")
                inside.set()
                assert done.wait(timeout=10)
            return saved
        finally:
            connection.close()

    def new() -> int:
        try:
            assert inside.wait(timeout=10)
            return ingress.store([item("message")])
        finally:
            done.set()
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(old), pool.submit(new)
        assert (first.result(), second.result()) == (True, 1)
    assert migrator.execute("SELECT count(*) FROM webhook_ingress").fetchone() == (2,)


def world(migrator: DB) -> dict[str, str]:
    """Una huella de cada tabla salvo la ingesta: cualquier fila escrita, cambiada o borrada (el
    outbox, la auditoría, los mensajes, la conversación, sus lecturas y su asignación) la cambia."""
    tables = migrator.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        " AND tablename NOT IN ('webhook_ingress', 'webhook_failures')"
        " AND tablename NOT LIKE 'django%%' ORDER BY tablename"
    ).fetchall()
    sql = "SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) FROM public.{} t"
    return {name: migrator.execute(sql.format(name)).fetchone()[0] for (name,) in tables}  # type: ignore[index]


@DATABASE
@pytest.mark.parametrize("kind", list(PREFIX))
@pytest.mark.parametrize("how", ["old_image", "key_rotation"])
def test_a_resend_that_enters_again_writes_nothing(
    kind: str, how: str, talk: SimpleNamespace, migrator: DB, settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Un reenvío que la base no reconoce (vuelta atrás, ADR-033 §7; rotación, ADR-022 §5) entra
    otra vez y se procesa, y no escribe, ni encola, ni publica, ni envía correo."""
    with tenant_scope(ctx(talk.crm.a)):
        Message.objects.create(
            conversation=talk.conversation, channel_account_id=talk.account, body="Del CRM",
            direction="OUTBOUND", sender_type="SYSTEM", delivery_status="SENT",
            external_message_id=WAMID if kind == "status" else "wamid.SIMOUT9",
        )  # fmt: skip
    assert post(delivery(kind)).status_code == 200
    assert set(ingress.process()) <= {"PROCESSED"}
    if how == "old_image":
        assert legacy(kind) is True
    else:
        settings.SECRETS_KEKS = settings.SECRETS_KEKS | {max(settings.SECRETS_KEKS) + 1: b"k" * 32}
        assert post(delivery(kind)).status_code == 200  # su aviso al procesador no cuenta
    before, published, mail.outbox = world(migrator), [], []  # la ingesta no entra en la huella
    for target in (
        "apps.conversations.tasks.publish_realtime.apply_async",
        "celery.app.task.Task.apply_async",
        "celery.Celery.send_task",
    ):
        monkeypatch.setattr(target, lambda *a, **k: published.append(a))  # ninguna tarea encolada
    assert sum(ingress.process().values()) == 1
    assert world(migrator) == before and published == [] and mail.outbox == []
    statuses = [r["status"] for r in rows(migrator).values() if r["routed_organization_id"]]
    assert len(statuses) == 3 and set(statuses) <= {"PROCESSED", "IGNORED"}


@DATABASE
def test_the_two_functions_are_replaced_in_place_both_ways(migrator: DB) -> None:
    now = migrator.execute(PROCS, [FUNCTIONS]).fetchall()
    with as_migrator():
        call_command("migrate", "conversations", MINE.Migration.dependencies[0][1], verbosity=0)
        old = migrator.execute(PROCS, [FUNCTIONS]).fetchall()
        call_command("migrate", "conversations", "0097", verbosity=0)  # la `0099` vuelve a cambiar
        mid = migrator.execute(PROCS, [FUNCTIONS]).fetchall()
        call_command("migrate", verbosity=0)
    assert migrator.execute(PROCS, [FUNCTIONS]).fetchall() == now and len(now) == 2
    ops = {op.name: op for op in MINE.Migration.operations if hasattr(op, "old")}
    for before, after in zip(old, mid, strict=True):  # mismo OID y permisos; otro cuerpo
        assert before[2].strip() == ops[after[0]].old.body.replace("%%", "%").strip()
        assert after[2].strip() == ops[after[0]].body.replace("%%", "%").strip()
        assert (before[1], before[3]) == (after[1], after[3])


@DATABASE
def test_the_0098_rewrite_takes_the_wamid_out_of_old_rows_only_and_is_idempotent(
    migrator: DB,
) -> None:
    for kind in PREFIX:
        assert legacy(kind) is True and legacy(kind, WAMID + "new") is True
    keyed = item("message", WAMID + "x")
    assert ingress.store([keyed]) == 1
    assert ingress.insert("history", "wa:history:x", WABA_ID, PHONE_NUMBER_ID, {"id": "x"})
    old = "received_at = now() - interval '8 days 1 minute'"
    migrator.execute(f"UPDATE webhook_ingress SET {old} WHERE event_key NOT LIKE %s", ["%new%"])  # noqa: S608
    before = rows(migrator)
    with as_migrator():
        call_command("migrate", "conversations", "0097", verbosity=0)  # hacia atrás no hace nada
        assert rows(migrator) == before
        call_command("migrate", verbosity=0)
    after = {r["id"]: (k, r) for k, r in rows(migrator).items()}
    for key, row in before.items():
        moved, found = after[row["id"]]
        kept = row["kind"] == "history" or "new" in key or key == keyed.key
        assert moved == (key if kept else f"wa:{key.split(':')[1]}:legacy:{row['id']}"), key
        assert found["payload_hash"] == hashlib.sha256(f"meta:{moved}".encode()).hexdigest()
        assert (WAMID in moved or quote(WAMID, safe="") in moved) == ("new" in key)
    assert UNKEY.UNKEY[2] == "LOCK TABLE public.webhook_ingress IN SHARE MODE"
    assert UNKEY.UNKEY[:2] == tuple(f"SET LOCAL {t}_timeout = '{s}'" for t, s in TIMEOUTS)
    with migrator.transaction():
        for statement in UNKEY.UNKEY:  # otra vez: nada cambia
            migrator.execute(statement)
    assert {r["id"]: k for k, r in rows(migrator).items()} == {i: k for i, (k, _) in after.items()}
