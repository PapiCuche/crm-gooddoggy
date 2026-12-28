"""BD de test (ADR-002 §1.1, tenancy-context §8).

- Las migraciones se aplican como `crm_migrator` (DATABASE_MIGRATOR_URL).
- Los tests se ejecutan como el rol de DATABASE_URL, que debe ser `crm_app`: si es
  superusuario o tiene BYPASSRLS, la sesión se aborta (si no, RLS no se estaría probando).
- No se crea una BD `test_*` (crm_app no tiene CREATEDB): se usa la BD configurada.
"""

import hashlib
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.conf import settings
from django.contrib.auth.hashers import Argon2PasswordHasher
from django.core.management import call_command
from django.db import connection
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from pytest_django import DjangoDbBlocker

from config.env import database

# CI-PERF-01: sigue siendo Argon2id (PASSWORD_HASHERS no cambia y test_accounts lo comprueba), pero
# con el coste mínimo de argon2-cffi: con el de producción (100 MiB, p=8) cada `create_user` de la
# suite costaba ~60-90 ms de CPU. Los hashes existentes se verifican con los parámetros que llevan.
Argon2PasswordHasher.time_cost = 1
Argon2PasswordHasher.memory_cost = 8
Argon2PasswordHasher.parallelism = 1

TENANT_TABLES: tuple[str, ...] = ("tenancy_app_widgetpart", "tenancy_app_widget", "org_sequences")
TENANT_TABLES += ("outbox_events", "audit_logs")  # F1-06
TENANT_TABLES += ("files",)  # F1-08
TENANT_TABLES += ("organization_memberships",)  # F2-02
# F2-04: delante, porque referencian a las membresías y la limpieza borra en este orden.
TENANT_TABLES = ("membership_roles", "role_permissions", "roles", *TENANT_TABLES)
TENANT_TABLES += ("branches",)  # F2-43
# F2-52: delante, porque referencia a los equipos y a las membresías.
TENANT_TABLES = ("team_members", *TENANT_TABLES, "teams")  # F2-50, F2-52
TENANT_TABLES = ("user_invitations", *TENANT_TABLES)  # F2-79: delante, referencia a membresías
# F3-01; F3-37: delante de las membresías, a las que referencia quien la borró
TENANT_TABLES = ("brands", *TENANT_TABLES)
TENANT_TABLES = ("categories", *TENANT_TABLES)  # F3-04
TENANT_TABLES = ("product_variants", "products", *TENANT_TABLES)  # F3-06: delante de marcas
TENANT_TABLES = ("warehouses", *TENANT_TABLES)  # F3-08: delante de las sucursales
TENANT_TABLES = ("inventory_movements", "inventory_levels", *TENANT_TABLES)  # F3-09
TENANT_TABLES = ("inventory_reservations", *TENANT_TABLES)  # F3-33: a variantes y membresías
TENANT_TABLES = ("data_import_rows", "data_imports", *TENANT_TABLES)  # F3-20: a las membresías
# F4-01: delante, porque referencia a las membresías y a las sucursales.
TENANT_TABLES = ("contacts", *TENANT_TABLES)
TENANT_TABLES = ("notes", *TENANT_TABLES)  # F4-09: delante, referencia a los contactos
TENANT_TABLES = ("contact_consent_events", "contact_consents", *TENANT_TABLES)  # F7-08
TENANT_TABLES = ("consent_keywords", *TENANT_TABLES)  # F7-08b: referencia a las membresías
TENANT_TABLES = ("price_lists", *TENANT_TABLES)  # F3-40: delante, referencia a las membresías
TENANT_TABLES = ("tags", *TENANT_TABLES)  # F4-11
TENANT_TABLES = ("contact_tags", *TENANT_TABLES)  # F4-11b: a contactos, etiquetas y membresías
TENANT_TABLES = ("product_prices", *TENANT_TABLES)  # F3-42: delante de las listas y variantes
TENANT_TABLES = ("variant_costs", *TENANT_TABLES)  # F3-46: delante de las variantes
TENANT_TABLES = ("promotion_items", "promotion_price_lists", "promotions", *TENANT_TABLES)  # F3-48
TENANT_TABLES = ("price_change_batch_items", "price_change_batches", *TENANT_TABLES)  # F3-49
# F5-01: delante, porque referencian a las membresías (y las etapas, a los pipelines)
TENANT_TABLES = ("pipeline_stages", "pipelines", "lost_reasons", *TENANT_TABLES)
# F6-01: delante de todo lo que referencian (contactos, equipos, personas)
TENANT_TABLES = (
    "message_attachments",  # F7-09a1b: delante de los mensajes y los archivos
    "messages",
    "conversation_assignments",
    "conversations",
    "contact_identities",  # F7b-04a: tras los hilos (la referencian), antes de cuentas y contactos
    "history_chunks",  # F7-13j: delante de las cuentas
    "channel_accounts",
    "credentials",  # F7-02b: después de las cuentas, que la referencian
    "quick_replies",  # F6-08a1: delante de sus categorías
    "quick_reply_categories",
    *TENANT_TABLES,
)
# F5-03 y F6-06b: delante de todo lo que referencian (etapas, motivos, contactos, variantes,
# membresías y, desde F6-06b, las conversaciones: por eso van delante de ellas)
TENANT_TABLES = ("opportunity_stage_history", "opportunity_items", "opportunities", *TENANT_TABLES)
TENANT_TABLES = (
    "tasks",
    *TENANT_TABLES,
)  # F5-08a: delante de contactos, oportunidades y membresías
# F5-09a: delante de contactos, oportunidades, listas, variantes y membresías
# F5-09b: las aprobaciones y las políticas, antes de las cotizaciones y de los roles
TENANT_TABLES = ("quote_approvals", "discount_policies", "quote_items", "quotes", *TENANT_TABLES)
# F11-03: las tareas referencian las cotizaciones (y las conversaciones): delante de ellas
TENANT_TABLES = ("tasks", *(table for table in TENANT_TABLES if table != "tasks"))
# F8-03a: las claves, delante de sus cuentas; las cuentas, delante de las membresías
TENANT_TABLES = ("ai_provider_keys", "ai_provider_accounts", *TENANT_TABLES)
TENANT_TABLES = ("ai_budget_usage", "ai_budgets", *TENANT_TABLES)  # F8-05
TENANT_TABLES = ("ai_llm_calls", "ai_budget_reservations", *TENANT_TABLES)  # delante de su mes
TENANT_TABLES = (*TENANT_TABLES[:2], "ai_budget_daily_usage", *TENANT_TABLES[2:])  # F8-05b2
TENANT_TABLES = ("ai_switches", *TENANT_TABLES)  # F8-06: a la organización y las membresías
# F8-08b: el registro del copiloto, delante de las conversaciones y las membresías
TENANT_TABLES = ("ai_suggestions", "ai_actions", "ai_runs", *TENANT_TABLES)
TENANT_TABLES = ("ai_handoff_replies", *TENANT_TABLES)  # F8-08l: a la organización y membresías
# F11-02: las ejecuciones, delante de sus reglas; todas, delante de las membresías
TENANT_TABLES = ("automation_runs", "automation_rules", "automation_switches", *TENANT_TABLES)
TENANT_TABLES = ("media_views", *TENANT_TABLES)  # MEDIA-12: solo referencia a la organización
PLATFORM_AUDIT = "platform_audit_logs"  # F2-10: platform-owned, la limpia el migrador


