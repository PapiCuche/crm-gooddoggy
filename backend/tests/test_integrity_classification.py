"""F7-13d16 (#1405): un `IntegrityError` se reconoce por la restricción que nombra PostgreSQL
(`error.__cause__.diag.constraint_name`, con `core.db.constraints.violated`), nunca por su texto. Lo
que no es la restricción esperada se relanza tal cual. Con PostgreSQL real y `crm_app` donde hace
falta la base; los errores falsos fijan la clasificación de cada módulo sin depender del texto."""

import ast
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from django.db import IntegrityError
from psycopg import sql

from apps.catalog import brands, categories, products
from apps.contacts import commands as contacts
from apps.contacts import tags
from apps.conversations import commands as conversations
from apps.conversations import quick_replies
from apps.conversations.models import Conversation
from apps.deals import commands as deals
from apps.deals import opportunities
from apps.inventory import warehouses
from apps.organizations import branches
from apps.pricing import price_lists
from apps.tasks import commands as tasks
from core.db.constraints import violated
from core.tenancy.scope import tenant_scope
from tests import test_conversations_tables as tables
from tests.test_memberships import ctx

world = tables.world
APPS = Path(__file__).resolve().parents[1] / "apps"
NAME = re.compile(r"[a-z][a-z0-9_]*_(uq|fk|ex|ck)")
PROBE, PROBE_BODY = "messages_external_uq_probe_ck", "sonda F7-13d16"


class Cause(Exception):
    """Lo que psycopg deja en `__cause__`: solo su `diag.constraint_name` cuenta."""

    def __init__(self, name: str | None) -> None:
        super().__init__("texto de psycopg")
        self.diag = SimpleNamespace(constraint_name=name)


def fake(name: str | None, text: str = "sin nombres") -> IntegrityError:
    error = IntegrityError(text)
    error.__cause__ = Cause(name)
    return error


def lying(expected: str) -> IntegrityError:
    """El texto nombra la restricción esperada; PostgreSQL dice que es otra (lo que antes se
    tomaba por el choque esperado)."""
    return fake("otra_restriccion_ck", f'violates check constraint "{expected}"')


def test_the_name_comes_only_from_the_psycopg_diagnostic() -> None:
    assert violated(fake("messages_external_uq")) == "messages_external_uq"
    assert violated(lying("messages_external_uq")) == "otra_restriccion_ck"
    assert violated(IntegrityError('unique constraint "messages_external_uq"')) is None
    assert violated(fake(None, "messages_external_uq")) is None  # un error sin restricción
    no_diag = IntegrityError("messages_external_uq")
    no_diag.__cause__ = ValueError("messages_external_uq")
    assert violated(no_diag) is None


# Un sitio de cada módulo con su clasificador aparte: (función, restricción reconocida, resultado).
HELPERS: dict[str, tuple[Callable[[IntegrityError], Exception], str, type[Exception]]] = {
    "contacts.tags": (lambda e: tags._taken(e, "VIP"), tags.TAKEN_CONSTRAINT, tags.TagNameTaken),
    "contacts.commands": (contacts._reference, "contacts_owner_fk", contacts.BadReference),
    "catalog.categories": (
        lambda e: categories._taken(e, "perros"), categories.TAKEN_CONSTRAINT,
        categories.CategorySlugTaken,
    ),
    "catalog.products slug": (
        lambda e: products._taken(e, "s", "c"), products.SLUG_TAKEN, products.ProductSlugTaken,
    ),
    "catalog.products sku": (
        lambda e: products._taken(e, "s", "c"), products.SKU_TAKEN, products.SkuTaken,
    ),
    "deals.commands": (
        lambda e: deals._taken(e, "pipelines_code_uq", "lost_reasons_code_uq"),
        "lost_reasons_code_uq", deals.CodeTaken,
    ),
    "deals.opportunities": (
        opportunities._reference, "opportunities_contact_fk", opportunities.BadReference,
    ),
    "tasks.commands": (tasks._reference, "tasks_assigned_fk", tasks.BadReference),
    "conversations.quick_replies": (
        quick_replies._taken, "quick_replies_shortcut_uq", quick_replies.Taken,
    ),
}  # fmt: skip


@pytest.mark.parametrize("site", HELPERS)
def test_each_classifier_reads_the_constraint_name_and_reraises_anything_else(site: str) -> None:
    classify, name, expected = HELPERS[site]
    assert isinstance(classify(fake(name)), expected)  # sin el nombre en el texto
    for other in (lying(name), fake(None, name), IntegrityError(name), fake(name + "_x")):
        with pytest.raises(IntegrityError) as caught:
            classify(other)
        assert caught.value is other  # el mismo error, sin tocar


