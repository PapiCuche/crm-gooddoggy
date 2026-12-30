"""F7b-04e (#1384; ADR-032 §10 aplicado a las redes): ni la clave ni el `payload_hash` de un `other`
de Instagram o Messenger dejan comprobar un PSID o un IGSID conocidos con un `sha256`; la
deduplicación de los reenvíos de Meta sigue igual; un reenvío a través de la transición o de una
rotación entra una vez más y se ignora sin escribir nada del CRM; la `0106` cambia las funciones con
`CREATE OR REPLACE` y la `0107` reescribe solo las filas que ya estaban. PostgreSQL real con
`crm_app` y `crm_migrator`; el simulador de Meta y ids sintéticos."""

import hashlib
import json
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from psycopg.types.json import Jsonb

from apps.conversations import ingress, meta_webhook
from apps.conversations.models import Message
from core import sealed
from core.tenancy.scope import tenant_scope
from tests.conftest import migrator_conninfo
from tests.meta_sim import social
from tests.meta_sim.social import CHANNELS, INSTAGRAM, MESSENGER
from tests.test_conversations_tables import world
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_pipelines_tables import as_migrator
from tests.test_social_inbound import social_world
from tests.test_webhook_ingress import rows

__all__ = ["channel", "social_world", "world"]  # las fixtures, para pytest
DB = psycopg.Connection[Any]
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
HASH = import_module("apps.conversations.migrations.0106_social_other_hash_from_key")
REKEY = import_module("apps.conversations.migrations.0107_social_other_rekey").REKEY
PREFIX = {MESSENGER: "fb", INSTAGRAM: "ig"}
PLATFORM = {MESSENGER: "MESSENGER", INSTAGRAM: "INSTAGRAM"}
OLD = "SELECT public.webhook_ingress_insert_social(%s, %s, %s, %s, %s, %s)"  # la imagen anterior
REFUSE = "SELECT public.webhook_ingress_refuse_social(%s, %s, %s, %s, %s, %s, %s)"
NETS = pytest.mark.parametrize("net", CHANNELS, ids=["messenger", "instagram"])


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def other(net: social.Channel, **kwargs: Any) -> Any:
    """El ítem `other` que la imagen nueva saca de una reacción del cliente."""
    (found,) = meta_webhook.parse(social.signed(net, social.reaction(net, **kwargs)).body).items
    assert found.kind == "other"
    return found


def old_key(net: social.Channel, payload: dict[str, Any]) -> str:
    """La clave de F7b-04d a F7b-04f, copiada del código anterior: el `sha256` sin clave."""
    plain = sha(json.dumps(payload, sort_keys=True))[:32]
    return f"{PREFIX[net]}:other:{net.account}:{plain}"


def legacy(net: social.Channel, item: Any) -> bool:
    """La imagen anterior guarda ese evento con su clave (seis argumentos, sin id)."""
    args = ["meta", old_key(net, item.payload), "other", item.platform, item.routing_id]
    return ingress._bound(OLD, [*args, Jsonb(ingress.clean(item.payload))])[0][0] is not None


def table(migrator: DB) -> dict[str, dict[str, Any]]:
    """Cada fila entera, por id: lo que la `0107` no debe tocar tiene que quedar igual."""
    return {str(r["id"]): r for r in rows(migrator).values()}


def inbox(org: Any) -> int:
    with tenant_scope(ctx(org)):
        return Message.objects.count()


# --- Ni la clave ni el hash dejan comprobar un PSID o un IGSID conocidos -----------------------


