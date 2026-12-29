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
from apps.conversations.models import ChannelAccount, Conversation, Message
from apps.deals import commands as deals
from apps.deals import opportunities
from apps.inventory import warehouses
from apps.organizations import branches
from apps.pricing import price_lists
from apps.tasks import commands as tasks
from core.db.constraints import violated
from core.tenancy.scope import require_scope, tenant_scope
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


def test_the_sandbox_account_and_a_message_id_read_their_own_index_and_nothing_else(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """F7-13d21: la cuenta Sandbox que otra petición creó a la vez (aquí no la hay: `DoesNotExist`
    lo delata) y el `client_message_id` de otra conversación; cualquier otro error se relanza."""
    settings.SANDBOX_INBOUND_ENABLED = True
    convo = tables.conversation(world.a, world.contact_a, world.account_a)
    sites: list[tuple[Any, str, type[Exception], Callable[[Any], Any]]] = [
        (ChannelAccount, "channel_accounts_external_uq", ChannelAccount.DoesNotExist,
         conversations.ensure_sandbox_account),
        (Message, "messages_client_uq", conversations.ClientMessageConflict,
         lambda tenant: conversations._insert(
             tenant, require_scope(tenant), convo, uuid4(), "Hola", direction="OUTBOUND"
         )),
    ]  # fmt: skip
    for model, name, expected, call in sites:
        for error in (fake(name), lying(name), fake(None, name), fake(name + "_x")):

            def refused(*args: Any, error: IntegrityError = error, **kwargs: Any) -> None:
                raise error

            monkeypatch.setattr(model, "save", refused)
            with (
                tenant_scope(ctx(world.a, world.ana)) as tenant,
                pytest.raises(Exception) as caught,
            ):
                call(tenant)
            if violated(error) == name:
                assert type(caught.value) is expected
            else:
                assert caught.value is error
        monkeypatch.undo()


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


Module = dict[str, ast.expr]  # las constantes de nivel de módulo y los nombres importados
CAUGHT = ("IntegrityError", "DatabaseError")
LOGGING = ("debug", "info", "warning", "error", "exception", "critical", "log")
EXC_TEXT = ("traceback.format_exc", "traceback.print_exc", "sys.exc_info", "sys.exception")
# El único clasificador que no relanza lo que no reconoce, a propósito: las reglas de la base de las
# cotizaciones son un «no» de negocio (409 sin detalle) y su nombre va al registro del servidor.
TRANSLATES_ALL = {"quotes/commands.py:_reference"}
ANSWERS = ("bool", "str | None")  # una pregunta sobre el error (¿es este?, ¿cuál?), no un error


def sources() -> dict[str, tuple[Path, ast.Module]]:
    """Cada módulo de `backend/apps/` sin migraciones, por su nombre (`apps.inventory.stock`)."""
    found = {}
    for path in sorted(APPS.rglob("*.py")):
        if "migrations" not in path.parts:
            parts = path.relative_to(APPS.parent).with_suffix("").parts
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            found[module] = (path, ast.parse(path.read_text()))
    return found


def bindings(tree: ast.Module) -> Module:
    """`NOMBRE = expr` (también `A, B = x, y`) y `from apps.m import N as A` (como `apps.m.N`)."""
    found: Module = {}
    for statement in tree.body:
        value = getattr(statement, "value", None)
        targets: list[Any] = [getattr(statement, "target", None)]
        if isinstance(statement, ast.Assign):
            targets = list(statement.targets)
        for target in targets:
            if isinstance(target, ast.Name) and value is not None:
                found[target.id] = value
            if isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple):
                pairs = zip(target.elts, value.elts, strict=True)
                found |= {t.id: v for t, v in pairs if isinstance(t, ast.Name)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("apps"):
            for alias in node.names:
                dotted = f"{node.module}.{alias.name}"
                found[alias.asname or alias.name] = ast.parse(dotted, mode="eval").body
    return found


def strings(
    node: ast.expr | None, module: str, modules: dict[str, Module], depth: int = 0
) -> set[str]:
    """Los textos de una expresión: un literal, una colección (de un mapa, sus claves), una
    constante del módulo o una importada (`stock.KEY_TAKEN`, `OVERLAP`)."""
    if node is None or depth > 6:
        return set()

    def again(item: ast.expr | None, where: str = module) -> set[str]:
        return strings(item, where, modules, depth + 1)

    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
        return set().union(*map(again, node.elts))
    if isinstance(node, ast.Dict):
        return set().union(*map(again, node.keys))
    if isinstance(node, ast.Call) and ast.unparse(node.func) in ("frozenset", "set", "tuple"):
        return set().union(*map(again, node.args))
    if isinstance(node, ast.Name):
        return again(modules.get(module, {}).get(node.id))
    if isinstance(node, ast.Attribute):
        owner = ast.unparse(node.value)
        bound = modules.get(module, {}).get(owner)  # `from apps.inventory import stock`
        owner = ast.unparse(bound) if bound is not None else owner
        if owner in modules:
            return again(ast.Name(node.attr), owner)
    return set()


def compared(tree: ast.Module, module: str, modules: dict[str, Module]) -> set[str]:
    """Lo que se compara con el nombre que dio PostgreSQL (`violated(…)`, `.constraint_name`, una
    variable que lo guarda o un ayudante que lo devuelve), función a función: con `==`, `!=`,
    `in` o `not in`, o como clave de `.get`. Así entran los nombres sin sufijo (F7-13d21)."""
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    helpers = {
        function.name for function in functions for node in ast.walk(function)
        if isinstance(node, ast.Return) and "constraint_name" in ast.unparse(node)
    }  # fmt: skip
    found: set[str] = set()
    for function in functions:
        held: set[str] = set()

        def named(node: ast.expr, held: set[str] = held) -> bool:
            if isinstance(node, ast.BoolOp):
                return any(map(named, node.values))
            if isinstance(node, ast.NamedExpr):
                return named(node.value)
            if isinstance(node, ast.Name):
                return node.id in held
            if isinstance(node, ast.Attribute):
                return node.attr == "constraint_name"
            if isinstance(node, ast.Call):
                called = ast.unparse(node.func)
                first = [a.value for a in node.args[1:2] if isinstance(a, ast.Constant)]
                return called in ("violated", *helpers) or first == ["constraint_name"]
            return False

        for _ in range(2):  # una variable puede tomar el nombre de otra
            for node in ast.walk(function):
                if isinstance(node, ast.Assign) and named(node.value):
                    held |= {t.id for t in node.targets if isinstance(t, ast.Name)}
                if isinstance(node, ast.NamedExpr) and named(node.value):
                    held.add(node.target.id)
        for node in ast.walk(function):
            if isinstance(node, ast.Compare) and any(
                map(named, sides := [node.left, *node.comparators])
            ):
                found |= set().union(*(strings(s, module, modules) for s in sides if not named(s)))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "get" and node.args and named(node.args[0]):
                    found |= strings(node.func.value, module, modules)
    return found


def named_constraints() -> dict[str, list[str]]:
    """Cada nombre de restricción de `backend/apps/` (sin migraciones): los literales con forma de
    restricción (`_uq`, `_fk`, `_ex`, `_ck`) y, con cualquier forma, lo que se compara con el
    nombre que dio PostgreSQL, en el sitio o en una constante propia o importada: el
    `organizations_pkey`, un `…_key` de PostgreSQL o el nombre de un disparador (F7-13d21)."""
    trees = sources()
    modules = {module: bindings(tree) for module, (_, tree) in trees.items()}
    found: dict[str, list[str]] = {}
    for module, (path, tree) in trees.items():
        names = {
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and NAME.fullmatch(node.value)
        }  # fmt: skip
        for name in sorted(names | compared(tree, module, modules)):
            found.setdefault(name, []).append(str(path.relative_to(APPS)))
    return found


def test_the_names_compared_with_the_diagnostic_are_collected_whatever_their_shape() -> None:
    tree = ast.parse("""
from apps.m import OTHER
from apps import m
KEYS = frozenset({"a_pkey", "b_uniq"})
def _name(error):
    return getattr(error.__cause__.diag, "constraint_name", None)
def f(error, name):
    found = violated(error)
    if found in KEYS or found == OTHER or m.LAST != violated(error): pass
    if (kept := _name(error)) == "c_guard" or name == "not_this": pass
    field = REFS.get(violated(error) or "")
REFS = {"d_fk": "x"}
""")
    other = ast.parse('OTHER, LAST = "e_member", "f_once"')
    modules = {"apps.n": bindings(tree), "apps.m": bindings(other)}
    found = compared(tree, "apps.n", modules)
    assert found == {"a_pkey", "b_uniq", "c_guard", "d_fk", "e_member", "f_once"}


def test_every_constraint_name_the_code_classifies_exists_in_the_migrated_schema(
    world: SimpleNamespace, migrator: psycopg.Connection[Any]
) -> None:
    """Con igualdad exacta, un nombre mal escrito dejaría de reconocerse en silencio. Los de los
    disparadores (`USING … CONSTRAINT = '…'`) cuentan como del esquema."""
    names = named_constraints()
    known = {"messages_external_uq", "qr_categories_name_uq", "lost_reasons_code_uq"}
    known |= {"tasks_assigned_fk", "product_prices_no_overlap_ex", "warehouses_branch_fk"}
    known |= {"organizations_pkey", "organizations_slug_key", "users_email_key"}
    known |= {"quotes_answer_expired", "ai_budget_requester_member", "messages_history_guard"}
    assert known <= set(names)  # la recolección no queda vacía
    schema = {
        name for (name,) in migrator.execute(
            "SELECT conname FROM pg_constraint "
            "UNION SELECT relname FROM pg_class WHERE relkind = 'i' "
            "UNION SELECT (regexp_matches(prosrc, 'CONSTRAINT\\s*=\\s*''([a-z0-9_]+)''', 'g'))[1] "
            "FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
        ).fetchall()
    }  # fmt: skip
    assert {n: where for n, where in names.items() if n not in schema} == {}


def caught(node: ast.expr | None, kinds: tuple[str, ...] = CAUGHT) -> bool:
    if isinstance(node, ast.Tuple):
        return any(caught(item, kinds) for item in node.elts)
    return node is not None and ast.unparse(node).split(".")[-1] in kinds


def handled_names(tree: ast.AST) -> list[tuple[str, list[ast.stmt]]]:
    """(nombre, cuerpo) de cada `except IntegrityError|DatabaseError as nombre` y de cada función
    con un parámetro anotado con una de las dos."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.name and caught(node.type):
            found.append((node.name, node.body))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in [*node.args.args, *node.args.kwonlyargs]:
                if caught(arg.annotation):
                    found.append((arg.arg, node.body))
    return found


def text_reads(name: str, body: list[ast.stmt]) -> list[str]:
    """Lo que lee el texto del error, de su causa (`__cause__`), de su contexto (`__context__`) o
    de su `diag`: `str()`/`repr()`/`ascii()`/`format()`, `.format()`, `%`, una f-string, el error
    en un registro (o `exc_info`, `.exception`), `.args`, `.pgerror` o `diag.message_*` (también
    con `getattr`). Leer `diag.constraint_name` o el tipo no cuenta."""

    def rooted(node: ast.expr) -> bool:
        while isinstance(node, ast.Attribute) and node.attr in ("__cause__", "__context__", "diag"):
            node = node.value
        return isinstance(node, ast.Name) and node.id == name

    def textual(attr: object) -> bool:
        return attr in ("args", "pgerror") or str(attr).startswith("message_")

    bad = []
    for node in (inner for statement in body for inner in ast.walk(statement)):
        if isinstance(node, ast.Call):
            values = [*node.args, *(k.value for k in node.keywords)]
            called = node.func.id if isinstance(node.func, ast.Name) else None
            method = node.func.attr if isinstance(node.func, ast.Attribute) else None
            if ast.unparse(node.func) in EXC_TEXT:  # el error en curso, sin nombrarlo
                bad.append(ast.unparse(node))
            elif (
                called in ("str", "repr", "ascii", "format", "vars")
                and node.args
                and rooted(node.args[0])
            ):
                bad.append(ast.unparse(node))
            elif method in ("format", *LOGGING) and any(map(rooted, values)):
                bad.append(ast.unparse(node))
            elif method == "exception" or any(k.arg == "exc_info" for k in node.keywords):
                bad.append(ast.unparse(node))
            elif called == "getattr" and len(node.args) > 1 and rooted(node.args[0]):
                if isinstance(node.args[1], ast.Constant) and textual(node.args[1].value):
                    bad.append(ast.unparse(node))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            if any(
                map(rooted, node.right.elts if isinstance(node.right, ast.Tuple) else [node.right])
            ):
                bad.append(ast.unparse(node))
        if isinstance(node, ast.Attribute) and textual(node.attr) and rooted(node.value):
            bad.append(ast.unparse(node))
        if isinstance(node, ast.FormattedValue) and rooted(node.value):
            bad.append(ast.unparse(node))
    return bad


def test_the_guard_catches_text_reads_and_lets_the_diagnostic_and_the_type_through() -> None:
    source = """
try: pass
except (ValueError, IntegrityError) as e:
    if "x_uq" in str(e): pass
    if e.args[0]: pass
    log(f"{e.__cause__}")
    log(type(e).__name__, violated(e), e.__cause__.diag.constraint_name)
    text = "%s" % e.__context__
    text = "{}".format(e)
    logger.warning("x %s", e)
    logger.info("x", exc_info=True)
    text = e.__cause__.pgerror + e.__cause__.diag.message_detail + getattr(e.__cause__, "pgerror")
    text = traceback.format_exc() + str(sys.exc_info()) + str(vars(e))
except DatabaseError as d:
    raise Wrapped(ascii(d.__cause__.diag)) from None
def helper(error: db.IntegrityError) -> None:
    text = repr(error.__cause__)
def other(error: ValueError) -> None:
    text = str(error)
"""
    tree = ast.parse(source)
    reads = [read for name, body in handled_names(tree) for read in text_reads(name, body)]
    assert sorted(reads) == sorted([
        "str(e)", "e.args", "{e.__cause__}", "'%s' % e.__context__", "'{}'.format(e)",
        "logger.warning('x %s', e)", "logger.info('x', exc_info=True)", "e.__cause__.pgerror",
        "e.__cause__.diag.message_detail", "getattr(e.__cause__, 'pgerror')",
        "ascii(d.__cause__.diag)", "repr(error.__cause__)", "traceback.format_exc()",
        "sys.exc_info()", "vars(e)",
    ])  # fmt: skip


def test_no_integrity_error_in_backend_apps_is_classified_by_its_text() -> None:
    reads = {}
    for path, tree in sources().values():
        for name, body in handled_names(tree):
            if found := text_reads(name, body):
                reads[str(path.relative_to(APPS))] = found
    assert reads == {}


NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def own(body: list[ast.stmt]) -> list[ast.AST]:
    """Los nodos de un cuerpo sin entrar en un `def`, `lambda` o `class` anidado (el nodo anidado
    sí, sin su interior): un `raise` de otra función no relanza este error."""
    found: list[ast.AST] = []
    pending: list[ast.AST] = list(body)
    while pending:
        found.append(node := pending.pop())
        if not isinstance(node, NESTED):
            pending += ast.iter_child_nodes(node)
    return found


def rebinds(body: list[ast.stmt], name: str) -> bool:
    """El cuerpo vuelve a usar el nombre del error para otra cosa (`error = …`, `:=`, `for`,
    `with … as`, `except … as`, `import … as`, `del`, un `def` o `class` con ese nombre)."""
    for node in own(body):
        stored: str | None
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            stored = node.id
        elif isinstance(node, ast.alias):
            stored = node.asname or node.name
        else:
            stored = getattr(node, "name", None)
        if stored == name:
            return True
    return False


def ends(body: list[ast.stmt]) -> bool:
    """El cuerpo no llega a la sentencia siguiente: acaba en `raise` o `return`, o en un `if`
    cuyas dos ramas lo hacen."""
    last = body[-1]
    if isinstance(last, ast.If):
        return bool(last.orelse) and ends(last.body) and ends(last.orelse)
    return isinstance(last, (ast.Raise, ast.Return))


def dotted(where: str) -> str:
    """`accounts/bootstrap.py` → `apps.accounts.bootstrap`; `x/__init__.py` → `apps.x`."""
    parts = Path(where).with_suffix("").parts
    return ".".join(("apps", *(parts[:-1] if parts[-1] == "__init__" else parts)))


def imported(tree: ast.Module) -> dict[str, str]:
    """Cada nombre importado con su ruta: `from apps.m import f as g` da `g` → `apps.m.f`;
    `import apps.m as m`, `m` → `apps.m`. Un import relativo no se resuelve (no cuenta)."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level:
            found |= {a.asname or a.name: f"{node.module}.{a.name}" for a in node.names}
        if isinstance(node, ast.Import):
            found |= {a.asname or a.name: a.name for a in node.names}
    return found


def integrity_names(tree: ast.Module) -> tuple[str, ...]:
    """`IntegrityError` y sus alias en el módulo: `import … IntegrityError as IE` y `X = IE` (o
    una tupla que lo contiene) al nivel del módulo."""
    names = {"IntegrityError"}
    for node in ast.walk(tree):
        if isinstance(node, ast.alias) and node.asname:
            if node.name.split(".")[-1] == "IntegrityError":
                names.add(node.asname)
    for statement in tree.body:  # en orden: un alias puede venir de otro anterior
        if isinstance(statement, ast.Assign) and caught(statement.value, tuple(names)):
            names |= {t.id for t in statement.targets if isinstance(t, ast.Name)}
    return tuple(sorted(names))


def target(func: ast.expr, module: str, names: dict[str, str]) -> tuple[str, str]:
    """El (módulo, nombre) de lo que se llama: una función del módulo, una importada (`f` de
    `from apps.m import f`) o la de un módulo importado (`m.f`)."""
    owner, _, name = ast.unparse(func).rpartition(".")
    if owner:
        return names.get(owner, owner), name
    full = names.get(name, f"{module}.{name}")
    return full.rpartition(".")[0], full.rpartition(".")[2]


def catch_alls(trees: dict[str, ast.Module]) -> list[str]:
    """Los `except IntegrityError` (también `except*` y con alias) y los clasificadores (una
    función con un parámetro `IntegrityError` que devuelve un error) sin ningún relanzamiento: ni
    `raise` a secas, ni `raise <error>` (si el nombre sigue siendo el error), ni
    `raise <clasificador>(<error>)` (el clasificador de ese módulo, que se mira aparte), ni un
    `raise` justo después del `try` al que el manejador puede llegar (lo que se relanza fuera del
    `except`, sin el original). No cuenta un `raise` de un `def`, `lambda` o `class` anidado. Una
    pregunta (`-> bool`, `-> str | None`) no relanza nada: no cuenta. No ve si un `raise` bajo una
    condición es alcanzable."""

    def reraises(body: list[ast.stmt], name: str) -> bool:
        kept = not rebinds(body, name)
        raised = [n.exc for n in own(body) if isinstance(n, ast.Raise)]
        return any(e is None or (kept and isinstance(e, ast.Name) and e.id == name) for e in raised)

    kinds = {where: integrity_names(tree) for where, tree in trees.items()}
    classifiers: dict[tuple[str, str], set[str]] = {}
    bad, followed = [], set()
    for where, tree in trees.items():
        for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            for arg in (a for a in function.args.args if caught(a.annotation, kinds[where])):
                returns = ast.unparse(function.returns) if function.returns else ""
                if function in tree.body:  # solo una función del módulo se llama `m.f`
                    classifiers.setdefault((dotted(where), function.name), set()).add(returns)
                if returns not in ANSWERS and not reraises(function.body, arg.arg):
                    if f"{where}:{function.name}" not in TRANSLATES_ALL:
                        bad.append(f"{where}:{function.name}")
        for node in ast.walk(tree):
            for field in ("body", "orelse", "finalbody"):
                block = getattr(node, field, None)
                if isinstance(block, list):
                    pairs = zip(block, block[1:], strict=False)
                    followed |= {id(t) for t, n in pairs if isinstance(n, ast.Raise)}

    for where, tree in trees.items():
        names = imported(tree)

        def delegated(
            raised: ast.expr | None, name: str, where: str = where, names: dict[str, str] = names
        ) -> bool:
            if not (
                isinstance(raised, ast.Call)
                and any(isinstance(a, ast.Name) and a.id == name for a in raised.args)
            ):
                return False
            called = target(raised.func, dotted(where), names)
            return bool(classifiers.get(called, set()) - set(ANSWERS))

        tries = (n for n in ast.walk(tree) if isinstance(n, (ast.Try, ast.TryStar)))
        for node in tries:
            for handler in (h for h in node.handlers if caught(h.type, kinds[where])):
                name, body = handler.name, handler.body
                raised = [n.exc for n in own(body) if isinstance(n, ast.Raise)]
                if not name or not (
                    reraises(body, name) or (id(node) in followed and not ends(body))
                    or (not rebinds(body, name) and any(delegated(r, name) for r in raised))
                ):  # fmt: skip
                    bad.append(f"{where}:{handler.lineno}")
    return bad


def test_the_catch_all_guard_sees_a_handler_or_a_classifier_that_translates_everything() -> None:
    tree = ast.parse("""
try: pass
except IntegrityError:
    raise Taken from None
try: pass
except IntegrityError as error:
    raise _taken(error) from None
try: pass
except (ValueError, db.IntegrityError) as error:
    if violated(error) != "x_uq":
        raise
    raise Taken from None
def _taken(error: IntegrityError) -> Exception:
    return Taken() if violated(error) == "x_uq" else Other()
def _fine(error: IntegrityError) -> Exception:
    if violated(error) != "x_uq":
        raise error
    return Taken()
def _asks(error: IntegrityError) -> bool:
    return violated(error) == "x_uq"
try: pass
except IntegrityError as error:  # una pregunta no relanza: traduce todo igual
    if _asks(error):
        raise Taken from None
    raise Other from None
try: pass
except IntegrityError as error:
    raise Wrapped(_asks(error)) from None
def outside() -> None:  # se relanza fuera del `except`, solo con el nombre
    try:
        return write()
    except IntegrityError as error:
        if (name := violated(error)) == "x_uq":
            raise Taken from None
    raise hidden(name)
""")
    assert catch_alls({"m.py": tree}) == ["m.py:_taken", "m.py:3", "m.py:22", "m.py:27"]


# F7-13d22 (#1428): cada forma que la guarda dejaba pasar, con lo que ahora falla (`bad`, líneas o
# clasificadores esperados) y su gemela que relanza de verdad (`good`, debe pasar). Módulo `m.py`.
FORMS: dict[str, tuple[str, list[str], str]] = {
    "raise inalcanzable tras un manejador que siempre lanza": ("""
def a():
    try: write()
    except IntegrityError as error:
        raise Taken from None
    raise hidden("x")
def b():
    try: write()
    except IntegrityError as error:
        if violated(error) == "x_uq":
            raise Taken from None
        else:
            return None
    raise hidden("x")
""", ["m.py:4", "m.py:9"], """
def a():
    try: write()
    except IntegrityError as error:
        if violated(error) == "x_uq":
            raise Taken from None
    raise hidden("x")
def b():
    try: write()
    except IntegrityError as error:
        if violated(error) == "x_uq":
            raise Taken from None
        else:
            log("otra")
    raise hidden("x")
def c():
    try: write()
    except IntegrityError as error:
        if violated(error) == "x_uq":
            log("este")
        else:
            raise Other from None
    raise hidden("x")
"""),
    "raise en una función, lambda o clase anidada": ("""
try: pass
except IntegrityError as error:
    def later():
        raise error
    class Box:
        def again(self):
            raise
        raise error
    run(later, Box, lambda: error)
def _taken(error: IntegrityError) -> Exception:
    def inner():
        raise error
    return Taken()
try: pass
except IntegrityError as error:
    def later():
        raise _fine(error) from None
    run(later)
def _fine(error: IntegrityError) -> Exception:
    raise error
""", ["m.py:_taken", "m.py:3", "m.py:16"], """
try: pass
except IntegrityError as error:
    def later():
        return error
    raise
def _taken(error: IntegrityError) -> Exception:
    def inner():
        return error
    raise error
"""),
    "alias de IntegrityError": ("""
from django.db import IntegrityError as IE
Dup = IE
Both = (ValueError, Dup)
try: pass
except IE as error:
    raise Taken from None
try: pass
except Both as error:
    raise Taken from None
def _taken(error: IE) -> Exception:
    return Taken()
""", ["m.py:_taken", "m.py:6", "m.py:9"], """
from django.db import IntegrityError as IE
Dup = IE
Both = (ValueError, Dup)
try: pass
except IE as error:
    raise
try: pass
except Both as error:
    raise error
def _taken(error: IE) -> Exception:
    raise error
"""),
    "except*": ("""
try: pass
except* IntegrityError as group:
    raise Taken from None
""", ["m.py:3"], """
try: pass
except* IntegrityError as group:
    raise
"""),
    "reasignación del nombre del error": ("""
try: pass
except IntegrityError as error:
    error = Taken()
    raise error
try: pass
except IntegrityError as error:
    if (error := Taken()):
        raise _fine(error) from None
try: pass
except IntegrityError as error:
    for error in others():
        raise error
try: pass
except IntegrityError as error:
    try: retry()
    except ValueError as error:
        raise error
try: pass
except IntegrityError as error:
    from apps.errors import Taken as error
    raise error
def _swap(error: IntegrityError) -> Exception:
    with taken() as error:
        raise error
def _fine(error: IntegrityError) -> Exception:
    if violated(error) != "x_uq":
        raise error
    return Taken()
""", ["m.py:_swap", "m.py:3", "m.py:7", "m.py:11", "m.py:15", "m.py:20"], """
try: pass
except IntegrityError as error:
    other = Taken()
    raise error
try: pass
except IntegrityError as error:
    error = Taken()
    raise  # a secas relanza el error en curso, se llame como se llame
def _fine(error: IntegrityError) -> Exception:
    if violated(error) != "x_uq":
        raise error
    return Taken()
try: pass
except IntegrityError as error:
    raise _fine(error) from None
"""),
}  # fmt: skip


@pytest.mark.parametrize("form", FORMS)
def test_the_catch_all_guard_sees_each_form_it_used_to_let_through(form: str) -> None:
    bad, expected, good = FORMS[form]
    assert catch_alls({"m.py": ast.parse(bad)}) == expected
    assert catch_alls({"m.py": ast.parse(good)}) == []


def test_a_classifier_is_matched_by_its_module_and_its_name() -> None:
    """`raise _taken(error)` cuenta solo si ese `_taken` es el del módulo, o el que importa, y
    devuelve un error: el `_taken` de otro módulo con el mismo nombre no le sirve."""
    real = ast.parse("""
def _taken(error: IntegrityError) -> Exception:
    if violated(error) != "x_uq":
        raise error
    return Taken()
""")
    asks = ast.parse("def _taken(error: IntegrityError) -> bool:\n    return True\n")
    method = ast.parse("""
class R:
    def _taken(self, error: IntegrityError) -> Exception:
        raise error
""")
    bad = ast.parse("""
from apps.q import _taken as _q
from apps import q, r
try: pass
except IntegrityError as error:
    raise _taken(error) from None
try: pass
except IntegrityError as error:
    raise _q(error) from None
try: pass
except IntegrityError as error:
    raise q._taken(error) from None
try: pass
except IntegrityError as error:
    raise self._taken(error) from None
try: pass
except IntegrityError as error:
    raise r._taken(error) from None
""")
    good = ast.parse("""
from apps.m import _taken
from apps import m
import apps.m as mm
try: pass
except IntegrityError as error:
    raise _taken(error) from None
try: pass
except IntegrityError as error:
    raise m._taken(error) from None
try: pass
except IntegrityError as error:
    raise mm._taken(error) from None
""")
    trees = {"m.py": real, "q.py": asks, "r.py": method, "n/__init__.py": bad, "n/good.py": good}
    assert catch_alls(trees) == [f"n/__init__.py:{line}" for line in (5, 8, 11, 14, 17)]
    assert (dotted("n/__init__.py"), dotted("n/good.py")) == ("apps.n", "apps.n.good")


def test_no_integrity_error_in_backend_apps_is_translated_whatever_its_constraint() -> None:
    """F7-13d21: cada manejador relanza lo que no reconoce o delega en un clasificador que lo
    relanza. La única excepción, a propósito, está en `TRANSLATES_ALL`."""
    trees = {str(path.relative_to(APPS)): tree for path, tree in sources().values()}
    assert catch_alls(trees) == []
