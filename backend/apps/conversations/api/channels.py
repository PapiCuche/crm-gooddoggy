"""Leer, conectar, rotar el token y desconectar las cuentas de canal (F7-02d y F7-07a, ADR-029 §2;
Messenger e Instagram en F7b-06a, ADR-035 §3, con las mismas garantías).

`channels.manage`, comprobado antes de leer el cuerpo o la base; el cuerpo, antes del 404. Una
cuenta que no existe, es de otra organización o ya está desconectada da el mismo 404 (al conectar,
rotar o desconectar, también la Sandbox). Ninguna respuesta lleva el token ni su cifrado: solo sus
últimas cuatro letras, las fechas y el estado.
"""

import datetime as dt
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.permissions import rbac_errors
from apps.conversations import accounts, coexistence, graph, selectors, syncs
from apps.conversations.api import inputs
from apps.conversations.models import (
    HISTORY_STATES,
    LIMIT_TIERS,
    PAGE_SUBSCRIPTIONS,
    QUALITY_RATINGS,
    STATUS_DETAILS,
    AccountStatus,
    ChannelAccount,
    Credential,
    Platform,
)
from core.api.errors import ApiError
from core.api.schema import errors
from core.tenancy import context

REFUSED = "Meta no aceptó ese token para ese número. Revisa el token, el WABA y el número."
UNAVAILABLE = "No se pudo consultar a Meta ahora. Vuelve a intentarlo en unos minutos."
DISABLED = "El canal de WhatsApp no está habilitado en este despliegue."
SOCIAL_REFUSED = "Meta no aceptó ese token para esa página. Revisa el token, la página y la cuenta."
SOCIAL_DISABLED = "Los canales de Messenger e Instagram no están habilitados en este despliegue."
TOKEN_EXPIRY = ("UNKNOWN", "NEVER", "AT")  # F7b-12b, `selectors.channel_accounts`
COEX_DISABLED = "El alta con la app WhatsApp Business no está habilitada en este despliegue."
RESTART = "No se pudo completar el alta con Meta. Vuelve a iniciar el alta."
NOT_ON_APP = "Ese número no está en la app WhatsApp Business del teléfono."
SYNC_REFUSED = "No puedes pedir esa sincronización en este alta."
PASTED = "Este número usa la app WhatsApp Business: su token no se cambia pegando otro."
FIELD = {"MESSENGER": "page_id", "INSTAGRAM": "instagram_account_id"}  # la cuenta que se registra


class SyncStates(serializers.Serializer[Any]):
    # F7-13d2 (#1322): el modo y las dos sincronizaciones (`NOT_REQUESTED` fuera de la coexistencia
    # o sin pedir). Comentario y no docstring: drf-spectacular la pondría como descripción.
    connection_mode = serializers.ChoiceField(choices=["CLOUD_API", "COEXISTENCE"])
    contacts_sync_state = serializers.ChoiceField(choices=HISTORY_STATES)
    history_sync_state = serializers.ChoiceField(choices=HISTORY_STATES)
    history_sync_progress = serializers.IntegerField(help_text="0 a 100.")
    sync_window_ends_at = serializers.SerializerMethodField(
        help_text="Coexistencia: hasta cuándo se pueden pedir las sincronizaciones (24 h desde el "
        "alta). Solo para mostrar: decide la base. `null` fuera de la coexistencia."
    )

    def get_sync_window_ends_at(self, account: ChannelAccount) -> dt.datetime | None:
        start = account.coexistence_onboarded_at
        return None if start is None else start + syncs.WINDOW


PLATFORM = OpenApiParameter("platform", str, OpenApiParameter.PATH, enum=["messenger", "instagram"])


class WhatsAppAccountSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    name = serializers.CharField()
    display_identifier = serializers.CharField()
    phone_number_id = serializers.CharField()
    waba_id = serializers.CharField()
    status = serializers.ChoiceField(choices=AccountStatus.choices, help_text="Nace `PENDING`.")
    status_detail = serializers.ChoiceField(choices=STATUS_DETAILS, allow_null=True)
    quality_rating = serializers.ChoiceField(choices=QUALITY_RATINGS, allow_null=True)
    messaging_limit_tier = serializers.ChoiceField(choices=LIMIT_TIERS, allow_null=True)
    last_healthcheck_at = serializers.DateTimeField(allow_null=True)
    token_last_four = serializers.CharField(help_text="Lo único que se enseña del token.")
    token_rotated_at = serializers.DateTimeField(allow_null=True)
    token_expires_at = serializers.DateTimeField(allow_null=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class SocialAccountSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    platform = serializers.ChoiceField(choices=["MESSENGER", "INSTAGRAM"])
    name = serializers.CharField()
    display_identifier = serializers.CharField()
    page_id = serializers.CharField(help_text="En Instagram, la página vinculada.")
    instagram_account_id = serializers.CharField(allow_null=True)
    status = serializers.ChoiceField(choices=AccountStatus.choices)
    status_detail = serializers.ChoiceField(choices=STATUS_DETAILS, allow_null=True)
    last_healthcheck_at = serializers.DateTimeField(allow_null=True)
    token_last_four = serializers.CharField()
    token_rotated_at = serializers.DateTimeField(allow_null=True)
    token_expires_at = serializers.DateTimeField(allow_null=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class ChannelAccountSerializer(SyncStates):
    id = serializers.UUIDField()
    platform = serializers.ChoiceField(choices=Platform.choices)
    name = serializers.CharField()
    status = serializers.ChoiceField(choices=AccountStatus.choices)
    status_detail = serializers.ChoiceField(choices=STATUS_DETAILS, allow_null=True)
    quality_rating = serializers.ChoiceField(choices=QUALITY_RATINGS, allow_null=True)
    messaging_limit_tier = serializers.ChoiceField(choices=LIMIT_TIERS, allow_null=True)
    last_healthcheck_at = serializers.DateTimeField(allow_null=True)
    external_account_id = serializers.CharField(help_text="El `phone_number_id` de WhatsApp.")
    external_parent_id = serializers.CharField(
        allow_null=True, help_text="El WABA; `null` en la Sandbox."
    )
    token_last_four = serializers.CharField(
        allow_null=True,
        help_text="Lo único que se enseña del token; `null` si la cuenta no tiene credencial viva.",
    )
    token_expires_at = serializers.DateTimeField(
        allow_null=True,
        help_text="Cuándo caduca el token de la credencial viva, según Meta (F7b-12); `null` si "
        "no caduca, no se sabe o no hay credencial viva.",
    )
    token_expiry = serializers.ChoiceField(
        choices=TOKEN_EXPIRY, allow_null=True,
        help_text="`AT`: caduca en `token_expires_at`; `NEVER`: Meta dice que no caduca; "
        "`UNKNOWN`: no se sabe todavía (WhatsApp no la lee). `null` sin credencial viva.",
    )  # fmt: skip
    has_standby_conversations = serializers.BooleanField(
        help_text="Instagram o Messenger: alguna conversación no cerrada de la cuenta está en "
        "`standby` (otra app controla el hilo, ADR-035 §4)."
    )
    page_subscription = serializers.ChoiceField(
        choices=PAGE_SUBSCRIPTIONS, allow_null=True, read_only=True,
        help_text="Messenger o Instagram: si la página tiene suscrita la app del CRM según la "
        "última respuesta de Meta; `UNKNOWN` si no se comprobó, no se sabe o esa respuesta tiene "
        "más de cuatro intervalos de salud (una hora por omisión). `null` en las demás.",
    )  # fmt: skip
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


def shown(account: ChannelAccount, credential: Credential) -> dict[str, Any]:
    if account.platform != Platform.WHATSAPP:
        return shown_social(account, credential)
    keep = (
        "id", "name", "display_identifier", "status", "status_detail", "quality_rating",
        "messaging_limit_tier", "last_healthcheck_at", "version", "created_at",
    )  # fmt: skip
    data: dict[str, Any] = {key: getattr(account, key) for key in keep}
    data |= {"phone_number_id": account.external_account_id, "waba_id": account.external_parent_id}
    data |= {"token_last_four": credential.last_four, "token_rotated_at": credential.rotated_at}
    data["token_expires_at"] = credential.expires_at
    return WhatsAppAccountSerializer(data).data  # type: ignore[no-any-return]


def shown_social(account: ChannelAccount, credential: Credential) -> dict[str, Any]:
    keep = (
        "id", "platform", "name", "display_identifier", "status", "status_detail",
        "last_healthcheck_at", "version", "created_at",
    )  # fmt: skip
    data: dict[str, Any] = {key: getattr(account, key) for key in keep}
    instagram = account.platform == Platform.INSTAGRAM
    data["page_id"] = account.external_parent_id if instagram else account.external_account_id
    data["instagram_account_id"] = account.external_account_id if instagram else None
    data |= {"token_last_four": credential.last_four, "token_rotated_at": credential.rotated_at}
    data["token_expires_at"] = credential.expires_at
    return SocialAccountSerializer(data).data  # type: ignore[no-any-return]


@contextmanager
def channel_errors(platform: str = Platform.WHATSAPP) -> Iterator[None]:
    """Lo que lanzan los comandos de cuentas, con la forma del contrato (ADR-014). La cuenta que no
    se puede registrar es un 400 en su campo, con el mismo texto que una mal formada."""
    whatsapp = platform == Platform.WHATSAPP
    try:
        with rbac_errors():
            yield
    except accounts.BadNumber as error:  # el mismo error que un id mal formado: sin oráculo
        field = "phone_number_id" if whatsapp else FIELD[platform]
        raise serializers.ValidationError({field: [str(error)]}) from None
    except graph.GraphRejected:
        refused = REFUSED if whatsapp else SOCIAL_REFUSED
        raise ApiError("CHANNEL_CREDENTIALS_REJECTED", 400, refused) from None
    except graph.GraphUnavailable:
        raise ApiError("CHANNEL_PROVIDER_UNAVAILABLE", 503, UNAVAILABLE) from None
    except accounts.PastedTokenRefused:  # F7-13d3: la cuenta es suya; un 404 sería falso
        raise ApiError("CHANNEL_COEXISTENCE_TOKEN", 409, PASTED) from None
    except graph.ChannelNotEnabled:
        disabled = DISABLED if whatsapp else SOCIAL_DISABLED
        raise ApiError("CHANNEL_NOT_ENABLED", 409, disabled) from None


@extend_schema_view(
    post=extend_schema(
        operation_id="channels_whatsapp_connect",
        tags=["conversations"],
        request=inputs.ConnectSerializer,
        responses={201: WhatsAppAccountSerializer, **errors(400, 401, 403, 409, 429, 503)},
        description="Registra un número de WhatsApp (`channels.manage`, MFA reciente): comprueba "
        "con Meta el token y guarda la cuenta `PENDING` con el token cifrado. 400 en "
        "`phone_number_id`: no se puede registrar (mal formado o repetido: el mismo error); "
        "`CHANNEL_CREDENTIALS_REJECTED`; 409 `CHANNEL_NOT_ENABLED`; "
        "503 `CHANNEL_PROVIDER_UNAVAILABLE`; 429 `RATE_LIMITED` (5 peticiones cada 10 minutos por "
        "persona, compartido con Messenger e Instagram).",
    ),
)
class ConnectView(APIView):
    required_permissions = {"POST": "channels.manage"}
    step_up_methods = {"POST"}  # D-F7-11: una credencial que da acceso al canal

    def post(self, request: Request, **kwargs: Any) -> Response:
        wanted = inputs.ConnectSerializer(data=request.data)  # el cuerpo, antes de lo demás
        wanted.is_valid(raise_exception=True)
        with channel_errors():
            made = accounts.connect_whatsapp(context.require(), **wanted.validated_data)
        return Response(shown(*made), status=201)


@extend_schema_view(
    post=extend_schema(
        operation_id="channels_whatsapp_rotate_token",
        tags=["conversations"],
        request=inputs.TokenSerializer,
        responses={200: WhatsAppAccountSerializer, **errors(400, 401, 403, 404, 409, 429, 503)},
        description="Cambia el token de la cuenta (`channels.manage`): se comprueba con Meta "
        "contra el mismo número y WABA, sustituye al anterior (que se invalida y pierde su "
        "cifrado). 404: no existe, es de otra organización o ya está desconectada. 409 "
        "`CHANNEL_COEXISTENCE_TOKEN`: está en coexistencia (su token no se pega).",
    ),
)
class RotateTokenView(APIView):
    required_permissions = {"POST": "channels.manage"}
    step_up_methods = {"POST"}  # D-F7-11

    def post(self, request: Request, **kwargs: Any) -> Response:
        wanted = inputs.TokenSerializer(data=request.data)  # el cuerpo, antes del 404
        wanted.is_valid(raise_exception=True)
        platform = self.kwargs.get("platform", Platform.WHATSAPP)  # de la ruta, nunca del cuerpo
        with channel_errors(platform):
            done = accounts.rotate_token(
                context.require(), channel_account_id=self.kwargs["account_id"],
                access_token=wanted.validated_data["access_token"], platform=platform,
            )  # fmt: skip
        return Response(shown(*done))


@extend_schema_view(
    delete=extend_schema(
        operation_id="channels_whatsapp_disconnect",
        tags=["conversations"],
        responses={204: None, **errors(401, 403, 404, 429)},
        description="Desconecta la cuenta (`channels.manage`): queda borrada, su token se "
        "invalida y su número se libera. Para volver a usarla se conecta otra cuenta.",
    ),
)
class DisconnectView(APIView):
    required_permissions = {"DELETE": "channels.manage"}

    def delete(self, request: Request, **kwargs: Any) -> Response:
        platform = self.kwargs.get("platform", Platform.WHATSAPP)
        with channel_errors(platform):
            accounts.disconnect(
                context.require(), channel_account_id=self.kwargs["account_id"], platform=platform
            )
        return Response(status=204)


@extend_schema_view(
    post=extend_schema(
        operation_id="channels_social_connect",
        tags=["conversations"],
        parameters=[PLATFORM],
        request=inputs.SocialConnectSerializer,
        responses={201: SocialAccountSerializer, **errors(400, 401, 403, 409, 429, 503)},
        description="Registra una página de Messenger o una cuenta de Instagram como la ruta de "
        "WhatsApp (ADR-035 §3): Meta comprueba la página (y su cuenta de Instagram) y se suscribe "
        "la app. El 400 sin oráculo va en `page_id` (Messenger) o `instagram_account_id`.",
    ),
)
class SocialConnectView(APIView):
    required_permissions = {"POST": "channels.manage"}
    step_up_methods = {"POST"}  # D-F7-11

    def post(self, request: Request, **kwargs: Any) -> Response:
        platform = self.kwargs["platform"]
        body = inputs.SocialConnectSerializer(data=request.data, context={"platform": platform})
        body.is_valid(raise_exception=True)
        with channel_errors(platform):
            made = accounts.connect_social(
                context.require(), platform=platform, **body.validated_data
            )
        return Response(shown(*made), status=201)


@extend_schema_view(
    post=extend_schema(
        operation_id="channels_social_rotate_token",
        tags=["conversations"],
        parameters=[PLATFORM],
        request=inputs.TokenSerializer,
        responses={200: SocialAccountSerializer, **errors(400, 401, 403, 404, 409, 429, 503)},
        description="Como en WhatsApp; Meta comprueba la misma página (y la misma cuenta de "
        "Instagram). 404 también si la cuenta es de otra plataforma.",
    ),
)
class SocialRotateTokenView(RotateTokenView):
    pass


@extend_schema_view(
    delete=extend_schema(
        operation_id="channels_social_disconnect",
        tags=["conversations"],
        parameters=[PLATFORM],
        responses={204: None, **errors(401, 403, 404, 429)},
        description="Como en WhatsApp. 404 también si la cuenta es de otra plataforma.",
    ),
)
class SocialDisconnectView(DisconnectView):
    pass


@extend_schema_view(
    get=extend_schema(
        operation_id="channels_list",
        tags=["conversations"],
        responses={200: ChannelAccountSerializer(many=True), **errors(400, 401, 403, 404)},
        description="Las cuentas de canal vivas de la organización (WhatsApp y Sandbox), por "
        "creación (ADR-016). Pide `channels.manage`: sin él, 403 aunque no haya cuentas. Solo "
        "lectura; nunca el id de la credencial, el cifrado ni más del final del token. En la "
        "Sandbox, `external_parent_id` y `token_last_four` son `null`.",
    ),
)
class ChannelsView(generics.ListAPIView):
    required_permissions = {"GET": "channels.manage"}
    serializer_class = ChannelAccountSerializer

    def get_queryset(self) -> QuerySet[ChannelAccount]:
        return selectors.channel_accounts()


@extend_schema_view(
    get=extend_schema(
        operation_id="channels_retrieve",
        tags=["conversations"],
        responses={200: ChannelAccountSerializer, **errors(401, 403, 404)},
        description="Una cuenta de canal (`channels.manage`). 404: no existe, es de otra "
        "organización o está desconectada, sin distinguirlo. En la Sandbox, `external_parent_id` y "
        "`token_last_four` son `null`.",
    ),
)
class ChannelView(generics.RetrieveAPIView):
    required_permissions = {"GET": "channels.manage"}
    serializer_class = ChannelAccountSerializer
    lookup_url_kwarg = "account_id"

    def get_queryset(self) -> QuerySet[ChannelAccount]:
        return selectors.channel_accounts()


class SignupStartSerializer(serializers.Serializer[Any]):
    app_id = serializers.CharField()
    config_id = serializers.CharField()
    state = serializers.CharField()  # vale una vez, en esta sesión y organización
    expires_in = serializers.IntegerField()
    graph_version = serializers.CharField(help_text="La de `META_GRAPH_VERSION`, para el SDK.")


@contextmanager
def signup_errors() -> Iterator[None]:
    """Los del alta: un código gastado, un `state` usado o Meta sin contestar piden volver a
    empezar (409), nunca repetir la misma petición."""
    with channel_errors():  # lo demás (permiso, número, WABA), como al conectar con token
        try:
            yield
        except graph.SignupLost, coexistence.StateRejected, graph.GraphUnavailable:
            raise ApiError("CHANNEL_SIGNUP_RESTART", 409, RESTART) from None
        except graph.NotOnBusinessApp:
            raise ApiError("CHANNEL_NOT_ON_BUSINESS_APP", 400, NOT_ON_APP) from None
        except graph.ChannelNotEnabled:
            raise ApiError("CHANNEL_NOT_ENABLED", 409, COEX_DISABLED) from None
        except syncs.SyncNotAllowed:  # tras `channels.manage`: su ajuste o el Owner (F7-13e2)
            raise ApiError("CHANNEL_SYNC_NOT_ALLOWED", 403, SYNC_REFUSED) from None


@extend_schema_view(
    post=extend_schema(
        operation_id="channels_whatsapp_signup_start",
        tags=["conversations"],
        request=None,
        responses={200: SignupStartSerializer, **errors(401, 403, 409, 429)},
        description="Empieza un alta en coexistencia (ADR-032 §2; `channels.manage`, MFA "
        "reciente): los ids de la app y de Embedded Signup y un `state` nuevo.",
    ),
)
class SignupStartView(APIView):
    required_permissions = {"POST": "channels.manage"}
    step_up_methods = {"POST"}

    def post(self, request: Request, **kwargs: Any) -> Response:
        with signup_errors():
            return Response(coexistence.start(context.require(), request.session))


class SignupAvailableSerializer(serializers.Serializer[Any]):
    enabled = serializers.BooleanField(help_text="El alta en coexistencia está encendida.")
    sync_contacts = serializers.BooleanField(help_text="Puede pedir la libreta (su ajuste).")
    sync_history = serializers.BooleanField(
        help_text="Puede pedir el historial (su ajuste y el rol Owner, E2). Solo para mostrar: el "
        "alta lo vuelve a comprobar."
    )


@extend_schema_view(
    get=extend_schema(
        operation_id="channels_whatsapp_signup_available",
        tags=["conversations"],
        responses={200: SignupAvailableSerializer, **errors(401, 403)},
        description="Si este despliegue tiene encendida y configurada el alta en coexistencia "
        "(`channels.manage`; F7-13e) y qué sincronizaciones podría pedir quien pregunta (F7-13e2; "
        "`false` con el alta apagada). Solo booleanos, ningún id.",
    ),
    post=extend_schema(
        operation_id="channels_whatsapp_signup",
        tags=["conversations"],
        request=inputs.EmbeddedSignupSerializer,
        responses={201: WhatsAppAccountSerializer, **errors(400, 401, 403, 409, 429)},
        description="Conecta un número en coexistencia (`channels.manage`, MFA reciente): el "
        "servidor cambia el código por el token, comprueba el número, su WABA y la app del "
        "teléfono, suscribe la app al WABA y guarda la cuenta `PENDING`. 400 en "
        "`phone_number_id` sin oráculo, `CHANNEL_CREDENTIALS_REJECTED` o "
        "`CHANNEL_NOT_ON_BUSINESS_APP`; 403 `CHANNEL_SYNC_NOT_ALLOWED` (una sincronización "
        "elegida sin su ajuste o, el historial, sin el rol Owner); 409 "
        "`CHANNEL_SIGNUP_RESTART` (se vuelve a iniciar el alta) o `CHANNEL_NOT_ENABLED`.",
    ),
)
class SignupView(APIView):
    required_permissions = {"GET": "channels.manage", "POST": "channels.manage"}
    step_up_methods = {"POST"}  # D-F7-11

    def get(self, request: Request, **kwargs: Any) -> Response:  # el permiso, como en la lista
        with suppress(graph.ChannelNotEnabled):
            coexistence.enabled()  # apagada o sin configurar, lanza
            return Response({"enabled": True, **syncs.offered(context.require())})
        return Response({"enabled": False, "sync_contacts": False, "sync_history": False})

    def post(self, request: Request, **kwargs: Any) -> Response:
        body = inputs.EmbeddedSignupSerializer(data=request.data)  # el cuerpo, antes de lo demás
        body.is_valid(raise_exception=True)
        wanted = body.validated_data
        ctx, state = context.require(), wanted.pop("state")
        with signup_errors():
            coexistence.enabled()  # apagada, el `state` no se gasta
            coexistence.take_state(ctx, request.session, state)
            made = coexistence.connect(ctx, **wanted)
        return Response(shown(*made), status=201)