def migrator_settings() -> dict[str, Any]:
    if not settings.MIGRATOR_DATABASE_URL:
        pytest.exit("DATABASE_MIGRATOR_URL es obligatoria para los tests de BD", returncode=1)
    return database(settings.MIGRATOR_DATABASE_URL)


def migrator_conninfo() -> str:
    db = migrator_settings()
    return make_conninfo(
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        host=db["HOST"],
        port=db["PORT"] or None,
    )


@pytest.fixture(scope="session")
def django_db_setup(django_db_blocker: DjangoDbBlocker) -> None:
    with django_db_blocker.unblock():
        runtime = dict(connection.settings_dict)
        connection.close()
        connection.settings_dict.update(
            {
                k: v
                for k, v in migrator_settings().items()
                if k in ("NAME", "USER", "PASSWORD", "HOST", "PORT")
            }
        )
        try:
            call_command("migrate", verbosity=0)
        finally:
            connection.close()
            connection.settings_dict.clear()
            connection.settings_dict.update(runtime)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            rolsuper, rolbypassrls = cursor.fetchone()
        if rolsuper or rolbypassrls:
            pytest.exit("El rol de test no puede ser superusuario ni tener BYPASSRLS", returncode=1)


@pytest.fixture
def migrator() -> Iterator[psycopg.Connection[Any]]:
    """Conexión del migrador (propietario, BYPASSRLS): solo para sembrar y limpiar."""
    with psycopg.connect(migrator_conninfo(), autocommit=True) as conn:
        yield conn


