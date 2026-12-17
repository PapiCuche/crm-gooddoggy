"""Frontera de alta de `accounts` (F2-06): la cuenta del Owner inicial de una organización.

Solo la importa `apps.provisioning` (contrato de import-linter). El alta de usuarios por
invitación llega con E01-06; la de un operador, con `member_account` (F2-127).
"""

from uuid import UUID

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.accounts.models import EMAIL_TAKEN, User, hidden
from core.db.constraints import violated


def owner_account(email: str, password: str | None) -> tuple[UUID, bool]:
    """La cuenta global del Owner, como `(id, creada)`. `email` ya es canónico.

    Sin contraseña: una cuenta que ya existe, activa y capaz de iniciar sesión. Con contraseña:
    una cuenta nueva; la de una cuenta existente nunca se cambia.
    """
    existing = User.objects.filter(email=email).first()
    if password is None:
        if existing is None:
            raise ValidationError("El usuario no existe: necesita contraseña", code="required")
        if not existing.is_active:
            raise ValidationError("El usuario está desactivado", code="inactive")
        if not existing.has_usable_password():
            raise ValidationError("El usuario no tiene contraseña utilizable", code="unusable")
        return existing.pk, False
    exists = ValidationError("El usuario ya existe: se indica como cuenta existente", code="exists")
    if existing is not None:
        raise exists
    validate_password(password, User(email=email))
    try:
        with transaction.atomic():  # savepoint: otra alta pudo crear la misma cuenta a la vez
            return User.objects.create_user(email=email, password=password).pk, True
    except IntegrityError as error:
        if (name := violated(error)) == EMAIL_TAKEN:
            raise exists from None
    raise hidden(name)  # fuera del `except`: sin la fila de `users`


def test_account(email: str, password: str | None) -> tuple[UUID, bool]:
    """Una cuenta de prueba, como `(id, creada)` (ADR-026 §3): la que ya existe, con su
    contraseña, o una nueva con `password`. `email` ya es canónico. Sin contraseña y sin cuenta,
    `ValidationError`; una cuenta desactivada no se reactiva.
    """
    if User.objects.filter(email=email).exists():
        return owner_account(email, None)
    return owner_account(email, password)


def member_account(email: str, password: str | None) -> tuple[UUID, bool]:
    """La cuenta de un miembro que añade un operador (`add_member`, F2-127), como `(id, creada)`.
    `email` ya es canónico.

    Si existe se usa tal cual, con su contraseña, si está activa y no es de personal de
    plataforma (ADR-001: no es miembro de las organizaciones). Si no, se crea con `password`, que
    la escribió el operador: la cuenta no abre sesión hasta elegir la suya (ADR-021).
    """
    existing = User.objects.filter(email=email).first()
    if existing is not None:
        if not existing.is_active:
            raise ValidationError("El usuario está desactivado", code="inactive")
        if existing.is_platform_staff:
            raise ValidationError("Es una cuenta de personal de plataforma", code="staff")
        return existing.pk, False
    if password is None:
        raise ValidationError("El usuario no existe: necesita contraseña", code="required")
    validate_password(password, User(email=email))
    try:
        with transaction.atomic():  # savepoint: otra alta pudo crear la misma cuenta a la vez
            user = User.objects.create_user(
                email=email, password=password, password_change_required=True
            )
        return user.pk, True
    except IntegrityError as error:
        if (name := violated(error)) == EMAIL_TAKEN:
            raise ValidationError("El usuario se creó a la vez: repite el comando") from None
    raise hidden(name)  # fuera del `except`: sin la fila de `users`


def account_exists(email: str) -> bool:
    return User.objects.filter(email=email).exists()


def check_password_for(password: str, emails: list[str]) -> None:
    """La contraseña de unas cuentas de prueba nuevas debe valer para todas: la política se
    comprueba con cada correo (la similitud con el correo cambia de una a otra) antes de crear
    ninguna. `ValidationError` dice con qué correo falla."""
    problems: list[str] = []
    for email in emails:
        try:
            validate_password(password, User(email=email))
        except ValidationError as error:
            problems.extend(f"{email}: {message}" for message in error.messages)
    if problems:
        raise ValidationError(problems)


def active_account_id(email: str) -> UUID | None:
    """La cuenta activa con ese correo canónico y una contraseña utilizable, o `None` (la lista de
    accesos de prueba, ADR-026 §5)."""
    user = User.objects.filter(email=email, is_active=True).first()
    return user.pk if user is not None and user.has_usable_password() else None