def test_a_reference_error_names_the_field_of_its_own_constraint() -> None:
    assert tasks._reference(fake("tasks_contact_fk")).field == "contact_id"  # type: ignore[attr-defined]
    assert contacts._reference(fake("contacts_branch_fk")).field == "branch_id"  # type: ignore[attr-defined]
    found = opportunities._reference(fake("opp_history_changed_by_fk"))
    assert found.field == "changed_by_user_id"  # type: ignore[attr-defined]


# Los sitios en línea: el error llega desde la auditoría, dentro del mismo `try`.
INLINE = {
    "organizations.branches": (branches, branches.BranchCodeTaken, "branches_org_code_uq"),
    "catalog.brands": (brands, brands.BrandSlugTaken, brands.TAKEN_CONSTRAINT),
    "inventory.warehouses code": (warehouses, warehouses.WarehouseCodeTaken, warehouses.CODE_TAKEN),
    "inventory.warehouses branch": (warehouses, warehouses.UnknownBranch, warehouses.BRANCH_FK),
    "pricing.price_lists": (price_lists, price_lists.PriceListCodeTaken, price_lists.CODE_TAKEN),
}


def create(module: Any, tenant: Any, branch: Any) -> Any:
    if module is branches:
        return branches.create_branch(tenant, code="AQP", name="Arequipa")
    if module is brands:
        return brands.create_brand(tenant, name="Marca")
    if module is warehouses:
        return warehouses.create_warehouse(tenant, branch_id=branch.pk, code="ALM", name="Almacén")
    return price_lists.create_price_list(tenant, code="LISTA", name="Lista", kind="RETAIL")