@NETS
def test_no_key_hash_or_listing_lets_a_known_customer_id_be_checked_by_app_or_migrator(
    net: social.Channel, migrator: DB
) -> None:
    """Quien lee la tabla (`crm_migrator`) o el listado (`crm_app`) y conoce el PSID o el IGSID
    rehace el evento y su `sha256` (la clave anterior): no coincide con nada."""
    events = [social.reaction(net, "m_SIMOUT000001"), social.reaction(net, "m_SIMOUT000002")]
    parsed = meta_webhook.parse(social.signed(net, *events).body).items
    assert post(social.signed(net, *events)).status_code == 200
    seen = (social.MESSENGER.customer, social.INSTAGRAM.customer)
    guesses = {sha(json.dumps(i.payload, sort_keys=True)) for i in parsed}  # la clave anterior
    guesses |= {g[:32] for g in guesses}
    table_rows = migrator.execute(
        "SELECT event_key, payload_hash, encode(sha256(convert_to(payload::text, 'UTF8')), 'hex')"
        " FROM webhook_ingress"
    ).fetchall()
    listed = ingress.listing()  # lo que ve `crm_app`
    assert len(table_rows) == len(listed) == 2
    for key, hashed, of_payload in table_rows:  # lo que ve `crm_migrator`
        assert hashed == sha(f"meta:{key}") and hashed != of_payload and hashed not in guesses
        assert not any(g in key for g in guesses) and not any(c in key for c in seen)
    for row in listed:
        text = " ".join(str(v) for v in row)
        assert not any(g in text for g in guesses) and not any(c in text for c in seen)
    for item in parsed:  # el HMAC del evento entero, con su propósito y en 32 hexadecimales
        keyed = sealed.digest(
            "ingress.social_other", json.dumps(item.payload, sort_keys=True).encode()
        )
        assert item.key == f"{PREFIX[net]}:other:{net.account}:k1:{keyed}" and len(keyed) == 32


@NETS
def test_the_customer_id_is_part_of_the_digest_and_the_purpose_is_its_own(
    net: social.Channel,
) -> None:
    mine = other(net, target="m_SIMOUT000001")
    event = social.reaction(net, "m_SIMOUT000001")
    event["sender"]["id"] = "100000000000299"  # otro cliente, el mismo evento
    (theirs,) = meta_webhook.parse(social.signed(net, event).body).items
    assert theirs.key != mine.key
    text = json.dumps(mine.payload, sort_keys=True).encode()
    for purpose in ("ingress.wa_other", "ingress.wa_contact", "ingress.wa_wamid"):
        assert sealed.digest(purpose, text) not in mine.key


# --- La deduplicación de los reenvíos de Meta sigue igual ---------------------------------------


@NETS
def test_a_resend_even_reordered_is_one_item_and_a_refusal_never_duplicates_it(
    net: social.Channel, migrator: DB
) -> None:
    event = social.reaction(net, "m_SIMOUT000001")
    reordered = dict(reversed(list(event.items())))  # Meta puede serializar en otro orden
    assert json.dumps(reordered) != json.dumps(event)
    for found in (event, event, reordered):
        assert post(social.signed(net, found)).status_code == 200
    (key,) = rows(migrator)
    item = other(net, target="m_SIMOUT000001")
    assert item.key == key and ingress.store([item]) == 0 and ingress.refuse(item, "22023") is False
    refused = other(net, target="m_SIMOUT000009")  # otro evento, rechazado: hash de su clave
    assert ingress.refuse(refused, "22023") is True
    found = rows(migrator)
    assert len(found) == 2 and found[refused.key]["status"] == "DEAD"
    assert all(r["payload_hash"] == sha(f"meta:{k}") for k, r in found.items())
    assert post(social.signed(net, social.text(net, mid="m_SIMKEEP2"))).status_code == 200
    kept = "SELECT payload_hash = encode(sha256(convert_to(payload::text, 'UTF8')), 'hex')"
    assert migrator.execute(kept + " FROM webhook_ingress WHERE kind = 'message'").fetchall() == [
        (True,)
    ]  # un mensaje sigue con el resumen de su payload (fuera de F7b-04e)


# --- La transición y la rotación: entra una vez más y se ignora --------------------------------


@NETS
def test_an_event_the_old_image_stored_is_stored_once_more_and_ignored_without_crm_writes(
    net: social.Channel, social_world: SimpleNamespace, migrator: DB
) -> None:
    item = other(net, target="m_SIMOUT000001")
    assert legacy(net, item) is True and legacy(net, item) is False  # la imagen anterior, igual
    assert item.key != old_key(net, item.payload)
    before = inbox(social_world.a)
    delivery = social.signed(net, social.reaction(net, "m_SIMOUT000001"))
    assert post(delivery).status_code == 200 and post(delivery).status_code == 200
    assert ingress.process() == {"IGNORED": 2}
    found = {k: (r["status"], r["ignored_reason"]) for k, r in rows(migrator).items()}
    assert found == {old_key(net, item.payload): ("IGNORED", "REACTION"),
                     item.key: ("IGNORED", "REACTION")}  # fmt: skip
    assert inbox(social_world.a) == before


