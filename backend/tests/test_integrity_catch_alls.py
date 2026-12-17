"""F7-13d21 (#1423): ningún manejador convierte cualquier `IntegrityError` en un único error de
dominio. Cada uno da la respuesta de siempre a la restricción que quiere decir, con el nombre que
PostgreSQL da a `crm_app` (comprobado con escrituras reales), y relanza todo lo demás."""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.accounts import models as accounts
from apps.accounts.bootstrap import member_account, owner_account
from apps.accounts.models import EMAIL_TAKEN, User
from apps.accounts.services import AccountExists, invited_account
from apps.conversations.models import ChannelAccount
from apps.inventory import stock
from apps.organizations import bootstrap, teams
from apps.organizations.models import Organization, OrganizationMembership
from apps.organizations.services import AlreadyMember, InvitationRef, accept_invitation
from apps.pricing import costs, prices
from apps.pricing.models import COST_OVERLAP, OVERLAP
from core.db.constraints import violated
from core.tenancy.context import TenantContext
from core.tenancy.scope import tenant_scope
from tests import test_authorization
from tests.factories import make_user
from tests.test_integrity_classification import fake, lying
from tests.test_inventory_stock import cell, wanted
from tests.test_memberships import ctx, join
from tests.test_prices import pair, variant

world = test_authorization.world
pytestmark = pytest.mark.usefixtures("tenant_db")
EMAIL, STRONG = "carla@example.com", "una-clave-larga-y-rara-2026"
SLUG = "organizations_slug_key"


