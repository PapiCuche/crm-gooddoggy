"""F7-13d15 (#1404; ADR-032 §10, C-WAMID-2): el `wamid` de WhatsApp no sale en claro por los
logs ni por el reporte de errores. Es `wamid.` + base64 de un registro con el teléfono del
cliente: todo `wamid` de aquí es sintético, con la forma del ejemplo de la documentación de Meta.
"""

import base64
import json
import time
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError
from sentry_sdk.utils import event_from_exception

from core.observability.reporting import scrub_sentry_event
from core.redaction import PATTERNS, REDACTED, WAMID, redact, redact_text
from tests.meta_sim.webhooks import CUSTOMER
from tests.tenancy_app import tasks
from tests.test_observability import Output, out

__all__ = ["out"]  # la fixture, para pytest
# Cabecera, teléfono, id del mensaje y relleno para que el base64 lleve `+`, `/` y `==`.
RECORD = (
    b"\x1c\x18\x0b" + CUSTOMER.encode() + b"\x15\x02\x00\x12\x18\x14" + b"3EB0SIM0000000000001"
    + b"\x00\x00\xfb\xef\xbe\xff\xff\xff\x00"
)  # fmt: skip
BODY = base64.b64encode(RECORD).decode()
WAMID_ = f"wamid.{BODY}"
URLSAFE = f"wamid.{base64.urlsafe_b64encode(RECORD).decode()}"
QUOTED = quote(WAMID_, safe="")  # la clave antigua de la ingesta (`meta_webhook._quote`)
HIDDEN = f"wamid.{REDACTED}"
DETAIL = (
    'duplicate key value violates unique constraint "messages_external_uq"\n'
    "DETAIL:  Key (organization_id, channel_account_id, external_message_id)=({org}, {acc}, {v})"
    " already exists."
)


def leaks(text: str, *secrets: str) -> list[str]:
    """Cualquier trozo de 8 caracteres del valor que siga a la vista (también una cola)."""
    return [s[i : i + 8] for s in secrets for i in range(len(s) - 7) if s[i : i + 8] in text]


def test_the_synthetic_wamid_has_the_shape_that_matters() -> None:
    assert {"+", "/"} <= set(BODY) and BODY.endswith("==") and len(BODY) > 60
    assert {"%2B", "%2F", "%3D"} <= {QUOTED[i : i + 3] for i in range(len(QUOTED))}
    assert {"-", "_"} <= set(URLSAFE)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (WAMID_, HIDDEN),
        (f"estado sin mensaje: {WAMID_}.", f"estado sin mensaje: {HIDDEN}."),
        (f"hist:{WAMID_}", f"hist:{HIDDEN}"),
        (f"sim_{WAMID_}", f"sim_{HIDDEN}"),  # sin ancla a la izquierda
        (f"'{WAMID_}'", f"'{HIDDEN}'"),
        (URLSAFE, HIDDEN),
        (f"WAMID.{BODY}", HIDDEN),
        (f"wa:msg:{QUOTED}", f"wa:msg:{HIDDEN}"),  # el listado antiguo de `webhook_ingress`
        (f"wa:status:{QUOTED}:delivered", f"wa:status:{HIDDEN}:delivered"),
        (quote(URLSAFE, safe="").lower(), HIDDEN),
        (f"wamid.{BODY[:16]}", HIDDEN),  # 16 caracteres: el mínimo
        (f"wamid.{BODY[:15]}!", f"wamid.{BODY[:15]}!"),  # 15: no tiene la forma de Meta
        (f"wamidX{BODY}", f"wamidX{BODY}"),  # el punto es literal
    ],
)  # fmt: skip
def test_the_whole_wamid_is_hidden_in_any_text(text: str, expected: str) -> None:
    assert redact_text(text) == expected
    assert redact_text(expected) == expected  # idempotente


def test_a_detail_of_postgresql_with_a_wamid_or_a_quoted_key_hides_all_of_it() -> None:
    org, acc = uuid4(), uuid4()
    for value in (WAMID_, f"wa:msg:{QUOTED}", f"hist:{WAMID_}"):
        text = redact_text(DETAIL.format(org=org, acc=acc, v=value))
        assert not leaks(text, BODY, QUOTED) and text.count(HIDDEN) == 1
        assert f"({org}, {acc}, " in text  # los uuid siguen a la vista


