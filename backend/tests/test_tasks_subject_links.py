"""F11-08b (#1184): la conversación y la cotización de una tarea (`conversation_id`, `quote_id`)
en la lista y el detalle de `…/tasks/`. El id sale solo si `conversations.view` o `quotes.view`
de quien consulta, con su propio alcance, cubre el sujeto; si no, `null`, igual que una tarea sin
vínculo (no dice que exista). El número de consultas no crece con la página. Middleware, sesión,
motor de autorización y PostgreSQL con el rol `crm_app`."""

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.access.models import MembershipRole
from apps.tasks.models import Task
from core.tenancy.scope import tenant_scope
from tests import test_conversation_scopes as scopes
from tests.factories import make_user
from tests.test_authorization import give
from tests.test_memberships import ctx, join
from tests.test_quotes_read_api import make_quote
from tests.test_self_context import signed
from tests.test_team_writes import send

crm, inbox, real_stack = scopes.crm, scopes.inbox, scopes.real_stack
__all__ = ["crm", "inbox", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
TASKS = "/api/v1/o/org-a/tasks/"


@pytest.fixture
def linked(inbox: SimpleNamespace) -> SimpleNamespace:
    """Tareas automáticas de vera (Vendedora, `OWN`) enlazadas a su conversación, a la de ana, a
    su cotización y a la de ana, y una manual sin vínculo."""
    quotes = {
        "vera": make_quote(inbox.a, inbox.vera, inbox.ids["owned"]),
        "ana": make_quote(inbox.a, inbox.ana, inbox.ids["plain"]),
    }

    def task(title: str, **link: Any) -> UUID:
        source = "AUTOMATION" if link else "MANUAL"
        with tenant_scope(ctx(inbox.a)):
            made = Task.objects.create(
                title=title, assigned_user_id=inbox.vera.pk, source=source, **link
            )
            return made.pk  # type: ignore[no-any-return]

    tasks = {
        "chat": task("Suya", conversation_id=inbox.convs["vera"]),
        "other_chat": task("De ana", conversation_id=inbox.convs["ana"]),
        "quote": task("Su cotización", quote_id=quotes["vera"]),
        "other_quote": task("Cotización de ana", quote_id=quotes["ana"]),
        "manual": task("Manual"),
    }
    return SimpleNamespace(**vars(inbox), quotes=quotes, tasks=tasks)


def links(who: Any) -> dict[UUID, tuple[str | None, str | None]]:
    response = signed(who).get(TASKS)
    assert response.status_code == 200, response.content
    return {
        UUID(r["id"]): (r["conversation_id"], r["quote_id"]) for r in response.json()["results"]
    }


def test_a_subject_out_of_the_viewers_own_scope_is_null_like_no_link(
    linked: SimpleNamespace,
) -> None:
    """vera ve sus cinco tareas (`tasks.view` OWN), pero solo el id de su conversación y de su
    cotización: las de ana salen `null`, como la manual."""
    t, convs, quotes = linked.tasks, linked.convs, linked.quotes
    assert links(linked.vera) == {
        t["chat"]: (str(convs["vera"]), None),
        t["other_chat"]: (None, None),
        t["quote"]: (None, str(quotes["vera"])),
        t["other_quote"]: (None, None),
        t["manual"]: (None, None),
    }
    team = links(linked.sam)  # Supervisor, `TEAM`: ve las tareas de vera, su compañera
    assert team == {  # la cotización de vera por equipo; su conversación es solo suya (sin equipo)
        t["chat"]: (None, None), t["other_chat"]: (None, None),
        t["quote"]: (None, str(quotes["vera"])), t["other_quote"]: (None, None),
        t["manual"]: (None, None),
    }  # fmt: skip
    owner = links(linked.ana)  # la Owner ve todas, con su alcance de organización
    assert owner[t["other_chat"]] == (str(convs["ana"]), None)
    assert owner[t["other_quote"]] == (None, str(quotes["ana"]))


def test_without_the_view_permissions_every_link_is_null(linked: SimpleNamespace) -> None:
    """Solo `tasks.view`: las tareas se ven y ningún sujeto. `quotes.update` no es ver."""
    with tenant_scope(ctx(linked.a)):
        seller = MembershipRole.objects.filter(membership_id=linked.m["vera"], role__code="seller")
        assert seller.delete()[0] == 1
    give(linked.a, linked.m["vera"], {"tasks.view": "OWN", "quotes.update": "OWN"})
    assert set(links(linked.vera).values()) == {(None, None)}
    reader = make_user(email="rita@example.com")  # conversaciones de toda la organización
    give(linked.a, join(linked.a, reader).pk,
         {"tasks.view": "ORGANIZATION", "conversations.view": "ORGANIZATION"})  # fmt: skip
    found = links(reader)
    assert found[linked.tasks["other_chat"]] == (str(linked.convs["ana"]), None)
    assert found[linked.tasks["quote"]] == (None, None)  # sin `quotes.view`


def test_the_detail_and_a_write_reply_carry_the_same_links(linked: SimpleNamespace) -> None:
    vera = signed(linked.vera)
    listed = {r["id"]: r for r in vera.get(TASKS).json()["results"]}
    for pk in linked.tasks.values():
        assert vera.get(f"{TASKS}{pk}/").json() == listed[str(pk)]
    chat = linked.tasks["other_chat"]
    done = send(vera, "post", f"{TASKS}{chat}/complete/", {"version": 1})
    assert done.status_code == 200, done.content
    assert (done.json()["conversation_id"], done.json()["source"]) == (None, "AUTOMATION")


def test_a_page_of_linked_tasks_costs_the_same_queries_whatever_its_size(
    linked: SimpleNamespace,
) -> None:
    ana = signed(linked.ana)
    with CaptureQueriesContext(connection) as few:
        assert len(ana.get(TASKS).json()["results"]) == 5
    with tenant_scope(ctx(linked.a)):
        for n in range(40):
            Task.objects.create(
                title=f"T{n}", assigned_user_id=linked.ana.pk, source="AUTOMATION",
                conversation_id=linked.convs["team"], quote_id=linked.quotes["ana"],
            )  # fmt: skip
    with CaptureQueriesContext(connection) as page:
        rows = ana.get(TASKS).json()["results"]
    assert len(rows) == 45 and len(page.captured_queries) == len(few.captured_queries)
    assert {(r["conversation_id"], r["quote_id"]) for r in rows if r["title"] == "T0"} == {
        (str(linked.convs["team"]), str(linked.quotes["ana"]))
    }


def test_another_organization_never_sees_the_links(linked: SimpleNamespace) -> None:
    """luis (B) con todo en B ve el vínculo de la tarea de B y ningún id de A."""
    with tenant_scope(ctx(linked.b)):
        Task.objects.create(title="De B", assigned_user_id=linked.luis.pk, source="AUTOMATION",
                            conversation_id=linked.convs["b"])  # fmt: skip
    give(linked.b, linked.m_luis, {"tasks.view": "ORGANIZATION",
         "conversations.view": "ORGANIZATION", "quotes.view": "ORGANIZATION"})  # fmt: skip
    other = TASKS.replace("org-a", "org-b")
    response = signed(linked.luis).get(other)
    [row] = response.json()["results"]
    assert row["conversation_id"] == str(linked.convs["b"])
    ours = [pk for name, pk in linked.convs.items() if name != "b"] + list(linked.quotes.values())
    assert not [pk for pk in ours if str(pk) in response.content.decode()]
    assert Client().get(other).status_code == 401