def refusing(error: IntegrityError) -> Callable[..., None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise error

    return refuse


def others(name: str) -> tuple[IntegrityError, ...]:
    """Lo que se relanza: el texto dice el nombre y PostgreSQL otro, sin nombre, o uno que lo
    contiene."""
    return lying(name), fake(None, name), fake(name + "_x")


def clash(write: Callable[[], Any]) -> str | None:
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        write()
    return violated(caught.value)


def test_each_name_is_the_one_postgresql_reports_to_crm_app(orgs: dict[str, UUID]) -> None:
    """El `UNIQUE` de una columna lo nombró PostgreSQL (`…_key`), y una `UniqueConstraint` con
    condición es un índice: se reporta su nombre. Escrituras reales, como `crm_app`."""
    user = make_user(email=EMAIL)
    assert clash(lambda: User.objects.create_user(email=EMAIL, password=STRONG)) == EMAIL_TAKEN
    with tenant_scope(TenantContext(uuid4(), "command")):
        taken = Organization(id=uuid4(), slug="org-a", name="Otra")
        assert clash(lambda: taken.save(force_insert=True)) == SLUG
    with tenant_scope(TenantContext(orgs["A"], "command")):
        again = Organization(id=orgs["A"], slug="nueva", name="Otra")
        assert clash(lambda: again.save(force_insert=True)) == "organizations_pkey"
    assert bootstrap.TAKEN == {SLUG, "organizations_pkey"}
    join(orgs["A"], user)
    with tenant_scope(ctx(orgs["A"])):
        member = OrganizationMembership.objects.create
        assert clash(lambda: member(user=user)) == "organization_memberships_org_user_uq"
        sandbox = {"platform": "SANDBOX", "name": "Sandbox", "external_account_id": "sandbox-x"}
        ChannelAccount.objects.create(**sandbox)
        made = ChannelAccount.objects.create
        assert clash(lambda: made(**sandbox)) == "channel_accounts_external_uq"


def test_a_new_organization_is_slug_taken_only_for_its_slug_or_its_id(
    orgs: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = make_user()

    def create(organization_id: UUID, slug: str) -> Any:
        with tenant_scope(TenantContext(organization_id, "command")) as tenant:
            return bootstrap.create_organization(
                tenant, slug=slug, name="Nueva", owner_user_id=owner.pk
            )

    for organization_id, slug, name in (
        (uuid4(), "org-a", SLUG),
        (orgs["A"], "nueva", "organizations_pkey"),
    ):
        with pytest.raises(bootstrap.SlugTaken) as taken:
            create(organization_id, slug)
        assert violated(taken.value.__cause__) == name  # type: ignore[arg-type]
    for error in others("organizations_pkey"):
        monkeypatch.setattr(Organization, "save", refusing(error))
        with pytest.raises(IntegrityError) as caught:
            create(uuid4(), "nueva")
        assert caught.value is error


def invited(email: str) -> Any:
    return invited_account(
        email, session_user_id=None, password=STRONG, first_name="Carla", last_name=""
    )


ACCOUNTS: dict[str, tuple[str, Callable[[str], Any], type[Exception], str | None]] = {
    "owner_account": (
        "bootstrap",
        lambda e: owner_account(e, STRONG),
        ValidationError,
        "ya existe",
    ),
    "member_account": (
        "bootstrap",
        lambda e: member_account(e, STRONG),
        ValidationError,
        "a la vez",
    ),
    "invited_account": ("services", invited, AccountExists, None),
}


@pytest.mark.parametrize("site", ACCOUNTS)
def test_a_new_account_is_taken_only_by_its_email_and_another_rule_says_no_row(
    monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    """`users` no tiene RLS: el `DETAIL` de otra restricción trae la fila (el correo, el hash).
    Se relanza fuera del `except` un `IntegrityError` con solo el nombre de la restricción: sin
    causa ni contexto."""
    module, create, expected, says = ACCOUNTS[site]

    def meanwhile(*args: Any, **kwargs: Any) -> None:
        make_user(email=EMAIL)  # otra alta, después de la comprobación

    with monkeypatch.context() as patch:
        patch.setattr(f"apps.accounts.{module}.validate_password", meanwhile)
        with pytest.raises(expected, match=says) as taken:
            create(EMAIL)
    assert violated(taken.value.__context__) == EMAIL_TAKEN  # type: ignore[arg-type]
    other = "luis@example.com"
    with monkeypatch.context() as patch:
        patch.setattr(accounts, "canonical_email", str.upper)  # la base lo rechaza: `…_lowercase`
        with pytest.raises(IntegrityError) as raw, transaction.atomic():
            User.objects.create_user(email=other, password=STRONG)
        assert other.upper() in str(raw.value)  # lo que no debe salir: la fila, como `crm_app`
        with pytest.raises(IntegrityError) as caught:
            create(other)
    assert str(caught.value) == "users: rechazado por users_email_lowercase"
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)
    for error in others(EMAIL_TAKEN):
        with monkeypatch.context() as patch:
            patch.setattr(User, "save", refusing(error))
            with pytest.raises(IntegrityError) as caught:
                create(other)
        assert str(caught.value) == f"users: rechazado por {violated(error)}"
        assert caught.value.__context__ is None
    assert not User.objects.filter(email__in=[other, other.upper()]).exists()


def test_accepting_an_invitation_is_already_member_only_for_the_membership_key(
    orgs: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = make_user()
    join(orgs["A"], user)
    invitation = InvitationRef(uuid4(), user.email, [], "PENDING", None, uuid4(), None)  # type: ignore[arg-type]

    def accept() -> Any:
        with tenant_scope(ctx(orgs["A"])) as tenant:
            return accept_invitation(tenant, invitation, user.pk, False)

    with pytest.raises(AlreadyMember) as taken:
        accept()
    assert violated(taken.value.__context__) == "organization_memberships_org_user_uq"  # type: ignore[arg-type]
    for error in others("organization_memberships_org_user_uq"):
        monkeypatch.setattr(OrganizationMembership, "save", refusing(error))
        with pytest.raises(IntegrityError) as caught:
            accept()
        assert caught.value is error


# Los sitios que ya leían el nombre (F7-13d16) sin prueba de que otra restricción se relance. Lo que
# está dentro del `try` falla al auditar: (módulo, restricción reconocida, su respuesta).
SITES: dict[str, tuple[Any, str, type[Exception]]] = {
    "teams": (teams, "teams_org_slug_uq", teams.TeamSlugTaken),
    "prices": (prices, OVERLAP, prices.PriceConflict),
    "costs": (costs, COST_OVERLAP, costs.CostConflict),
    # va a buscar el movimiento de la misma clave, que aquí no hay: su `assert` lo delata
    "stock": (stock, stock.KEY_TAKEN, AssertionError),
}


def write(site: str, world: Any) -> Callable[[Any], Any]:
    if site == "teams":
        return lambda tenant: teams.create_team(tenant, slug="ventas", name="Ventas")
    if site == "prices":
        sku, listed = pair(world)
        return lambda tenant: prices.set_price(
            tenant, variant_id=sku, price_list_id=listed, amount="10", reason="Ajuste de lista"
        )
    if site == "costs":
        sku = variant(world.a)
        return lambda tenant: costs.set_cost(tenant, variant_id=sku, amount="10", reason="Compra")
    here = cell(world.a)
    return lambda tenant: stock.move(tenant, wanted(here, "RECEIPT", 5))


@pytest.mark.parametrize("site", SITES)
def test_a_site_answers_its_constraint_and_reraises_another_untouched(
    world: Any, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    module, name, expected = SITES[site]
    run = write(site, world)
    for error in (fake(name), *others(name)):
        monkeypatch.setattr(module, "record", refusing(error))
        with tenant_scope(ctx(world.a, world.ana)) as tenant, pytest.raises(Exception) as caught:
            run(tenant)
        if violated(error) == name:
            assert type(caught.value) is expected
        else:
            assert caught.value is error


def test_a_cost_is_rejected_only_by_a_rule_of_its_own_row(
    world: Any, migrator: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`CostRejected` sigue siendo la respuesta a cada CHECK y FK de `variant_costs`; una
    restricción nueva de la tabla obliga a decidir aquí. La de otra tabla se relanza."""
    rules = migrator.execute(
        "SELECT conname FROM pg_constraint "
        "WHERE conrelid = 'variant_costs'::regclass AND contype IN ('c', 'f')"
    ).fetchall()
    assert costs.REJECTED == {name for (name,) in rules}
    run = write("costs", world)
    for name in sorted(costs.REJECTED):
        monkeypatch.setattr(costs, "record", refusing(fake(name)))
        with tenant_scope(ctx(world.a, world.ana)) as tenant, pytest.raises(costs.CostRejected):
            run(tenant)
    audit = fake("audit_logs_action_ck")
    monkeypatch.setattr(costs, "record", refusing(audit))
    with tenant_scope(ctx(world.a, world.ana)) as tenant, pytest.raises(IntegrityError) as caught:
        run(tenant)
    assert caught.value is audit
