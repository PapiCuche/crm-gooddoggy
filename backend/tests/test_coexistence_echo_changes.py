"""F7-13h (ADR-032 §4): medios, ediciones y eliminaciones del teléfono, y (revisión de #1345) lo
que no responde no contesta al cliente. PostgreSQL real con `crm_app`; nada llama a Meta."""

import logging
import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core.management import call_command
from django.db import IntegrityError, ProgrammingError, connection, transaction

from apps.conversations import commands, inbound, ingress, media, selectors
from apps.conversations.api.messages import MessageSerializer
from apps.conversations.models import (
    EDITS_MAX,
    ChannelAccount,
    Conversation,
    Message,
    MessageAttachment,
)
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.test_coexistence_echoes import (
    SAID,
    WAMID,
    chat,
    echo,
    insert,
    now_at,
    run,
    sending,
    talk,
    webhook,
)
from tests.test_coexistence_webhook import coex, events
from tests.test_contacts_api import crm, real_stack
from tests.test_memberships import ctx
from tests.test_message_media import MEDIA, world
from tests.test_meta_webhook import channel
from tests.test_pipelines_tables import as_migrator
from tests.test_webhook_ingress import deliver, force, rows

__all__ = ["channel", "crm", "real_stack", "talk", "world"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
NEW = "Mejor el martes, DNI 87654321"  # nunca en un registro


def change(kind: str, wamid: str, target: str = WAMID, body: str = NEW, **over: Any) -> Any:
    return sim.echo(kind, wamid=wamid, target=target, body=body, at=now_at(5)) | over


def thread(org: UUID) -> Conversation:
    with tenant_scope(ctx(org)):
        found: Conversation = Conversation.objects.get()
        return found


def unanswered(org: UUID) -> bool:
    with tenant_scope(ctx(org)):
        return Conversation.objects.filter(selectors.UNANSWERED).exists()


def of(org: UUID, wamid: str) -> Message:
    with tenant_scope(ctx(org)):
        found: Message = Message.objects.get(external_message_id=wamid)
        return found


def apply(org: UUID, account: UUID, item: dict[str, Any], race: bool = False) -> str | None:
    with tenant_scope(webhook(org)) as scope:
        found = ChannelAccount.objects.get(pk=account)
        return inbound.receive_echo(scope, found, item, race=race)


# --- De la revisión de #1345: lo que no responde no acaba «Sin responder» -----------------------


def test_a_late_echo_is_stored_but_never_hides_the_newer_customer_question(
    talk: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    org, before = talk.crm.a, thread(talk.crm.a)
    caplog.set_level(logging.INFO)
    assert run(echo(at=now_at(600))) == {"PROCESSED": 1}  # diez minutos antes de la pregunta
    after = thread(org)
    assert [m.origin for m in chat(org).messages] == ["CRM", "PHONE_APP"]
    assert (after.status, after.last_message_direction, after.last_message_preview) == (
        before.status, "INBOUND", before.last_message_preview,
    )  # fmt: skip
    assert unanswered(org) and "echo_not_reply" in caplog.text and "LATE" in caplog.text
    assert before.last_inbound_at is not None  # en el mismo segundo sí es una respuesta
    same = int(before.last_inbound_at.timestamp())
    assert run(echo(wamid="wamid.SAME", at=same)) == {"PROCESSED": 1}
    assert thread(org).status == "WAITING_CUSTOMER" and not unanswered(org)


def test_a_reaction_unknown_or_document_echo_is_kept_but_never_answers_the_customer(
    talk: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    org, before = talk.crm.a, thread(talk.crm.a)
    caplog.set_level(logging.INFO)
    reaction = echo(wamid="wamid.REACT") | {"type": "reaction", "reaction": {"emoji": "👍"}}
    document = sim.echo("document", wamid="wamid.DOC", at=now_at(5))
    audio = echo(wamid="wamid.AUDIO") | {"type": "audio", "audio": {"id": "880009"}}  # sin bajar
    assert run(reaction, document, audio) == {"PROCESSED": 3}
    shown = sorted((m.message_type, m.body) for m in chat(org).messages[1:])
    assert shown == [
        ("UNSUPPORTED", inbound.PHONE_DOCUMENT),
        *[("UNSUPPORTED", inbound.GENERIC)] * 2,
    ]
    after = thread(org)
    assert (after.status, after.version, after.last_message_preview) == (
        before.status, before.version, before.last_message_preview,
    )  # fmt: skip
    assert unanswered(org) and caplog.text.count("UNSUPPORTED") == 3
    with tenant_scope(ctx(org)):  # un documento no baja: sin antivirus para documentos
        assert not MessageAttachment.objects.exists()


# --- Imagen y video: el flujo de descarga de los entrantes --------------------------------------


def test_a_phone_image_or_video_is_one_outbound_media_with_its_pending_attachment(
    talk: SimpleNamespace, migrator: DB
) -> None:
    org = talk.crm.a
    migrator.execute("DELETE FROM outbox_events")
    bare = sim.echo("image", wamid="wamid.BARE", at=now_at(5))
    bare["image"].pop("caption")
    forged = sim.echo("video", wamid="wamid.FORGED", at=now_at(5))
    forged["video"]["id"] = "../../me"  # un id que no es de Meta nunca baja nada
    items = [sim.echo("image", wamid="wamid.IMG", at=now_at(5)), bare, forged]
    assert run(*items, sim.echo("video", wamid="wamid.VID", at=now_at(5))) == {"PROCESSED": 4}
    sent = {m.external_message_id: m for m in chat(org).messages}
    shown = {k: (m.message_type, m.body, m.file_id) for k, m in sent.items() if k != "wamid.IN1"}
    assert shown == {
        "wamid.IMG": ("IMAGE", "Foto", None), "wamid.BARE": ("IMAGE", "Imagen", None),
        "wamid.VID": ("VIDEO", "Foto", None),
        "wamid.FORGED": ("UNSUPPORTED", inbound.GENERIC, None),
    }  # fmt: skip
    with tenant_scope(ctx(org)):
        found = MessageAttachment.objects.values_list(
            "message__external_message_id", "kind", "external_media_id", "download_status"
        )
        assert sorted(found) == [
            ("wamid.BARE", "IMAGE", "880001", "PENDING"),
            ("wamid.IMG", "IMAGE", "880001", "PENDING"),
            ("wamid.VID", "VIDEO", "880002", "PENDING"),
        ]  # fmt: skip
    assert events(migrator).count("message_attachment.pending") == 3
    assert thread(org).status == "WAITING_CUSTOMER"  # una foto sí responde


def test_the_command_takes_only_an_image_or_video_with_a_meta_id(talk: SimpleNamespace) -> None:
    with tenant_scope(webhook(talk.crm.a)) as scope, pytest.raises(ValueError, match="tipo"):
        commands.record_echo(
            scope, contact_id=talk.conversation.contact_id, channel_account_id=talk.account,
            external_message_id=WAMID, body="x", message_type="IMAGE", provider_at=None,
            alert=None, attachment=("IMAGE", "../x"),
        )  # fmt: skip


def test_a_phone_image_downloads_once_and_is_served_like_an_inbound_one_until_revoked(
    world: Any, migrator: DB
) -> None:
    item = sim.echo("image", wamid="wamid.IMG", at=now_at(5))
    item["image"]["id"] = MEDIA
    assert apply(world.a, world.account, item) is None
    assert apply(world.a, world.account, item) is None  # repetido: ni otro mensaje ni otro adjunto
    with tenant_scope(ctx(world.a)):
        (pk, message), *more = MessageAttachment.objects.values_list("pk", "message_id")
    assert more == []
    assert media.fetch(world.a, pk) == ("DONE", None)
    assert media.fetch(world.a, pk) == ("SKIPPED", None) and len(world.graph.calls) == 2
    with tenant_scope(ctx(world.a)):
        assert selectors.attachments([message])[message]["available"] is False  # antivirus antes
    migrator.execute("UPDATE files SET scan_status = 'CLEAN'")
    with tenant_scope(ctx(world.a)):
        assert selectors.attachments([message])[message]["available"] is True
        assert selectors.servable(thread(world.a).pk, pk) is not None
    assert apply(world.a, world.account, change("revoke", "wamid.DEL", "wamid.IMG")) is None
    with tenant_scope(ctx(world.a)):  # eliminado en el teléfono: la fila y el archivo siguen
        assert selectors.attachments([message])[message]["available"] is False
        assert selectors.servable(thread(world.a).pk, pk) is None
        assert MessageAttachment.objects.filter(pk=pk, download_status="DONE").exists()
        shown = MessageSerializer(of(world.a, "wamid.IMG"), context={"show_body": True,
                                  "attachments": selectors.attachments([message])})  # fmt: skip
        assert shown.data["attachment"] is None  # la API tampoco lo enseña
    later = item | {"id": "wamid.IMG2"}  # eliminado antes de bajar: nunca se baja
    assert apply(world.a, world.account, later) is None
    assert apply(world.a, world.account, change("revoke", "wamid.DEL2", "wamid.IMG2")) is None
    with tenant_scope(ctx(world.a)):
        pending = MessageAttachment.objects.get(message__external_message_id="wamid.IMG2").pk
    assert media.fetch(world.a, pending) == ("SKIPPED", None) and len(world.graph.calls) == 2
    with tenant_scope(ctx(world.a)):
        found = MessageAttachment.objects.get(pk=pending)
        assert (found.download_status, found.failure_code) == ("FAILED", "UNAVAILABLE")


# --- Editar y eliminar ---------------------------------------------------------------------------


def test_an_edit_changes_the_body_once_keeps_the_previous_one_and_audits_only_ids(
    talk: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    org = talk.crm.a
    caplog.set_level(logging.INFO)
    assert run(echo()) == {"PROCESSED": 1}
    edit = change("edit", "wamid.EDIT1")
    assert run(edit) == {"PROCESSED": 1}
    assert apply(org, talk.account, edit) is None  # repetido tras la ingesta: nada se duplica
    [_, sent] = chat(org).messages
    assert (sent.body, sent.revoked_at, len(sent.edits)) == (NEW, None, 1)
    [entry] = sent.edits
    assert (entry["id"], entry["action"], entry["body"]) == ("wamid.EDIT1", "edit", SAID)
    assert sent.edited_at is not None and entry["at"] == sent.edited_at.isoformat()
    assert thread(org).last_message_preview == NEW  # era el último: la lista lo refleja
    audit = migrator.execute(
        "SELECT actor_type, metadata::text FROM audit_logs WHERE action = 'message.edited'"
    ).fetchall()
    assert len(audit) == 1 and audit[0][0] == "INTEGRATION"
    for private in (SAID, NEW):
        assert private not in audit[0][1] and private not in caplog.text
    shown = commands.REVOKED
    assert run(change("revoke", "wamid.DEL1")) == {"PROCESSED": 1}
    [_, sent] = chat(org).messages
    assert (sent.body, [e["body"] for e in sent.edits]) == (shown, [SAID, NEW])
    assert sent.revoked_at is not None and thread(org).last_message_preview == shown
    assert run(change("revoke", "wamid.DEL2")) == {"PROCESSED": 1}  # ya eliminado: nada cambia
    assert run(change("edit", "wamid.EDIT2")) == {"IGNORED": 1}  # ni se edita después
    [_, again] = chat(org).messages
    assert (again.body, again.edits) == (shown, sent.edits)


def test_the_list_preview_never_keeps_what_the_phone_deleted_or_edited(
    talk: SimpleNamespace, migrator: DB
) -> None:
    """Un eco que no tocó la conversación (una reacción, uno tardío) no la protege: la vista
    previa de lo eliminado o editado cambia, y la lista recibe su aviso (solo ids)."""
    org = talk.crm.a
    reaction = echo(wamid="wamid.REACT") | {"type": "reaction", "reaction": {"emoji": "👍"}}
    assert (
        run(echo())
        == run(reaction)
        == run(echo(wamid="wamid.LATE", at=now_at(900)))
        == {"PROCESSED": 1}
    )
    migrator.execute("DELETE FROM outbox_events")
    assert run(change("edit", "wamid.EDIT1")) == {"PROCESSED": 1}
    assert thread(org).last_message_preview == NEW
    assert "conversation.updated" in events(migrator)
    deliver(webhooks.text_message("Gracias", wamid="wamid.IN2", at=now_at(1)))
    assert ingress.process() == {"PROCESSED": 1}
    assert run(change("edit", "wamid.EDIT2", body="Otro")) == {"PROCESSED": 1}
    assert thread(org).last_message_preview == "Gracias"  # lo posterior del cliente se queda
    assert run(change("revoke", "wamid.DEL1")) == {"PROCESSED": 1}
    assert thread(org).last_message_preview == "Gracias"
    assert run(echo(wamid="wamid.B", body="Vale", at=now_at(0))) == {"PROCESSED": 1}
    deliver(webhooks.text_message("Vale", wamid="wamid.IN3", at=now_at(0)))  # el mismo texto
    assert ingress.process() == {"PROCESSED": 1}
    assert run(change("revoke", "wamid.DEL2", "wamid.B")) == {"PROCESSED": 1}  # ante la duda
    assert thread(org).last_message_preview == commands.REVOKED


def test_only_a_phone_message_of_the_routed_account_is_ever_edited_or_revoked(
    talk: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    org = talk.crm.a
    caplog.set_level(logging.INFO)
    crm_send = sending(org, talk.conversation, "wamid.CRM")  # del CRM, con su id de Meta
    other = coex(org, "100000000000006", "100000000000005")  # otra cuenta de la organización
    assert apply(org, other, echo(wamid="wamid.ELSEWHERE")) is None
    theirs = coex(talk.crm.b, "100000000000008", "100000000000007")
    assert apply(talk.crm.b, theirs, echo()) is None  # en B, el mismo id que A va a editar
    for target, kind in (("wamid.CRM", "edit"), ("wamid.CRM", "revoke")):
        assert run(change(kind, f"wamid.{kind}", target)) == {"IGNORED": 1}
    assert apply(org, talk.account, change("edit", "wamid.X1", "wamid.ELSEWHERE")) == (
        "UNKNOWN_MESSAGE"
    )
    assert apply(org, talk.account, change("edit", "wamid.X2", WAMID)) == "UNKNOWN_MESSAGE"
    reasons = sorted(r["ignored_reason"] for r in rows(migrator).values() if r["ignored_reason"])
    assert reasons == ["NOT_PHONE_APP", "NOT_PHONE_APP"]
    assert "echo_change_ignored" in caplog.text and NEW not in caplog.text
    with tenant_scope(ctx(org)):
        assert Message.objects.get(pk=crm_send.pk).body == "Del CRM"
        assert not Message.objects.filter(edits__isnull=False).exists()
    with tenant_scope(ctx(talk.crm.b)):
        assert not Message.objects.filter(edits__isnull=False).exists()


def test_an_edit_before_its_message_waits_for_the_race_and_then_is_ignored(
    talk: SimpleNamespace, migrator: DB
) -> None:
    key = webhooks.key("echo", "wamid.EARLY")
    assert run(change("edit", "wamid.EARLY")) == {"FAILED": 1}
    row = rows(migrator)[key]
    assert (row["status"], row["attempts"], row["payload"] is not None) == ("FAILED", 1, True)
    assert run(echo()) == {"PROCESSED": 1}  # llega el original: la edición se aplica al volver
    force(migrator, key, "next_attempt_at = now()")
    assert ingress.process() == {"PROCESSED": 1}
    assert chat(talk.crm.a).messages[-1].body == NEW
    assert run(change("revoke", "wamid.LOST", "wamid.NEVER")) == {"FAILED": 1}
    force(migrator, webhooks.key("echo", "wamid.LOST"), "next_attempt_at = now(), attempts = 4")
    assert ingress.process() == {"IGNORED": 1}
    assert rows(migrator)[webhooks.key("echo", "wamid.LOST")]["ignored_reason"] == "UNKNOWN_MESSAGE"


def test_what_an_edit_cannot_change_is_ignored_with_its_reason(talk: SimpleNamespace) -> None:
    org, account = talk.crm.a, talk.account
    assert run(echo(), echo(wamid="wamid.ODD") | {"type": "sticker"}) == {"PROCESSED": 2}
    blank = change("edit", "wamid.B") | {"timestamp": str(now_at(-60))}  # del futuro: «ahora»
    blank["edit"]["message"] = {"type": "text", "text": {"body": " \u200b "}}

    def edit(n: int) -> str | None:
        with tenant_scope(webhook(org)) as scope:
            return commands.change_echo(
                scope, channel_account_id=account, external_message_id=WAMID, change_id=f"e{n}",
                action="edit", text=f"v{n}", provider_at=None,
            )  # fmt: skip

    assert edit(0) is None  # ahora: una edición de hace una hora ya es vieja
    cases = {
        "NOT_EDITABLE": change("edit", "wamid.N", "wamid.ODD"), "UNREADABLE": blank,
        "BAD_CHANGE": change("edit", "wamid.C") | {"edit": {"message": {}}},
        "STALE_EDIT": change("edit", "wamid.S") | {"timestamp": str(now_at(3600))},
    }  # fmt: skip
    for reason, item in cases.items():
        assert apply(org, account, item) == reason, reason
    assert [edit(n) for n in range(1, EDITS_MAX)][-2:] == [None, "EDIT_LIMIT"]
    assert apply(org, account, change("revoke", "wamid.R")) is None  # eliminar siempre cabe
    assert len(of(org, WAMID).edits or ()) == EDITS_MAX


def test_two_workers_with_the_same_edit_at_once_leave_one_history_entry(
    talk: SimpleNamespace,
) -> None:
    org, start, outcome = talk.crm.a, threading.Barrier(2), []
    assert run(echo()) == {"PROCESSED": 1}

    def work() -> None:
        try:
            start.wait(timeout=10)
            outcome.append(apply(org, talk.account, change("edit", "wamid.TWICE")))
        except Exception as error:  # noqa: BLE001 — lo comprueba el test
            outcome.append(type(error).__name__)
        finally:
            connection.close()

    workers = [threading.Thread(target=work) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)
    assert outcome == [None, None], outcome
    assert [e["id"] for e in chat(org).messages[-1].edits] == ["wamid.TWICE"]


# --- La base protege lo que la aplicación promete -----------------------------------------------


def update(org: UUID, sql: str, params: list[Any]) -> str | None:
    """Un `UPDATE` crudo como `crm_app`: `None`, o el `SQLSTATE` que lo rechaza (y el `CHECK`, si
    lo rechazó uno y no el disparador)."""
    with tenant_scope(ctx(org)):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, params)
        except (IntegrityError, ProgrammingError) as error:
            cause: Any = error.__cause__
            return " ".join(filter(None, (cause.sqlstate, cause.diag.constraint_name)))
    return None


def test_the_database_lets_only_a_phone_message_change_and_never_without_its_history(
    talk: SimpleNamespace,
) -> None:
    org, convo = talk.crm.a, talk.conversation
    phone = {"sender_type": "BUSINESS_APP", "origin": "PHONE_APP"}
    assert insert(org, convo, **phone, message_type="IMAGE") is None
    assert insert(org, convo, **phone, message_type="VIDEO") is None
    refused: dict[str, dict[str, Any]] = {
        "messages_file_ck": {"message_type": "IMAGE"},
        "messages_unsupported_ck": {"message_type": "VIDEO"},
        "messages_phone_change_ck": {"edits": "[]"},
    }
    for constraint, shape in refused.items():
        assert insert(org, convo, **shape) == constraint, shape
    for raw in ('{"a": 1}', "[" + ", ".join(["{}"] * 22) + "]"):
        assert insert(org, convo, **phone, edits=raw) == "messages_phone_change_ck"
    assert run(echo()) == {"PROCESSED": 1}
    crm, mine = of(org, "wamid.IN1"), of(org, WAMID)
    sql = "UPDATE messages SET body = %s, edits = %s::jsonb WHERE id = %s"
    one = '[{"id": "x", "body": "%s"}]'
    assert update(org, sql, ["otro", one % crm.body, crm.pk]) == "23514"  # el CRM, nunca
    assert update(org, "UPDATE messages SET body = 'otro' WHERE id = %s", [mine.pk]) == "23514"
    assert update(org, sql, ["otro", one % "no era este", mine.pk]) == "23514"  # sin su rastro
    assert update(org, sql, ["otro", '[{"id": "x"}, {"id": "y"}]', mine.pk]) == "23514"
    assert update(org, sql, ["v1", one % SAID, mine.pk]) is None  # exactamente uno al final
    rewrite = '[{"id": "z", "body": "falso"}, {"id": "y", "body": "v1"}]'
    assert update(org, sql, ["v2", rewrite, mine.pk]) == "23514"  # el historial no se reescribe
    swapped = '[{"id": "y", "body": "v1"}, {"id": "x", "body": "%s"}, {"id": "z", "body": "v1"}]'
    assert update(org, sql, ["v2", swapped % SAID, mine.pk]) == "23514"  # ni se reordena
    alone = "UPDATE messages SET revoked_at = {} WHERE id = %s"  # la marca sola, tampoco
    assert update(org, alone.format("now()"), [mine.pk]) == "23514"
    stamp = "UPDATE messages SET revoked_at = now(), body = 'x', edits = edits || %s::jsonb"
    assert update(org, f"{stamp} WHERE id = %s", ['[{"body": "v1"}]', mine.pk]) is None
    assert update(org, f"{stamp} WHERE id = %s", ['[{"body": "x"}]', mine.pk]) == "23514"
    assert update(org, alone.format("NULL"), [mine.pk]) == "23514"  # ni se deshace
    for column, value in (("origin", "'CRM'"), ("phone_alert", "NULL"),
                          ("sender_type", "'SYSTEM'"), ("direction", "'INBOUND'")):  # fmt: skip
        assert update(org, f"UPDATE messages SET {column} = {value}", []) == "42501", column  # noqa: S608


def test_going_back_refuses_while_a_phone_change_exists_and_then_rolls_back_cleanly(
    talk: SimpleNamespace, migrator: DB
) -> None:
    assert run(echo()) == run(change("edit", "wamid.EDIT1")) == {"PROCESSED": 1}
    with as_migrator(), pytest.raises(RuntimeError, match="phone media or changed"):
        call_command("migrate", "conversations", "0075", verbosity=0)
    migrator.execute("DELETE FROM messages WHERE edits IS NOT NULL")
    trigger = "SELECT count(*) FROM pg_trigger WHERE tgname = 'messages_phone_change'"
    with as_migrator():
        call_command("migrate", "conversations", "0075", verbosity=0)
        assert migrator.execute(trigger).fetchone() == (0,)
        call_command("migrate", verbosity=0)
    assert migrator.execute(trigger).fetchone() == (1,)
