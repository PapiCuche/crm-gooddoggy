"""MEDIA-03 (ADR-054 D-MEDIA-05, C7): el PDF que manda el cliente por WhatsApp. Solo PDF por magic
bytes, hasta 16 MB, nunca cifrado, con antivirus, y sin guardar ni registrar su nombre. PostgreSQL
real como `crm_app` (y SQL crudo), la Graph API del simulador, un almacén en memoria y un `clamd`
falso."""

import importlib
import io
import logging
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection

from apps.conversations import inbound, media, scan
from apps.conversations.models import ChannelAccount
from core.tenancy.context import ActorType, TenantContext
from core.tenancy.scope import tenant_scope
from tests.logs import log_text
from tests.meta_sim.graph import EICAR_PDF, PDF, FakeMedia
from tests.meta_sim.webhooks import document_message
from tests.test_media_message_types import raw
from tests.test_media_scan import clamd, status
from tests.test_message_media import MEDIA, attachments, files, receive, state, world
from tests.test_pipelines_tables import as_migrator

__all__ = ["clamd", "world"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
CAP = 16 << 20
NAME, CAPTION, SHA = "cotizacion-secreta-de-ana.pdf", "pie-privado-del-cliente", "e3b0c4" * 10
DOCX = b"PK\x03\x04\x14\x00\x06\x00" + bytes(40)  # un .docx es un ZIP


def received(w: Any, migrator: DB, content: bytes, wamid: str = "wamid.D1") -> UUID:
    """Un documento del cliente con la forma de Meta y un nombre, un pie y un `sha256` propios."""
    w.graph.media[MEDIA] = FakeMedia(content, mime="application/pdf")
    payload = document_message(MEDIA, wamid=wamid, filename=NAME, caption=CAPTION)
    payload["document"]["sha256"] = SHA
    context = TenantContext(w.a, "webhook", actor_type=ActorType.INTEGRATION)
    with tenant_scope(context):
        inbound.receive(context, ChannelAccount.objects.get(pk=w.account), payload)
    return attachments(migrator)[-1]


def anywhere(migrator: DB, text: str) -> list[str]:
    """Las tablas de la base que contienen `text` en alguna fila (como el migrador: todo)."""
    tables = migrator.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
    ).fetchall()
    return [
        name for (name,) in tables
        if migrator.execute(
            f"SELECT 1 FROM public.{name} t WHERE t::text LIKE %s LIMIT 1",  # noqa: S608
            [f"%{text}%"],
        ).fetchone()
    ]  # fmt: skip