@NETS
def test_after_a_key_rotation_a_resend_is_stored_once_more_and_ignored(
    net: social.Channel, social_world: SimpleNamespace, migrator: DB, settings: Any
) -> None:
    """Rotar la clave maestra (ADR-022 §5) cambia el resumen; nada busca con la clave anterior."""
    delivery = social.signed(net, social.reaction(net, "m_SIMOUT000001"))
    assert post(delivery).status_code == 200
    settings.SECRETS_KEKS = settings.SECRETS_KEKS | {max(settings.SECRETS_KEKS) + 1: b"k" * 32}
    assert post(delivery).status_code == 200 and post(delivery).status_code == 200
    assert ingress.process() == {"IGNORED": 2} and inbox(social_world.a) == 0
    assert {r["ignored_reason"] for r in rows(migrator).values()} == {"REACTION"}


# --- Las migraciones ----------------------------------------------------------------------------


def seed_old_rows(migrator: DB) -> dict[str, str]:
    """Con el esquema de la `0105`: lo que la imagen anterior guardaba y filas que la `0107` no
    debe tocar. Devuelve, por clave anterior, la plataforma."""
    old: dict[str, str] = {}
    for net in CHANNELS:
        item = other(net, target="m_SIMOUT000001")
        assert legacy(net, item) is True
        old[old_key(net, item.payload)] = PLATFORM[net]
    gone = other(MESSENGER, target="m_SIMOUT000002")  # rechazado por la imagen anterior
    args = ["meta", old_key(MESSENGER, gone.payload), "other", "MESSENGER", gone.routing_id]
    assert ingress._bound(REFUSE, [*args, Jsonb(gone.payload), "REFUSED_22023"])[0][0]
    old[args[1]] = "MESSENGER"
    page = MESSENGER.account
    for key, kind in ((f"fb:msg:{page}:m_SIMKEEP1", "message"),
                      (f"fb:read:{page}:{social.PSID}:{social.AT}", "status"),
                      ("fb:other:1", "other")):  # fmt: skip
        assert ingress._bound(OLD, ["meta", key, kind, "MESSENGER", page, Jsonb({"x": 1})])[0][0]
    for key in ("wa:user_preferences:" + "a" * 32, f"wa:other:{page}:" + "b" * 32):
        assert ingress.insert("other", key, "100000000000001", None, {"x": 1}) is True
    migrator.execute(  # el resto que la `0093` deja: WhatsApp con el hash del payload (no se toca)
        "INSERT INTO webhook_ingress (provider, event_key, kind, waba_id, payload, payload_hash)"
        " VALUES ('meta', 'wa:late', 'other', '100000000000001', '{}', %s)",
        [sha("{}")],
    )
    return old


def test_the_rewrite_rekeys_only_old_social_other_rows_is_idempotent_and_the_old_image_works(
    migrator: DB,
) -> None:
    with as_migrator():
        call_command("migrate", "conversations", "0105", verbosity=0)
    old = seed_old_rows(migrator)
    before = table(migrator)
    with as_migrator():
        call_command("migrate", verbosity=0)
    after = table(migrator)
    assert after.keys() == before.keys()
    changed = {i for i in after if after[i] != before[i]}
    for id_, row in after.items():
        was, key = before[id_]["event_key"], row["event_key"]
        if was in old:  # la forma de la aplicación: sin el resumen sin clave
            assert key == f"{was[:9]}{was.split(':')[2]}:legacy:{id_}" and id_ in changed
            assert row["payload_hash"] == sha(f"meta:{key}")
        elif was == "fb:other:1":  # otra forma: solo el hash
            assert key == was and row["payload_hash"] == sha(f"meta:{key}") and id_ in changed
        else:
            assert id_ not in changed, was  # WhatsApp y las demás clases: iguales
    assert len(changed) == len(old) + 1
    fresh = other(INSTAGRAM, target="m_SIMOUT000003")  # la imagen nueva, ya con la marca `k1:`
    assert ingress.store([fresh]) == 1
    after = table(migrator)
    with as_migrator():  # la `0107` otra vez fuera de orden: no toca una clave nueva
        call_command("migrate", "conversations", "0106", verbosity=0)
        call_command("migrate", verbosity=0)
    assert table(migrator) == after and fresh.key in rows(migrator)
    with psycopg.connect(migrator_conninfo()) as db, db.cursor() as cursor:
        for statement in REKEY:
            cursor.execute(statement)
            assert statement.startswith(("SET", "LOCK")) or cursor.rowcount == 0  # idempotente
        timeouts = [
            db.execute(f"SHOW {s}").fetchone() for s in ("lock_timeout", "statement_timeout")
        ]
        assert timeouts == [("5s",), ("15s",)]
        db.commit()
    assert table(migrator) == after
    item = other(MESSENGER, target="m_SIMOUT000001")  # la imagen anterior, tras la reescritura
    assert legacy(MESSENGER, item) is True  # su clave anterior ya no está: entra una vez más
    late = rows(migrator)[old_key(MESSENGER, item.payload)]
    assert late["payload_hash"] == sha(f"meta:{old_key(MESSENGER, item.payload)}")
    args = ["meta", "fb:other:late", "other", "MESSENGER", MESSENGER.account]
    assert ingress._bound(REFUSE, [*args, Jsonb({"x": 1}), "REFUSED_22023"])[0][0]
    assert rows(migrator)["fb:other:late"]["payload_hash"] == sha("meta:fb:other:late")


