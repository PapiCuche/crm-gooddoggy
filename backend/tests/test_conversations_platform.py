"""F6-PERF-01 (#1157): `conversations.platform`, la red de la cuenta copiada por la base
(migraciones 0069 a 0071) para que la lista de una red use su índice. Solo la escribe el
disparador; la FK compuesta y el CHECK la atan aunque el disparador faltara. La imagen anterior
(que no conoce la columna) sigue escribiendo durante y después de las migraciones (ADR-033 §7): se
repiten sus escrituras como `crm_app`, con el contexto de tenant de siempre. Datos ficticios."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection
from django.utils import timezone

from apps.contacts.models import Contact
from apps.conversations.models import ChannelAccount, Conversation
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests.test_conversations_tables import conversation, first, pending_account, world
from tests.test_memberships import ctx
from tests.test_pipelines_tables import as_migrator

__all__ = ["world"]  # el fixture, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
FILL = import_module("apps.conversations.migrations.0070_backfill_conversation_platform")
INDEX = import_module("apps.conversations.migrations.0071_conversations_platform_index")
# Lo que escribe la imagen anterior: todas las columnas de su modelo, que no tiene `platform`.
OLD = [f for f in Conversation._meta.concrete_fields if f.name != "platform" and not f.generated]


def stored(migrator: DB, pk: UUID) -> Any:
    row = migrator.execute("SELECT platform FROM conversations WHERE id = %s", [pk]).fetchone()
    return row and row[0]


def old_insert(tenant: TenantContext, account: Any, number: str) -> UUID:
    """El `INSERT` de la imagen anterior, con el ORM (sus columnas y sus `pre_save`), como
    `crm_app` y en `tenant_scope`, que fija los GUC de tenant igual que en producción."""
    org = tenant.organization_id
    with tenant_scope(tenant):
        who = Contact.objects.create(display_name=number)
        row = Conversation(
            organization_id=org, number=number, contact_id=who.pk,
            channel_account_id=account.pk, last_message_at=timezone.now(),
        )  # fmt: skip
        Conversation.objects.all()._insert([row], fields=OLD)  # type: ignore[attr-defined]
    return row.pk


def old_save(tenant: TenantContext, pk: UUID) -> None:
    """El `save()` sin `update_fields` de la imagen anterior: todas sus columnas, sin `platform`."""
    with tenant_scope(tenant):
        row = Conversation.objects.get(pk=pk)
        same = {f.attname: getattr(row, f.attname) for f in OLD if not f.primary_key}
        Conversation.objects.filter(pk=pk).update(**same | {"version": row.version + 1})


def old_update(tenant: TenantContext, pk: UUID) -> None:
    """Un `update_fields` o `.update()` de otras columnas (el de cada mensaje)."""
    with tenant_scope(tenant):
        Conversation.objects.filter(pk=pk).update(status="OPEN", last_message_at=timezone.now())


def test_the_database_writes_the_platform_and_follows_the_account(
    world: SimpleNamespace, migrator: DB
) -> None:
    convo = conversation(world.a, world.contact_a, world.account_a, platform="INSTAGRAM")
    assert stored(migrator, convo.pk) == "SANDBOX"  # lo que manda la aplicación se ignora
    pending = pending_account(world.a)
    for change, platform in (("MESSENGER", "SANDBOX"), ({"channel_account_id": pending.pk},
                             "WHATSAPP")):  # fmt: skip  # otra cuenta: su red
        with tenant_scope(ctx(world.a)):
            Conversation.objects.filter(pk=convo.pk).update(
                **(change if isinstance(change, dict) else {"platform": change})
            )
        assert stored(migrator, convo.pk) == platform
    with tenant_scope(ctx(world.a)), pytest.raises(DatabaseError, match="permission denied"):
        ChannelAccount.objects.filter(pk=pending.pk).update(platform="MESSENGER")  # `crm_app` no
    moved = "UPDATE channel_accounts SET platform = %s, external_parent_id = NULL WHERE id = %s"
    with pytest.raises(psycopg.errors.CheckViolation, match="conversations_identity_required"):
        migrator.execute(moved, ["MESSENGER", pending.pk])  # arrastrada, sin su identidad social
    migrator.execute(moved, ["SANDBOX", pending.pk])  # `PENDING` aún cambia (solo el migrador)
    assert stored(migrator, convo.pk) == "SANDBOX"  # la FK la arrastra (`ON UPDATE CASCADE`)


def test_without_the_trigger_postgresql_still_refuses_a_wrong_or_missing_platform(
    world: SimpleNamespace, migrator: DB
) -> None:
    convo = first(world)
    with migrator.transaction(force_rollback=True):  # el disparador vuelve al deshacer
        migrator.execute("ALTER TABLE conversations DISABLE TRIGGER conversations_platform")
        for value, constraint in (("WHATSAPP", "conversations_platform_fk"),
                                  (None, "conversations_platform_ck")):  # fmt: skip
            with pytest.raises(psycopg.errors.IntegrityError) as caught, migrator.transaction():
                migrator.execute(
                    "UPDATE conversations SET platform = %s WHERE id = %s", [value, convo.pk]
                )
            assert caught.value.diag.constraint_name == constraint
    assert stored(migrator, convo.pk) == "SANDBOX"


def test_an_account_of_another_organization_is_refused_by_the_trigger_as_by_the_fk(
    world: SimpleNamespace,
) -> None:
    for platform in (None, "SANDBOX"):  # con la red de la cuenta ajena, tampoco
        with tenant_scope(ctx(world.a)), pytest.raises(IntegrityError) as caught:
            conversation(world.a, world.contact_a, world.account_b, platform=platform)
        diag = caught.value.__cause__.diag  # type: ignore[union-attr]
        assert diag.constraint_name == "conversations_channel_account_fk"
        assert diag.message_primary.endswith("(conversations_platform)")  # no deja `NULL`


def test_the_previous_image_keeps_writing_through_the_migrations(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, ana = ctx(world.a), ctx(world.a, world.ana)  # un proceso de fondo y una petición
    with as_migrator():
        call_command("migrate", "conversations", "0068", verbosity=0)
    rows = {n: old_insert(worker, world.account_a, f"CONV-0010{n}") for n in range(5)}
    with as_migrator():
        call_command("migrate", "conversations", "0069", verbosity=0)
    assert {stored(migrator, pk) for pk in rows.values()} == {None}  # aún sin rellenar
    old_update(worker, rows[0])  # de otras columnas: no falla y no la rellena
    old_save(ana, rows[1])  # toda la fila: la rellena
    rows[5] = old_insert(ana, world.account_a, "CONV-00105")  # la rellena
    assert [stored(migrator, rows[n]) for n in (0, 1, 5)] == [None, "SANDBOX", "SANDBOX"]
    monkeypatch.setattr(FILL, "BATCH", 2)  # muchas tandas: la última también se rellena
    with as_migrator():
        call_command("migrate", "conversations", verbosity=0)
    assert {stored(migrator, pk) for pk in rows.values()} == {"SANDBOX"}
    valid = migrator.execute(
        "SELECT conname, convalidated FROM pg_constraint WHERE conrelid = 'conversations'::regclass"
        " AND conname LIKE 'conversations_platform_%' ORDER BY 1"
    ).fetchall()
    assert valid == [("conversations_platform_ck", True), ("conversations_platform_fk", True)]
    assert migrator.execute(INDEX.STATE, [INDEX.INDEX]).fetchall() == [(True, INDEX.DEFINITION)]
    for tenant in (worker, ana):  # tras volver atrás: la imagen anterior sobre el esquema nuevo
        old_update(tenant, rows[0])
        old_save(tenant, rows[0])
    late = old_insert(worker, world.account_a, "CONV-00106")
    assert stored(migrator, late) == stored(migrator, rows[0]) == "SANDBOX"
    with as_migrator():  # repetirla no cambia nada
        FILL.fill(None, SimpleNamespace(connection=connection))
    with pytest.raises(RuntimeError, match="BYPASSRLS"):  # `crm_app` no ve todas las filas
        FILL.fill(None, SimpleNamespace(connection=connection))