def test_a_wamid_inside_an_exception_a_payload_and_a_dict_repr_is_hidden() -> None:
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": WAMID_}]}}]}]}
    serialized = json.dumps({"payload": payload, "key": f"wa:msg:{QUOTED}"})
    for value in (
        redact_text(str(ValueError(f"mensaje {WAMID_} no encontrado"))),
        redact_text(serialized),
        redact_text(repr({"external_message_id": WAMID_})),
        json.dumps(redact(payload)),  # por clave: `id` no es secreta, pero el patrón la tapa
    ):
        assert not leaks(value, BODY, QUOTED) and HIDDEN in value


def test_the_wamid_goes_first_so_another_pattern_cannot_leave_a_tail() -> None:
    """Un `EAA…` tras un `/` del base64 tiene la forma de un token de Meta: tapado antes, el
    resto del `wamid` (y del teléfono) quedaría a la vista."""
    body = "HBgLNTE5MDAwMDAw/" + "EA" + "A" + "Zq7" * 9 + "+MDEVAgASGBQzRUIw"
    assert redact_text(f"wamid.{body} llegó") == f"{HIDDEN} llegó"
    assert PATTERNS[0] == (WAMID, HIDDEN)


@pytest.mark.parametrize(
    "text",
    [
        str(UUID("0b3c7c1e-5f0a-4c2e-9d7b-1a2b3c4d5e6f")),
        "aWdfZAG1faXRlbToxOklHTWVzc2FnZAUlEOjE3ODQxNDAwMDAwMDAwMDAwOjM0MDI4MjM2Njg0MTcxMDMw",
        "m_" + "Zq7Xy9Ab1" * 6,  # `mid` de Messenger
        "ig:msg:17841400000000000:" + "aWdfZAG1faXRlbToxOklH" * 3,
        "wa:msg:" + "0f" * 16,  # la clave con resumen de F7-13d11
        "wa:status:" + "a1" * 16 + ":delivered",
        "wa:echo:" + "9e" * 16,
        "wamid.SIMOUT000001",  # simulador
        "hist:wamid.SIMHIST1",
        "wamid.OTHER-ACCOUNT",
        "wamid.HBgM=-_.x==",
        "el campo wamid. falta",
        "error con la clave " + REDACTED,
    ],
)
def test_other_ids_and_short_simulator_wamids_stay_as_they_are(text: str) -> None:
    assert redact_text(text) == text


# Muestra de líneas reales: una por evento de la salida JSON de las pruebas del simulador y de
# WhatsApp (`test_meta_simulator*`, `test_inbound_whatsapp`, `test_whatsapp_outbound`,
# `test_coexistence_echoes`, `test_delivery_status`, `test_ingress_keyed_wamid`; 394 líneas, ninguna
# con `wamid`), sin `timestamp` ni los campos de contexto comunes.
SIMULATOR_LINES: list[dict[str, Any]] = [
    {"items": 1, "new": 1, "event": "meta.webhook.received", "level": "info",
     "logger": "apps.conversations.meta_webhook",
     "request_id": "01a257fe-7fd5-77e2-9772-6e7e4c613760"},
    {"method": "POST", "path": "/webhooks/meta/", "status_code": 200, "duration_ms": 388.0,
     "event": "http.request.completed", "level": "info", "logger": "core.http"},
    {"event": "Not Found: /api/v1/o/org-b/conversations/", "level": "warning",
     "logger": "django.request"},
    {"error": "RuntimeError", "event": "meta.webhook.process_failed", "level": "error",
     "logger": "apps.conversations.ingress"},
    {"phone_number_id": "100000000000002", "event": "meta.webhook.contact_cap",
     "level": "warning", "logger": "apps.conversations.ingress"},
    {"message_id": "01a257fe-de26-72f3-ac08-d8da2bae8df0", "event": "inbox.dispatch_gave_up",
     "level": "warning", "logger": "apps.conversations.tasks",
     "organization_id": "84ca4cf5-6e78-4cb0-b0de-f2fa04a2f0ff", "actor_type": "SYSTEM"},
    {"message_id": "01a257fe-e303-7023-ba4d-ec36285011f0",
     "event": "channel.whatsapp_send_ambiguous", "level": "warning",
     "logger": "apps.conversations.whatsapp"},
    {"channel_account_id": "01a257fe-fc15-715f-b4e5-52eec8fe8ade", "alert": None,
     "event": "meta.webhook.echo", "level": "info", "logger": "apps.conversations.inbound",
     "actor_type": "INTEGRATION"},
    {"channel_account_id": "01a257ff-0159-776b-a307-cb1c0d6477c6", "reason": "UNSUPPORTED",
     "event": "meta.webhook.echo_not_reply", "level": "info",
     "logger": "apps.conversations.commands"},
    {"event": "meta.webhook.status_unknown_message", "level": "info",
     "logger": "apps.conversations.ingress"},
]  # fmt: skip