def test_a_rewrite_behind_an_open_writer_fails_fast_and_leaves_the_new_bodies_working(
    migrator: DB,
) -> None:
    """Un escritor que no confirma: la `0107` agota `lock_timeout` (`55P03`) sin cambiar nada; la
    `0106` queda aplicada y la imagen anterior guarda, ya con el hash de la clave; luego termina."""
    with as_migrator():
        call_command("migrate", "conversations", "0105", verbosity=0)
    item = other(INSTAGRAM, target="m_SIMOUT000001")
    assert legacy(INSTAGRAM, item) is True
    with as_migrator():
        call_command("migrate", "conversations", "0106", verbosity=0)
    applied = "SELECT name FROM django_migrations WHERE app = 'conversations' AND name LIKE '010%'"
    with psycopg.connect(migrator_conninfo()) as holder:
        holder.execute(
            "INSERT INTO webhook_ingress (provider, event_key, kind, platform, routing_id,"
            " payload, payload_hash) VALUES ('meta', 'fb:msg:held', 'message', 'MESSENGER', %s,"
            " '{}', %s)",
            [MESSENGER.account, sha("{}")],
        )
        with as_migrator(), pytest.raises(Exception) as failed:
            call_command("migrate", "conversations", "0107", verbosity=0)
        assert getattr(failed.value.__cause__, "sqlstate", None) == "55P03"  # lock_not_available
        holder.rollback()
    names = [n for (n,) in migrator.execute(applied).fetchall()]
    assert "0106_social_other_hash_from_key" in names and "0107_social_other_rekey" not in names
    assert list(rows(migrator)) == [old_key(INSTAGRAM, item.payload)]  # sin cambiar nada
    again = other(INSTAGRAM, target="m_SIMOUT000002")
    assert legacy(INSTAGRAM, again) is True
    assert rows(migrator)[old_key(INSTAGRAM, again.payload)]["payload_hash"] == sha(
        f"meta:{old_key(INSTAGRAM, again.payload)}"
    )
    with as_migrator():
        call_command("migrate", verbosity=0)
    assert all(":legacy:" in k for k in rows(migrator))


def test_both_functions_are_replaced_in_place_both_ways(migrator: DB) -> None:
    procs = (
        "SELECT p.proname, p.oid, p.prosrc, p.prosecdef, pg_get_userbyid(p.proowner),"
        " p.proconfig::text, p.proacl::text FROM pg_proc p"
        " WHERE p.proname = ANY(%s) ORDER BY p.proname"
    )
    names = [HASH.REFUSE.name, HASH.INSERT.name]
    now = migrator.execute(procs, [names]).fetchall()
    with as_migrator():
        call_command("migrate", "conversations", "0105", verbosity=0)
        back = migrator.execute(procs, [names]).fetchall()
        call_command("migrate", verbosity=0)
    assert migrator.execute(procs, [names]).fetchall() == now and len(now) == 2
    bodies = {op.name: op for op in HASH.Migration.operations if hasattr(op, "old")}
    for before, after in zip(back, now, strict=True):
        op = bodies[after[0]]
        assert before[2].strip() == op.old.body.replace("%%", "%").strip()
        assert after[2].strip() == op.body.replace("%%", "%").strip() != before[2].strip()
        assert before[1] == after[1] and before[3:] == after[3:]  # mismo OID, dueño y permisos
        assert after[3:5] == (True, "crm_migrator")
