"""Comandos de equipos (F2-53, F2-54, F2-58 y F2-59, E01-09): crear uno, cambiar sus datos, y
poner en él a un miembro o quitarlo.

Como los de sucursales, no comprueban permisos (`organizations` no importa `access`) y por eso
no son API pública: los importan la API del módulo, que declara `teams.manage`, y
`apps.members`, que antes comprueba lo que cubre el actor (D-F2-13; contrato de
import-linter). Validan lo que guardan, también para quien no llega por HTTP, y auditan cada
cambio.
"""

import re
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.audit.services import Entity, record
from apps.organizations.models import OrganizationMembership, Team, TeamMember
from core.db.constraints import violated
from core.tenancy.context import TenantContext
from core.tenancy.scope import require_scope
from core.text import line, name

SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")  # la misma forma que impone la tabla
SLUG_MAX, NAME_MAX, DESCRIPTION_MAX = 50, 100, 255


class TeamSlugTaken(Exception):
    """Ya hay un equipo con ese `slug` en la organización."""


class OwnTeamMembership(Exception):
    """El actor intenta cambiar su propia pertenencia a un equipo."""


def team_slug(value: str) -> str:
    """El `slug` como se guarda: en minúsculas. Solo ASCII: `lower()` convertiría otras letras
    en letras ASCII (el signo kelvin en «k») y dos `slug` distintos acabarían iguales."""
    slug = value.strip().lower() if value.isascii() else ""
    if not (len(slug) <= SLUG_MAX and SLUG.fullmatch(slug)):
        raise ValueError(f"letras sin acento, cifras y guiones entre ellas, hasta {SLUG_MAX}")
    return slug


def team_strategy(value: str) -> str:
    if value not in Team.Strategy.values:
        raise ValueError("estrategia de asignación desconocida")
    return value


def team_role(value: str) -> str:
    if value not in TeamMember.Role.values:
        raise ValueError("papel desconocido")
    return value


CLEAN: dict[str, Callable[[str], str]] = {
    "slug": team_slug,
    "name": partial(name, limit=NAME_MAX),
    "description": partial(line, limit=DESCRIPTION_MAX),
    "assignment_strategy": team_strategy,
    "team_role": team_role,
}
MEMBER = frozenset({"team_role", "is_active"})  # lo que se elige de un integrante
CREATE = frozenset(CLEAN) - MEMBER
UPDATE = CREATE - {"slug"} | {"is_active"}  # el `slug` no cambia: es la clave del equipo


def cleaned(fields: dict[str, Any], allowed: frozenset[str] = CREATE) -> dict[str, Any]:
    """Cada campo como se guarda. `ValueError` con el nombre del primero que no sirve."""
    if unknown := set(fields) - allowed:
        raise ValueError(f"campos no admitidos: {sorted(unknown)}")
    result: dict[str, Any] = {}
    for field, value in fields.items():
        try:
            if field == "is_active":
                if not isinstance(value, bool):
                    raise ValueError("tiene que ser verdadero o falso")
                result[field] = value
                continue
            if not isinstance(value, str):
                raise ValueError("tiene que ser texto")
            result[field] = CLEAN[field](value)
        except ValueError as error:
            raise ValueError(f"{field}: {error}") from None
    return result


def create_team(ctx: TenantContext, **fields: Any) -> Team:
    """Crea un equipo activo en la organización de `ctx` y lo audita. `slug` y `name` son
    obligatorios. Lanza `TeamSlugTaken` si el `slug` ya existe, sin escribir nada."""
    alias = require_scope(ctx)
    if missing := {"slug", "name"} - set(fields):
        raise ValueError(f"campos obligatorios: {sorted(missing)}")
    values = {"assignment_strategy": str(Team.Strategy.MANUAL), **cleaned(fields)}
    try:
        with transaction.atomic(using=alias):  # savepoint: el equipo y su auditoría, o nada
            team: Team = Team.objects.using(alias).create(**values)
            changes = {field: [None, value] for field, value in values.items() if value != ""}
            record(ctx, "team.created", Entity("team", team.pk, team.slug), changes)
    except IntegrityError as error:
        if violated(error) != "teams_org_slug_uq":
            raise
        raise TeamSlugTaken(values["slug"]) from None
    return team


