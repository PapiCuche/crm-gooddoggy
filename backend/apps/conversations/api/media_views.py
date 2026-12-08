"""MEDIA-12 (C8 de ADR-054): `GET …/conversations/media-views/`, el contador por organización de
URLs firmadas de medios emitidas, para quien tiene `audit.view`. Solo lectura: no lo sube."""

from typing import Any

from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.conversations import media_views
from apps.conversations.models import MEDIA_KINDS
from core.api.schema import errors
from core.tenancy import context


class MediaViewDaySerializer(serializers.Serializer[Any]):
    day = serializers.DateField(help_text="El día en la zona horaria de la organización.")
    kind = serializers.ChoiceField(choices=MEDIA_KINDS)
    urls_issued = serializers.IntegerField(
        help_text="URLs firmadas emitidas ese día para esa clase. No son vistas únicas: el "
        "reproductor pide otra al caducar (60 s) y recargar cuenta otra vez."
    )


@extend_schema_view(
    get=extend_schema(
        operation_id="conversation_media_views",
        tags=["conversations"],
        responses={200: MediaViewDaySerializer(many=True), **errors(401, 403, 404)},
        description="Cuántas URLs firmadas de medios (recibidos y enviados) se emitieron en la "
        "organización, por día y clase, en los últimos 30 días (hoy incluido, en su zona "
        "horaria); sin días ni clases a cero. Solo cifras: ni quién ni qué medio. Pide "
        "`audit.view`.",
    ),
)
class MediaViewsView(APIView):
    required_permissions = {"GET": "audit.view"}

    def get(self, request: Request, **kwargs: Any) -> Response:
        rows = media_views.daily(context.require())
        return Response(MediaViewDaySerializer(rows, many=True).data)