@pytest.mark.parametrize("site", INLINE)
def test_an_inline_site_answers_its_constraint_and_reraises_another(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    module, expected, name = INLINE[site]
    with tenant_scope(ctx(world.a)) as tenant:
        branch = branches.create_branch(tenant, code="LIM", name="Lima")
    for error in (fake(name), lying(name), fake(None, name)):

        def refused(*args: Any, error: IntegrityError = error, **kwargs: Any) -> None:
            raise error

        monkeypatch.setattr(module, "record", refused)
        with tenant_scope(ctx(world.a, world.ana)) as tenant:
            with pytest.raises((expected, IntegrityError)) as caught:
                create(module, tenant, branch)
        if error.__cause__.diag.constraint_name == name:  # type: ignore[union-attr]
            assert type(caught.value) is expected
        else:
            assert caught.value is error


def test_opening_a_conversation_reads_the_open_index_by_its_name(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El choque con `conversations_open_uq` va a buscar la conversación que abrió otra petición
    (aquí no hay ninguna: `DoesNotExist` lo delata); cualquier otro error se relanza."""
    name, wanted = "conversations_open_uq", {"contact_id": world.contact_a.pk}
    wanted["channel_account_id"] = world.account_a.pk
    for error in (fake(name), lying(name), fake(None, name)):

        def refused(*args: Any, error: IntegrityError = error, **kwargs: Any) -> None:
            raise error

        monkeypatch.setattr(conversations, "allocate", refused)
        with tenant_scope(ctx(world.a)) as tenant, pytest.raises(Exception) as caught:
            conversations.open_conversation(tenant, **wanted)
        if error.__cause__.diag.constraint_name == name:  # type: ignore[union-attr]
            assert type(caught.value) is Conversation.DoesNotExist
        else:
            assert caught.value is error


def inbound(world: SimpleNamespace, body: str, external: str = "wamid.SIMIN000001") -> Any:
    with tenant_scope(ctx(world.a)) as tenant:
        return conversations.record_inbound(
            tenant, contact_id=world.contact_a.pk, channel_account_id=world.account_a.pk,
            external_message_id=external, body=body,
        )  # fmt: skip


def test_record_inbound_reraises_a_constraint_whose_name_contains_the_index(
    world: SimpleNamespace, migrator: psycopg.Connection[Any]
) -> None:
    """Como `crm_app`: un `CHECK` cuyo nombre contiene `messages_external_uq` ya no se toma por el
    mensaje repetido (antes acababa en `DoesNotExist` al buscarlo). Con FORCE RLS, PostgreSQL no
    pone la fila en el `DETAIL` para `crm_app`; para `crm_migrator` (BYPASSRLS), sí."""
    stored, _ = inbound(world, "Hola")
    probe = sql.SQL("ALTER TABLE messages ADD CONSTRAINT {} CHECK (body <> {}) NOT VALID")
    migrator.execute(probe.format(sql.Identifier(PROBE), sql.Literal(PROBE_BODY)))
    try:
        with pytest.raises(IntegrityError) as caught:
            inbound(world, PROBE_BODY, "wamid.SIMIN000002")
        assert violated(caught.value) == PROBE
        assert "messages_external_uq" in str(caught.value)  # el texto engañaba a la comprobación
        assert PROBE_BODY not in str(caught.value)  # `crm_app`: sin la fila
        copy = {"id": str(uuid4()), "body": PROBE_BODY, "external_message_id": None}
        with pytest.raises(psycopg.errors.CheckViolation) as owner:  # una copia, otra vez el CHECK
            migrator.execute(
                "INSERT INTO messages SELECT (jsonb_populate_record(NULL::messages, "
                "to_jsonb(m) || %s::jsonb)).* FROM messages m WHERE id = %s",
                [json.dumps(copy), stored.pk],
            )
        assert PROBE_BODY in str(owner.value)  # `crm_migrator`: la fila entera en el `DETAIL`
    finally:
        migrator.execute(f"ALTER TABLE messages DROP CONSTRAINT {PROBE}")
    again, created = inbound(world, "Hola")  # y el repetido de verdad sigue reconociéndose
    assert (again.pk, created) == (stored.pk, False)


def named_constraints() -> dict[str, list[str]]:
    """Cada literal con forma de restricción de `backend/apps/` (sin migraciones): las
    comparaciones, los conjuntos, las claves de los mapas, los argumentos de los ayudantes y las
    constantes que importan de otro módulo (`pricing.models.OVERLAP`)."""
    found: dict[str, list[str]] = {}
    for path in sorted(APPS.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if NAME.fullmatch(node.value):
                    found.setdefault(node.value, []).append(str(path.relative_to(APPS)))
    return found


def test_every_constraint_name_the_code_classifies_exists_in_the_migrated_schema(
    world: SimpleNamespace, migrator: psycopg.Connection[Any]
) -> None:
    """Con igualdad exacta, un nombre mal escrito dejaría de reconocerse en silencio."""
    names = named_constraints()
    known = {"messages_external_uq", "qr_categories_name_uq", "lost_reasons_code_uq"}
    known |= {"tasks_assigned_fk", "product_prices_no_overlap_ex", "warehouses_branch_fk"}
    assert known <= set(names)  # la recolección no queda vacía
    schema = {
        name for (name,) in migrator.execute(
            "SELECT conname FROM pg_constraint "
            "UNION SELECT relname FROM pg_class WHERE relkind = 'i'"
        ).fetchall()
    }  # fmt: skip
    assert {n: where for n, where in names.items() if n not in schema} == {}


def handled_names(tree: ast.AST) -> list[tuple[str, list[ast.stmt]]]:
    """(nombre, cuerpo) de cada `except IntegrityError as nombre` y de cada función con un
    parámetro anotado `IntegrityError`."""

    def integrity(node: ast.expr | None) -> bool:
        if isinstance(node, ast.Tuple):
            return any(integrity(item) for item in node.elts)
        return node is not None and ast.unparse(node).split(".")[-1] == "IntegrityError"

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.name and integrity(node.type):
            found.append((node.name, node.body))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in [*node.args.args, *node.args.kwonlyargs]:
                if integrity(arg.annotation):
                    found.append((arg.arg, node.body))
    return found


def text_reads(name: str, body: list[ast.stmt]) -> list[str]:
    """Lo que lee el texto del error: `str()`/`repr()` del error o de su causa, `.args`, o el error
    dentro de una f-string. Leer `diag` o el tipo no cuenta."""

    def rooted(node: ast.expr) -> bool:
        while isinstance(node, ast.Attribute) and node.attr == "__cause__":
            node = node.value
        return isinstance(node, ast.Name) and node.id == name

    bad = []
    for node in (inner for statement in body for inner in ast.walk(statement)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("str", "repr", "format") and node.args and rooted(node.args[0]):
                bad.append(ast.unparse(node))
        if isinstance(node, ast.Attribute) and node.attr == "args" and rooted(node.value):
            bad.append(ast.unparse(node))
        if isinstance(node, ast.FormattedValue) and rooted(node.value):
            bad.append(ast.unparse(node))
    return bad


def test_the_guard_catches_text_reads_and_lets_the_diagnostic_and_the_type_through() -> None:
    caught = """
try: pass
except (ValueError, IntegrityError) as e:
    if "x_uq" in str(e): pass
    if e.args[0]: pass
    log(f"{e.__cause__}")
    log(type(e).__name__, violated(e), e.__cause__.diag.constraint_name)
def helper(error: db.IntegrityError) -> None:
    text = repr(error.__cause__)
def other(error: ValueError) -> None:
    text = str(error)
"""
    tree = ast.parse(caught)
    reads = [read for name, body in handled_names(tree) for read in text_reads(name, body)]
    assert sorted(reads) == ["e.args", "repr(error.__cause__)", "str(e)", "{e.__cause__}"]


def test_no_integrity_error_in_backend_apps_is_classified_by_its_text() -> None:
    reads = {}
    for path in sorted(APPS.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        for name, body in handled_names(ast.parse(path.read_text())):
            if found := text_reads(name, body):
                reads[str(path.relative_to(APPS))] = found
    assert reads == {}