def update_team(ctx: TenantContext, *, team_id: UUID, **fields: Any) -> Team:
    """Cambia lo que se envía de un equipo de la organización de `ctx` y lo audita con el antes
    y el después. Si nada cambia, no escribe ni audita. Un equipo de otra organización no
    existe: `DoesNotExist`."""
    alias = require_scope(ctx)
    values = cleaned(fields, UPDATE)
    with transaction.atomic(using=alias):  # savepoint: el cambio y su auditoría, o nada
        rows = Team.objects.using(alias).select_for_update(no_key=True)
        team: Team = rows.get(pk=team_id)
        changes = {
            field: [getattr(team, field), value]
            for field, value in values.items()
            if getattr(team, field) != value
        }
        if changes:
            for field, (_, value) in changes.items():
                setattr(team, field, value)
            team.save(using=alias, update_fields=[*changes, "updated_at"])
            record(ctx, "team.updated", Entity("team", team.pk, team.slug), changes)
    return team


def _other(ctx: TenantContext, alias: str, membership_id: UUID) -> OrganizationMembership:
    """La membresía, con su usuario cargado, si no es la de quien actúa (`OwnTeamMembership`)."""
    people = OrganizationMembership.objects.using(alias).select_related("user")
    membership: OrganizationMembership = people.get(pk=membership_id)
    # «Uno mismo» es quien actúa, llegue como usuario de la sesión o como actor de una tarea.
    actor = {UUID(str(who)) for who in (ctx.user_id, ctx.actor_id) if who is not None}
    if membership.user_id in actor:  # antes de mirar el equipo, como con los roles
        raise OwnTeamMembership
    return membership


def _locked(alias: str, team_id: UUID) -> Team:
    """El equipo, con su fila bloqueada: pone en cola a quien escribe sus integrantes, y cada
    uno parte de lo que dejó el anterior. Que un par no se repita lo impone la tabla."""
    team: Team = Team.objects.using(alias).select_for_update(no_key=True).get(pk=team_id)
    return team


def put_team_member(
    ctx: TenantContext, *, team_id: UUID, membership_id: UUID, **fields: Any
) -> tuple[TeamMember, bool]:
    """Deja a una membresía de la organización de `ctx` en un equipo y lo audita: la incorpora
    (`MEMBER` y activa si no se dice otra cosa) o, si ya estaba, cambia lo que se envía.
    Devuelve el integrante, con su membresía y su usuario cargados, y si es nuevo. Si nada
    cambia, no escribe ni audita. Un equipo o una membresía de otra organización no existen:
    `DoesNotExist`. Nadie cambia su propia pertenencia (`OwnTeamMembership`): entrar en un
    equipo amplía lo que deja ver una concesión con alcance `TEAM`."""
    alias = require_scope(ctx)
    values = cleaned(fields, MEMBER)
    with transaction.atomic(using=alias):  # savepoint: el cambio y su auditoría, o nada
        membership = _other(ctx, alias, membership_id)
        team = _locked(alias, team_id)
        rows = TeamMember.objects.using(alias)
        member = rows.filter(team=team, membership=membership).first()
        if new := member is None:
            values = {"team_role": str(TeamMember.Role.MEMBER), "is_active": True, **values}
            member = TeamMember(team=team, membership=membership)
        changes = {
            field: [None if new else getattr(member, field), value]
            for field, value in values.items()
            if new or getattr(member, field) != value
        }
        if changes:
            for field, (_, value) in changes.items():
                setattr(member, field, value)
            member.save(using=alias, update_fields=None if new else [*changes, "updated_at"])
            action = "team.member_added" if new else "team.member_updated"
            entity = Entity("team", team.pk, team.slug)
            record(ctx, action, entity, changes, {"membership_id": str(membership.pk)})
    member.membership = membership
    return member, new


def remove_team_member(ctx: TenantContext, *, team_id: UUID, membership_id: UUID) -> None:
    """Quita a una membresía de un equipo de la organización de `ctx` y lo audita con lo que
    tenía. Si el equipo o la membresía no son de la organización, o la membresía no está en el
    equipo (también al repetir la llamada), `DoesNotExist`. Nadie se quita a sí mismo
    (`OwnTeamMembership`), igual que nadie se incorpora."""
    alias = require_scope(ctx)
    with transaction.atomic(using=alias):  # savepoint: el borrado y su auditoría, o nada
        membership = _other(ctx, alias, membership_id)
        team = _locked(alias, team_id)
        member: TeamMember = TeamMember.objects.using(alias).get(team=team, membership=membership)
        changes = {"team_role": [member.team_role, None], "is_active": [member.is_active, None]}
        member.delete(using=alias)
        entity = Entity("team", team.pk, team.slug)
        record(ctx, "team.member_removed", entity, changes, {"membership_id": str(membership.pk)})