def test_a_clean_pdf_ends_done_and_clean_with_a_generated_name_nowhere_its_own(
    world: Any, migrator: DB, clamd: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        pk = received(world, migrator, PDF)
        row = migrator.execute(
            "SELECT m.message_type, m.body, a.kind FROM messages m JOIN message_attachments a "
            "ON a.message_id = m.id WHERE a.id = %s", [pk],
        ).fetchone()  # fmt: skip
        assert row == ("DOCUMENT", "Documento recibido", "DOCUMENT")
        assert media.fetch(world.a, pk) == ("DONE", None)
        ((file_id, key, *rest),) = files(migrator)
        assert rest[:3] == ["documento.pdf", "application/pdf", len(PDF)]
        assert scan.scan(world.a, file_id, 1) == ("CLEAN", None)
    assert state(migrator, pk) == ("DONE", None, 1) and world.blobs.objects[key][0] == PDF
    logged = log_text(caplog)
    for hidden in (NAME, "cotizacion", CAPTION, SHA):  # C4: ni en la base ni en los registros
        assert anywhere(migrator, hidden) == [], hidden
        assert hidden not in logged, hidden
    assert MEDIA not in logged  # el id del medio de Meta tampoco se registra


def test_eicar_in_a_pdf_ends_infected_and_audited_by_ids(
    world: Any, migrator: DB, clamd: Any
) -> None:
    pk = received(world, migrator, EICAR_PDF)
    assert media.fetch(world.a, pk) == ("DONE", None)
    ((file_id, *_),) = files(migrator)
    assert scan.scan(world.a, file_id, 1) == ("INFECTED", None)
    assert status(migrator, file_id) == "INFECTED"
    audit = "SELECT changes::text || metadata::text FROM audit_logs WHERE entity_id = %s"
    ((text,),) = migrator.execute(audit, [file_id]).fetchall()
    assert "Eicar" in text and NAME not in text and "documento" not in text


@pytest.mark.parametrize(("size", "outcome"), [(CAP, "DONE"), (CAP + 1, "TOO_LARGE")])
def test_the_cap_is_16_mb_and_a_bigger_pdf_fails_without_a_blob(
    world: Any, migrator: DB, size: int, outcome: str
) -> None:
    pk = received(world, migrator, PDF + bytes(size - len(PDF)))
    assert media.fetch(world.a, pk) == (outcome, None)
    if outcome == "DONE":
        assert files(migrator)[0][4] == CAP
    else:
        assert state(migrator, pk) == ("FAILED", "TOO_LARGE", 1)
        assert world.blobs.objects == {} and files(migrator) == []
    assert scan.CAP == CAP  # el antivirus lee el PDF entero (`StreamMaxLength 32M` en clamd)


@pytest.mark.parametrize(("content", "code"), [
    (DOCX, "TYPE_NOT_ALLOWED"), (b"\xff\xd8\xff\xe0" + bytes(60), "TYPE_MISMATCH"),
    (b"<html>%PDF-1.4</html>", "TYPE_NOT_ALLOWED"),
    (PDF.replace(b"<< /Root 1 0 R >>", b"<< /Root 1 0 R /Encrypt 2 0 R >>"), "ENCRYPTED"),
    (PDF + b"2 0 obj\n<< /Type /XRef /Encr#79pt 3 0 R /Size 4 >>\nstream\n", "ENCRYPTED"),
    (PDF + b"<</Encrypt<</Filter/Standard>>>>", "ENCRYPTED"),
])  # fmt: skip
def test_not_a_pdf_or_an_encrypted_pdf_fails_and_stores_nothing(
    world: Any, migrator: DB, content: bytes, code: str
) -> None:
    pk = received(world, migrator, content)
    assert media.fetch(world.a, pk) == (code, None)
    assert state(migrator, pk) == ("FAILED", code, 1)
    assert world.blobs.objects == {} and files(migrator) == []


@pytest.mark.parametrize(("content", "found"), [
    (PDF, False), (PDF + b"/EncryptMetadata false", False), (PDF + b"/encrypt 1", False),
    (PDF + b"/Encr#79Pt 1", False),  # otro nombre: `#79` es `y`, pero `P` no es `p`
    (PDF + b"/Encrypt", True), (PDF + b"/Encr#79#70t 1", True), (PDF + b"/#45ncrypt[", True),
    (bytes((1 << 20) - 4) + b"/Encrypt 1", True),  # partido entre dos trozos
])  # fmt: skip
def test_the_encryption_key_is_found_also_escaped_and_across_chunks(
    content: bytes, found: bool
) -> None:
    assert media.encrypted(io.BytesIO(content)) is found


def test_a_pdf_named_otherwise_or_sent_as_another_kind_is_never_a_document(
    world: Any, migrator: DB
) -> None:
    world.graph.media[MEDIA] = FakeMedia(PDF, mime="image/jpeg")  # lo que Meta dice no cuenta
    payload = document_message(MEDIA, wamid="wamid.I1") | {"type": "image"}
    payload["image"] = payload.pop("document")
    context = TenantContext(world.a, "webhook", actor_type=ActorType.INTEGRATION)
    with tenant_scope(context):
        inbound.receive(context, ChannelAccount.objects.get(pk=world.account), payload)
    (pk,) = attachments(migrator)
    assert media.fetch(world.a, pk) == ("TYPE_MISMATCH", None)


# ---- Lo que la base hace cumplir, como `crm_app` ----

MESSAGE = (
    "INSERT INTO messages (id, organization_id, conversation_id, channel_account_id, direction, "
    "sender_type, sender_user_id, message_type, body, delivery_status, file_id, created_at) "
    "SELECT gen_random_uuid(), organization_id, conversation_id, channel_account_id, %s, %s, %s, "
    "%s, 'x', %s, %s, now() FROM messages LIMIT 1"
)
ATTACH = (
    "INSERT INTO message_attachments (id, organization_id, message_id, kind, external_media_id, "
    "download_status, attempts, created_at, updated_at) SELECT gen_random_uuid(), "
    "organization_id, id, %s, '300000000000001', 'PENDING', 0, now(), now() FROM messages "
    "WHERE body = 'x' LIMIT 1"
)
FAIL = "UPDATE message_attachments SET download_status = 'FAILED', failure_code = %s"


def constraint(org: UUID, sql: str, params: list[Any]) -> str:
    with pytest.raises(DatabaseError) as caught:
        raw(org, sql, params)
    return caught.value.__cause__.diag.constraint_name  # type: ignore[union-attr,no-any-return]


def test_the_database_takes_an_inbound_document_only_in_its_attachment(
    world: Any, migrator: DB
) -> None:
    received(world, migrator, PDF)
    user = "00000000-0000-7000-8000-000000000001"  # los CHECK van antes que las FK
    file = "00000000-0000-7000-8000-000000000002"
    for row in (
        ["OUTBOUND", "USER", user, "DOCUMENT", "QUEUED", None],  # saliente sin su archivo
        ["OUTBOUND", "SYSTEM", None, "DOCUMENT", "QUEUED", None],
        ["INBOUND", "CONTACT", None, "DOCUMENT", None, file],  # entrante con archivo propio
        ["INBOUND", "CONTACT", None, "AUDIO", None, file],
    ):
        assert constraint(world.a, MESSAGE, row) == "messages_file_ck", row
    raw(world.a, MESSAGE, ["INBOUND", "CONTACT", None, "DOCUMENT", None, None])  # entrante: sí
    for kind in ("PDF", "document", "FILE"):
        assert constraint(world.a, ATTACH, [kind]) == "message_attachments_values_ck", kind
    raw(world.a, ATTACH, ["DOCUMENT"])
    assert constraint(world.a, FAIL, ["ENCRYPTED_PDF"]) == "message_attachments_failure_ck"
    raw(world.a, FAIL, ["ENCRYPTED"])
    assert migrator.execute("SELECT DISTINCT failure_code FROM message_attachments").fetchall() == [
        ("ENCRYPTED",)
    ]


VALID = (
    "SELECT conname, convalidated FROM pg_constraint WHERE conname IN ("
    "'message_attachments_values_ck', 'message_attachments_failure_ck', 'messages_file_ck') "
    "ORDER BY conname"
)
BEFORE = importlib.import_module(
    "apps.conversations.migrations.0090_inbound_documents"
).Migration.dependencies[0][1]


def test_the_migrations_go_back_and_forward_and_back_refuses_with_documents(
    world: Any, migrator: DB
) -> None:
    names = ["message_attachments_failure_ck", "message_attachments_values_ck", "messages_file_ck"]
    assert migrator.execute(VALID).fetchall() == [(n, True) for n in names]
    receive(world, "location")  # un mensaje sin adjunto, para probar el `CHECK` anterior
    with as_migrator():
        call_command("migrate", "conversations", BEFORE, verbosity=0)
    assert migrator.execute(VALID).fetchall() == [(n, True) for n in names]
    with pytest.raises(psycopg.errors.CheckViolation):  # el `CHECK` anterior no lo admite
        migrator.execute(ATTACH.replace("body = 'x'", "true"), ["DOCUMENT"])
    with as_migrator():
        call_command("migrate", "conversations", "0090", verbosity=0)
    assert migrator.execute(VALID).fetchall() == [(n, False) for n in names]  # rigen sin recorrer
    with as_migrator():
        call_command("migrate", "conversations", verbosity=0)
        with connection.cursor() as cursor:  # sin `lock_timeout` colgado en la conexión
            cursor.execute("SHOW lock_timeout")
            assert cursor.fetchone() == ("0",)
    assert migrator.execute(VALID).fetchall() == [(n, True) for n in names]
    received(world, migrator, PDF)
    with as_migrator(), pytest.raises(RuntimeError, match="inbound documents"):
        call_command("migrate", "conversations", BEFORE, verbosity=0)
    assert migrator.execute(VALID).fetchall() == [(n, True) for n in names]  # nada cambió
    assert len(attachments(migrator)) == 1
    with as_migrator():  # la `0091` (sin paso atrás) quedó desmarcada antes de la negativa
        call_command("migrate", "conversations", verbosity=0)