@pytest.mark.parametrize("line", SIMULATOR_LINES, ids=lambda line: line["event"])
def test_no_false_positive_on_real_simulator_log_lines(line: dict[str, Any]) -> None:
    text = json.dumps(line)
    assert redact(line) == line and redact_text(text) == text and WAMID.search(text) is None


def test_the_pattern_is_linear_on_hostile_text() -> None:
    hostile = (
        "wamid." + "A" * 200_000,
        ("wamid." + "A" * 15 + "!") * 12_000,  # casi un `wamid`, muchas veces
        "wamid." + "%2B" * 70_000,
        ("wamid." + "Ab%2F/+" * 3 + "%3D%3") * 9_000,  # escapes mezclados y uno roto al final
        "wamid.%2" * 25_000,
        "wamid." * 35_000,
        "%" * 200_000,
        "A%2B" * 50_000,
        "=" * 200_000,
    )
    started = time.perf_counter()
    for text in hostile:
        redact_text(text)
    assert time.perf_counter() - started < 1


DATABASE = pytest.mark.usefixtures("tenant_db")


@DATABASE
def test_a_unique_violation_in_a_celery_task_leaves_no_wamid_in_logs_or_errors(
    orgs: dict[str, UUID], out: Output
) -> None:
    """El camino de la revisión de #1403: `settle_outbound` choca con `messages_external_uq`; el
    `DETAIL` de PostgreSQL lleva el valor; `celery.app.trace` lo registra en ERROR con `exc_info`
    y el reporte de errores recibe la misma excepción. Aquí, la misma violación sobre una tabla
    temporal con las columnas del índice."""
    tasks.DUPLICATED[:] = [WAMID_]
    result = tasks.duplicate_external_id.apply(kwargs={"organization_id": str(orgs["A"])})
    error = result.result
    assert isinstance(error, IntegrityError) and WAMID_ in str(error)  # el DETAIL lo lleva
    assert "external_message_id)=(" in str(error)
    trace = [r for r in out.records() if r["logger"] == "celery.app.trace"]
    assert [r["level"] for r in trace] == ["error"]
    assert "IntegrityError" in trace[0]["exception"] and HIDDEN in trace[0]["exception"]
    assert HIDDEN in trace[0]["event"]  # el texto de Celery: `…raised unexpected: <repr>`
    assert not leaks(out.text, BODY)

    event, hint = event_from_exception(error)
    assert WAMID_ in json.dumps(event, default=str)
    scrubbed = json.dumps(scrub_sentry_event(dict(event), hint), default=str)
    assert HIDDEN in scrubbed and not leaks(scrubbed, BODY)


@DATABASE
def test_a_quoted_wamid_in_a_detail_is_hidden_in_logs_and_errors(
    orgs: dict[str, UUID], out: Output
) -> None:
    """La clave antigua de la ingesta (`wa:msg:` + el `wamid` con `%XX`) en el `DETAIL`."""
    tasks.DUPLICATED[:] = [f"wa:msg:{QUOTED}"]
    error = tasks.duplicate_external_id.apply(kwargs={"organization_id": str(orgs["A"])}).result
    assert isinstance(error, IntegrityError) and QUOTED in str(error)
    event, hint = event_from_exception(error)
    scrubbed = json.dumps(scrub_sentry_event(dict(event), hint), default=str)
    assert not leaks(out.text, QUOTED, BODY) and not leaks(scrubbed, QUOTED, BODY)
    assert f"wa:msg:{HIDDEN}" in out.text and f"wa:msg:{HIDDEN}" in scrubbed
