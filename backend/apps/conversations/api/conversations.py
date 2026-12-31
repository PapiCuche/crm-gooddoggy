"""Rutas de tenant del Inbox (F6-02a, E06): `…/conversations/` (lista) y su detalle.

`conversations.view` admite alcance (`Visible`: las propias, las de su equipo y las sin asignar):
`ScopeFilter` deja en el listado y en `get_object()` solo las que la política permite, y fuera del
alcance la conversación no existe: 404, igual que una desconocida o la de otra organización. El
permiso de la ruta se comprueba antes de leer nada, y el cuerpo antes que el 404.

El contacto sale con `id` y `display_name`, y el nombre solo si quien consulta puede ver ese
contacto (`contacts.view` y su alcance); si no, `null`. Los mensajes y el simulador, en
`messages.py`.
`…/accounts/` (UX-INBOX-02d): solo `id`, `platform` y `name` de las cuentas de las que se ven.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from django.db.models import Case, Exists, F, OuterRef, Q, QuerySet, Subquery, When
from drf_spectacular.utils import extend_schema, extend_schema_field, extend_schema_view
from rest_framework import generics, serializers
from rest_framework.filters import BaseFilterBackend
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.permissions import ScopeFilter, request_context
from apps.access.selectors import scoped
from apps.contacts.selectors import contacts
from apps.conversations import limits, selectors
from apps.conversations.api.attention import human_request
from apps.conversations.models import ChannelAccount, Conversation, Message, Platform, Status
from core.api.pagination import RecencyPagination
from core.api.schema import errors
from core.tenancy import context

BOXES = (("all", "all"), ("mine", "mine"), ("unassigned", "unassigned"))
FILTERS = ("box", "status", "unanswered", "platform", "account")


class ConversationContactSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField(source="contact_id")
    display_name = serializers.CharField(
        source="contact_name",
        allow_null=True,
        help_text="`null` si quien consulta no puede ver ese contacto (`contacts.view`).",
    )


class ChannelRefSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    platform = serializers.ChoiceField(choices=Platform.choices)
    name = serializers.CharField()
    text_max = serializers.SerializerMethodField(
        help_text="El tope del texto de una respuesta en este canal (F7b-16), en `text_unit`."
    )
    text_unit = serializers.SerializerMethodField(
        help_text="`CHARACTERS` (puntos de código) o `BYTES` (UTF-8, Instagram)."
    )
    accepts_media = serializers.SerializerMethodField(
        help_text="Si una respuesta puede llevar un adjunto (imagen JPEG o PNG, o PDF). En "
        "Instagram y Messenger, solo con `META_MEDIA_SEND_ENABLED` en el servidor (ADR-054 C6)."
    )
    accepts_caption = serializers.SerializerMethodField(
        help_text="Si un adjunto puede llevar pie de foto. En Instagram y Messenger sale aparte, "
        "como un segundo mensaje tras aceptarse el adjunto (MEDIA-07b)."
    )

    def get_text_max(self, account: ChannelAccount) -> int:
        return limits.text_limit(account.platform)[1]

    @extend_schema_field(serializers.ChoiceField(choices=[limits.CHARACTERS, limits.BYTES]))
    def get_text_unit(self, account: ChannelAccount) -> str:
        return limits.text_limit(account.platform)[0]

    def get_accepts_media(self, account: ChannelAccount) -> bool:
        return limits.takes_media(account.platform)

    def get_accepts_caption(self, account: ChannelAccount) -> bool:
        return limits.takes_caption(account.platform)


class ConversationSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    number = serializers.CharField(help_text="`CONV-00191`: único en la organización.")
    status = serializers.ChoiceField(choices=Status.choices)
    attention_mode = serializers.CharField()
    assignee_kind = serializers.CharField(help_text="`USER`, `TEAM` o `UNASSIGNED`.")
    assigned_user_id = serializers.UUIDField(allow_null=True)
    assigned_team_id = serializers.UUIDField(allow_null=True)
    contact = ConversationContactSerializer(source="*")
    channel = ChannelRefSerializer(source="channel_account")
    last_message_at = serializers.DateTimeField()
    last_inbound_at = serializers.DateTimeField(allow_null=True)
    last_message_preview = serializers.CharField(
        source="preview",
        allow_null=True,
        help_text="El comienzo del último mensaje (nunca de una nota interna); `null` si no hay o "
        "quien consulta no puede ver el contacto (`contacts.view`), igual que su nombre.",
    )
    last_message_direction = serializers.ChoiceField(
        choices=[("INBOUND", "INBOUND"), ("OUTBOUND", "OUTBOUND")], allow_null=True
    )
    last_reply_failed = serializers.BooleanField(
        help_text="F7b-14: lo último es nuestro, pero ninguna respuesta desde el último mensaje "
        "del cliente le llegó (fallaron): sigue sin responder."
    )
    standby_since = serializers.DateTimeField(
        allow_null=True,
        help_text="Instagram o Messenger: desde cuándo otra app controla el hilo (`standby`); "
        "`null` si no. Mientras tanto nada responde solo (ADR-035 §4).",
    )
    human_request = human_request()  # F8-08n
    ai_excluded_at = serializers.DateTimeField(
        allow_null=True, help_text="F8-13: desde cuándo está excluida de la IA; `null`: no lo está."
    )
    version = serializers.IntegerField()


class ConversationDetailSerializer(ConversationSerializer):
    assigned_at = serializers.DateTimeField(allow_null=True)
    assignment_version = serializers.IntegerField()
    resolved_at = serializers.DateTimeField(allow_null=True)
    closed_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    history_conversation_id = serializers.SerializerMethodField(
        help_text="F7-13j2: la conversación del historial anterior a la conexión (WhatsApp, "
        "coexistencia) del mismo contacto y cuenta, solo si quien consulta también la ve "
        "(`conversations.view` y su alcance); si no, o si no hay, `null`."
    )

    @extend_schema_field(serializers.UUIDField(allow_null=True))
    def get_history_conversation_id(self, convo: Conversation) -> UUID | None:
        ectx = request_context(self.context["request"])
        assert ectx is not None  # noqa: S101 — `HasPermission` ya lo comprobó
        imported = Message.objects.filter(conversation_id=OuterRef("pk"), origin="HISTORY")
        found = selectors.conversations().filter(
            Exists(imported), contact_id=convo.contact_id, status=Status.CLOSED,
            channel_account_id=convo.channel_account_id,
        ).exclude(pk=convo.pk)  # fmt: skip
        return scoped(ectx, "conversations.view", found).values_list("pk", flat=True).first()


class BoxFilterSerializer(serializers.Serializer[Any]):
    box = serializers.ChoiceField(
        choices=BOXES,
        required=False,
        error_messages={"invalid_choice": "No válido."},
        help_text="`all` (por omisión), `mine` (asignadas a quien consulta) o `unassigned`.",
    )
    platform = serializers.ChoiceField(
        choices=Platform.choices,
        required=False,
        error_messages={"invalid_choice": "No válido."},
        help_text="UX-INBOX-02: solo las de cuentas de esa red (`channel.platform`).",
    )
    account = serializers.UUIDField(
        required=False,
        error_messages={"invalid": "No válido."},
        help_text="UX-INBOX-02d: solo las de esa cuenta (`channel.id`). Una que no se ve deja la "
        "lista vacía, igual que una que no existe.",
    )


class ConversationFilterSerializer(BoxFilterSerializer):
    status = serializers.ChoiceField(
        choices=Status.choices, required=False, error_messages={"invalid_choice": "No válido."}
    )
    unanswered = serializers.BooleanField(
        required=False,
        help_text="`true`: solo las abiertas cuyo último mensaje es del cliente o cuya respuesta "
        "falló (sin responder).",
    )


class UnansweredCountSerializer(serializers.Serializer[Any]):
    count = serializers.IntegerField()


class AccountOptionSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    platform = serializers.ChoiceField(choices=Platform.choices)
    name = serializers.CharField()


class ConversationFilters(BaseFilterBackend):
    """`?box=`, `?status=`, `?unanswered=`, `?platform=` y `?account=`, detrás de `ScopeFilter`:
    recortan lo que el alcance ya dejó. Cada uno, una sola vez; vacío es lo mismo que no pedirlo.
    La red es `conversations.platform`, la de la cuenta de canal que la base copia y ata con una FK
    (F6-PERF-01), en la misma consulta y bajo RLS."""

    def filter_queryset(self, request: Any, queryset: Any, view: Any) -> QuerySet[Conversation]:
        params, names = request.query_params, getattr(view, "filters", FILTERS)
        if repeated := [k for k in names if len(params.getlist(k)) > 1]:
            raise serializers.ValidationError({k: ["Una sola vez."] for k in repeated})
        given = {k: params[k] for k in names if params.get(k)}
        wanted = ConversationFilterSerializer(data=given)
        wanted.is_valid(raise_exception=True)
        found: QuerySet[Conversation] = queryset
        if (status := wanted.validated_data.get("status")) is not None:
            found = found.filter(status=status)
        if (platform := wanted.validated_data.get("platform")) is not None:
            found = found.filter(platform=platform)  # la copia de la red: su índice (F6-PERF-01)
        if (account := wanted.validated_data.get("account")) is not None:
            found = found.filter(channel_account_id=account)
        if wanted.validated_data.get("unanswered"):
            found = found.filter(selectors.UNANSWERED)
        match wanted.validated_data.get("box", "all"):
            case "mine":
                found = found.filter(assigned_user_id=context.current().user_id)  # type: ignore[union-attr]
            case "unassigned":
                found = found.filter(assignee_kind="UNASSIGNED")
        return found


def with_contact_content(found: QuerySet[Conversation], request: Any) -> QuerySet[Conversation]:
    """`contact_name` y `preview`, el contenido que identifica al cliente: el nombre del contacto
    y el comienzo de su último mensaje salen solo si `contacts.view` y su alcance dejan ver ese
    contacto (la misma regla en la lista y en el detalle, en la misma consulta); si no, `NULL`
    (sin el permiso, `scoped()` no deja ninguna fila). F6-PERF-01: la vista previa mira el nombre
    (`display_name` es `NOT NULL`: hay nombre si y solo si se ve el contacto), no un `Exists`, que
    PostgreSQL resolvía con una tabla hash de todos los contactos de la organización."""
    ectx = request_context(request)
    assert ectx is not None  # noqa: S101 — `HasPermission` ya lo comprobó
    visible = scoped(ectx, "contacts.view", contacts().filter(pk=OuterRef("contact_id")))
    named = found.annotate(contact_name=Subquery(visible.values("display_name")[:1]))
    return named.annotate(
        preview=Case(When(contact_name__isnull=False, then=F("last_message_preview")))
    )


class VisibleConversations:
    """Las conversaciones que `ScopeFilter` oculta (`hidden_unless`, ADR-003 §4) son las mismas en
    la lista, el detalle, «Sin responder» y las opciones de cuenta (UX-INBOX-02e): se declaran solo
    aquí, y ninguna vista lo redefine (tests/test_conversation_account_filter.py). Hoy, ninguna."""

    hidden_unless: Mapping[str, Q] | None = None


class ConversationsQuery(VisibleConversations):
    def get_queryset(self) -> QuerySet[Conversation]:
        found = selectors.conversations()
        request = getattr(self, "request", None)
        return found if request is None else with_contact_content(found, request)  # OpenAPI: sin


@extend_schema_view(
    get=extend_schema(
        operation_id="conversations_list",
        tags=["conversations"],
        parameters=[ConversationFilterSerializer],
        responses={200: ConversationSerializer(many=True), **errors(400, 401, 403, 404)},
        description="Las conversaciones dentro del alcance de `conversations.view`, la de mensaje "
        "más reciente primero (`last_message_at`, `id`; cursor de dos valores). `box`, `status`, "
        "`unanswered`, `platform` y `account` se combinan y la página siguiente se pide con los "
        "mismos. 400: un filtro repetido o no válido.",
    ),
)
class ConversationsView(ConversationsQuery, generics.ListAPIView):
    required_permissions = {"GET": "conversations.view"}
    serializer_class = ConversationSerializer
    filter_backends = [ScopeFilter, ConversationFilters]  # en este orden
    pagination_class = RecencyPagination
    recency_field = "last_message_at"


@extend_schema_view(
    get=extend_schema(
        operation_id="conversations_retrieve",
        tags=["conversations"],
        responses={200: ConversationDetailSerializer, **errors(401, 403, 404)},
        description="Una conversación. 404: no es de la organización o queda fuera del alcance de "
        "`conversations.view`.",
    ),
)
class ConversationView(ConversationsQuery, generics.RetrieveAPIView):
    required_permissions = {"GET": "conversations.view"}
    serializer_class = ConversationDetailSerializer
    lookup_url_kwarg = "conversation_id"


@extend_schema_view(
    get=extend_schema(
        operation_id="conversations_unanswered_count",
        tags=["conversations"],
        parameters=[BoxFilterSerializer],
        responses={200: UnansweredCountSerializer, **errors(400, 401, 403, 404)},
        description="Cuántas conversaciones sin responder (`unanswered=true` de la lista) hay "
        "dentro del alcance de `conversations.view`, de `box`, de `platform` y de `account`. Solo "
        "el número.",
    ),
)
class UnansweredCountView(VisibleConversations, generics.GenericAPIView[Conversation]):
    required_permissions = {"GET": "conversations.view"}
    filter_backends = [ScopeFilter, ConversationFilters]  # en este orden
    filters = ("box", "platform", "account")

    def get_queryset(self) -> QuerySet[Conversation]:
        return Conversation.objects.all()

    def get(self, request: Request, **kwargs: Any) -> Response:
        found = self.filter_queryset(self.get_queryset()).filter(selectors.UNANSWERED)
        return Response({"count": found.count()})


@extend_schema_view(
    get=extend_schema(
        operation_id="conversations_account_options",
        tags=["conversations"],
        responses={200: AccountOptionSerializer(many=True), **errors(400, 401, 403, 404)},
        description="UX-INBOX-02d: las cuentas de canal con al menos una conversación dentro del "
        "alcance de `conversations.view`, para filtrar la lista (`account`). Solo `id`, "
        "`platform` y `name`; no pide `channels.manage`. Por creación (ADR-016).",
    ),
)
class AccountOptionsView(VisibleConversations, generics.ListAPIView):
    required_permissions = {"GET": "conversations.view"}
    serializer_class = AccountOptionSerializer
    filter_backends = [ScopeFilter]  # recorta las conversaciones; las cuentas salen de ellas

    def get_queryset(self) -> QuerySet[Any]:
        return Conversation.objects.all()

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        tenant = context.current()
        assert tenant is not None  # noqa: S101 — `HasPermission` ya lo comprobó
        seen = self.filter_queryset(self.get_queryset())
        used = Exists(seen.filter(channel_account_id=OuterRef("pk")))
        found = ChannelAccount.objects.filter(used, organization_id=tenant.organization_id)
        page = self.paginate_queryset(found.only("id", "platform", "name"))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)