@pytest.fixture
def tenant_db(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker, migrator: psycopg.Connection[Any]
) -> Iterator[None]:
    """Acceso a BD como crm_app SIN transacción envolvente: tenant_scope es la transacción real."""
    with django_db_blocker.unblock():
        try:
            yield
        finally:
            connection.close()
            # CI-PERF-01: un solo mensaje (protocolo simple, una transacción implícita) en lugar de
            # ~55 DELETE en autocommit, cada uno con su commit y su fsync. Mismo orden y tablas.
            tables = (
                "webhook_failures",  # F7-03b: de plataforma, antes que la ingesta
                "webhook_ingress",
                *TENANT_TABLES,
                "organizations",
                "django_session",
                "login_throttles",
                "password_resets",  # F2-86: antes que las cuentas, a las que referencia
                "user_mfa_backup_codes",  # F2-95: ídem
                "user_mfa_devices",
                "user_mfa_code_attempts",  # F2-102: ídem
                "users",
                PLATFORM_AUDIT,
            )
            try:
                migrator.execute("; ".join(f"DELETE FROM {table}" for table in tables))  # noqa: S608
            except psycopg.Error:
                for table in tables:  # el mensaje único no dice qué tabla falló: se localiza
                    try:
                        migrator.execute(f"DELETE FROM {table}")  # noqa: S608
                    except psycopg.Error as exc:
                        raise RuntimeError(
                            f"la limpieza de tests falló en la tabla {table}"
                        ) from exc
                raise


@pytest.fixture
def orgs(tenant_db: None, migrator: psycopg.Connection[Any]) -> dict[str, UUID]:
    """Dos organizaciones (`org-a`, `org-b`) con un widget cada una (sembradas por el migrador)."""
    ids = {"A": uuid4(), "B": uuid4(), "widget_A": uuid4(), "widget_B": uuid4()}
    for org in ("A", "B"):
        migrator.execute(
            "INSERT INTO organizations (id, slug, name, status, created_at) "
            "VALUES (%s, %s, %s, 'ACTIVE', now())",
            [ids[org], f"org-{org.lower()}", f"Org {org}"],
        )
        migrator.execute(
            "INSERT INTO tenancy_app_widget (id, organization_id, name) VALUES (%s, %s, %s)",
            [ids[f"widget_{org}"], ids[org], f"widget {org}"],
        )
    return ids


@pytest.fixture(params=["a", "b"])
def any_kek(request: pytest.FixtureRequest, settings: Any) -> str:
    """Otra clave maestra de desarrollo, como la que `config/settings/test.py` deriva de otra
    `SECRET_KEY` (F7-13d20): un caso que dependa del orden de un HMAC no pasa por suerte."""
    secret = f"arrival-order-{request.param}".encode()
    settings.SECRETS_KEKS = {1: hashlib.sha256(b"dev-kek:" + secret).digest()}
    return str(request.param)


@pytest.fixture
def old_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """La ingesta guarda como la imagen anterior a la `0099` (F7-13d20) y a la `0105` (F7b-04f):
    con las funciones sin id, en el orden dado. Para los tests que vuelven a un esquema anterior y
    guardan con él."""
    from apps.conversations import ingress

    social = "SELECT public.webhook_ingress_insert_social(%s, %s, %s, %s, %s, %s)"

    def one(i: Any) -> bool:
        if getattr(i, "platform", "WHATSAPP") == "WHATSAPP":
            return ingress.insert(i.kind, i.key, i.waba_id, i.phone_number_id, i.payload)
        args = [ingress.PROVIDER, i.key, i.kind, i.platform, i.routing_id]
        return ingress._bound(social, [*args, Jsonb(ingress.clean(i.payload))])[0][0] is not None

    def insert_all(pairs: list[Any]) -> int:
        return sum(one(i) for _, i in pairs)

    monkeypatch.setattr(ingress, "_insert_all", insert_all)


@pytest.fixture
def no_realtime_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin broker, encolar el handler del WS del Inbox (F6-07a) dejaría eventos pendientes: lo piden
    (`pytestmark`) los módulos que publican el outbox."""
    target = "apps.conversations.tasks.publish_realtime.apply_async"
    monkeypatch.setattr(target, lambda *args, **kwargs: None)
