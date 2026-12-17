"""F7-13d15 (#1404; ADR-032 §10, C-WAMID-2): el `wamid` de WhatsApp no sale en claro por los
logs ni por el reporte de errores. Es `wamid.` + base64 de un registro con el teléfono del
cliente: todo `wamid` de aquí es sintético, con la forma del ejemplo de la documentación de Meta.
"""

import base64
import json
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError, connection
from sentry_sdk.utils import event_from_exception

from apps.conversations.models import Message
from core.observability.reporting import scrub_sentry_event
from core.redaction import PATTERNS, REDACTED, WAMID, redact, redact_text
from core.tenancy.scope import tenant_scope
from tests.meta_sim.webhooks import CUSTOMER
from tests.tenancy_app import tasks
from tests.test_conversations_tables import first, message, sql, world
from tests.test_memberships import ctx
from tests.test_observability import Output, out

__all__ = ["out", "world"]  # las fixtures, para pytest
# Cabecera, teléfono, id del mensaje y relleno para que el base64 lleve `+`, `/` y `==`.
RECORD = (
    b"\x1c\x18\x0b" + CUSTOMER.encode() + b"\x15\x02\x00\x12\x18\x14" + b"3EB0SIM0000000000001"
    + b"\x00\x00\xfb\xef\xbe\xff\xff\xff\x00"
)  # fmt: skip
BODY = base64.b64encode(RECORD).decode()
WAMID_ = f"wamid.{BODY}"
URLSAFE = f"wamid.{base64.urlsafe_b64encode(RECORD).decode()}"
QUOTED = quote(WAMID_, safe="")  # la clave antigua de la ingesta (`meta_webhook._quote`)
ESCAPED = WAMID_.replace("/", "\\/")  # `\/`: la barra escapada de algunos serializadores JSON
# Las `/` de `BODY` van casi al final: con `\xff\xff\xff` en un límite de 3 bytes, `////` cae en
# mitad de la tira y una cola cortada ahí tiene más de 8 caracteres, así que `leaks` la ve.
MIDDLE = base64.b64encode(RECORD[:15] + b"\xff\xff\xff" + RECORD[15:]).decode()
WAMID_MIDDLE = f"wamid.{MIDDLE}"


def unicode_escaped(times: int, *, lower: bool = False) -> str:
    """El `wamid` con `/`, `+` y `=` como escapes `u00XX` de JSON tras `times` barras invertidas
    (`\\u002F`, `\\\\u002F`…)."""
    codes = {"/": "u002F", "+": "u002B", "=": "u003D"}
    if lower:
        codes = {c: code.lower() for c, code in codes.items()}
    return "".join("\\" * times + codes[c] if c in codes else c for c in WAMID_)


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
    assert {"-", "_"} <= set(URLSAFE) and "\\/" in ESCAPED
    assert MIDDLE[20:24] == "////" and "/" not in MIDDLE[24:60]  # 36 caracteres sin `/`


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
        # `Failing row contains (…)` sin RLS (`crm_migrator`): PostgreSQL corta cada valor a 64
        (f"contains (x, {WAMID_[:64]}..., null)", f"contains (x, {HIDDEN}..., null)"),
        (ESCAPED, HIDDEN),  # JSON con la barra escapada: `\\/`
        (f'{{"id": "{ESCAPED}"}}', f'{{"id": "{HIDDEN}"}}'),
        (WAMID_.replace("/", "\\u002f").replace("+", "\\u002B"), HIDDEN),
        (f"wamid.{BODY[:40]}/messages", HIDDEN),  # sin relleno, la ruta detrás también
        (f"{WAMID_}/messages", f"{HIDDEN}/messages"),  # el relleno corta la tira
        # La ruta se tapa solo hasta el primer carácter que no es de la tira.
        (f"wamid.{BODY[:40]}/messages.json", f"{HIDDEN}.json"),
        (f"wamid.{BODY[:40]}/messages?x=1", f"{HIDDEN}?x=1"),
    ],
)  # fmt: skip
def test_the_whole_wamid_is_hidden_in_any_text(text: str, expected: str) -> None:
    assert redact_text(text) == expected
    assert redact_text(expected) == expected  # idempotente


# F7-13d19 (#1411): la barra invertida repetida. Un JSON escapado otra vez, o el `repr` de un texto
# ya escapado (Celery: «raised unexpected: %r»), dejaba a la vista la cola tras el primer `\\/`.
@pytest.mark.parametrize(
    "text",
    [
        WAMID_.replace("/", "\\\\/"),  # `\\/`: `repr` o `json.dumps` de `\/`
        WAMID_.replace("/", "\\\\\\/"),  # `\\\/`: `json_encode` de PHP sobre `\/`
        WAMID_.replace("/", "\\" * 7 + "/"),  # cualquier número de barras
        repr(ESCAPED)[1:-1],
        json.dumps(ESCAPED)[1:-1],
        json.dumps(json.dumps(ESCAPED))[3:-3],  # sin las comillas `"\"`
        unicode_escaped(1),
        unicode_escaped(1, lower=True),
        unicode_escaped(2),
        unicode_escaped(2, lower=True),
        unicode_escaped(3),
        json.dumps(unicode_escaped(1))[1:-1],
        repr(unicode_escaped(2, lower=True))[1:-1],
    ],
)  # fmt: skip
def test_a_wamid_escaped_more_than_once_is_hidden_whole(text: str) -> None:
    assert text != WAMID_ and "\\" in text
    assert redact_text(text) == HIDDEN
    assert redact_text(HIDDEN) == HIDDEN


@pytest.mark.parametrize("escape", ["\\\\u002B", "\\\\u002b", "\\\\u003D", "\\\\u003d"])
def test_plus_and_equals_escaped_twice_in_either_case_do_not_cut_the_wamid(escape: str) -> None:
    """`+` y `=` en mayúsculas y minúsculas, cada uno en medio de la tira: la cola también."""
    text = f"wamid.{BODY[:20]}{escape}{BODY[20:40]} fin"
    assert redact_text(text) == f"{HIDDEN} fin"


def test_a_twice_escaped_wamid_in_a_celery_repr_leaves_no_piece_visible() -> None:
    """El texto de Celery: `…raised unexpected: %r` de una excepción cuyo mensaje lleva un JSON
    con la barra escapada (y el mismo JSON escapado otra vez)."""
    middle = WAMID_MIDDLE.replace("/", "\\/")
    payload = json.dumps(
        {"id": ESCAPED, "again": json.dumps({"id": unicode_escaped(1)}), "middle": middle}
    )
    for value in (
        f"Task x raised unexpected: {ValueError(payload)!r}",
        repr(repr(ValueError(payload))),
        json.dumps({"exception": repr(ValueError(payload))}),
    ):
        text = redact_text(value)
        assert not leaks(text, BODY, MIDDLE, ESCAPED, unicode_escaped(1)) and HIDDEN in text
        assert text.count(HIDDEN) == value.count("wamid.") == 3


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
        "wamid." + "\\u003c" * 20,  # solo los escapes de `/`, `+` y `=` cuentan
        "wamid." + "\\\\u0041" * 20,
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
        "wamid." + "\\/" * 70_000,
        ("wamid." + "Ab\\/\\u002f%2B+" * 3 + "\\u002") * 6_000,  # JSON y `%XX`, uno roto
        "wamid.\\" * 25_000,
        "\\" * 200_000,
    )
    started = time.perf_counter()
    for text in hostile:
        redact_text(text)
    assert time.perf_counter() - started < 3  # margen para un runner de CI cargado


def test_runs_of_backslashes_that_do_not_close_stay_linear() -> None:
    """El peor caso de `\\+` dentro del grupo repetido: muchos `wamid.`, cada uno con una tira
    larga de barras invertidas que no acaba en `/` ni en `u00…` (cerca de 1 MB por caso). Y 15
    `/` sin cerrar: con `\\*` en lugar de `\\+`, la rama del escape se solaparía con la clase en
    `/` y cada `wamid.` probaría 2^15 caminos."""
    hostile = (
        ("wamid." + "/" * 15 + "!") * 1_000,
        ("wamid." + "\\" * 1_000 + "!") * 1_000,
        ("wamid." + "\\" * 1_000 + "u00") * 1_000,  # escape a medias
        ("wamid." + "\\" * 1_000 + "u002") * 1_000,
        ("wamid." + "Ab" * 7 + "\\" * 1_000 + "u003") * 1_000,  # 14 piezas buenas, luego nada
        ("wamid." + ("\\" * 60 + "/") * 15 + "\\" * 1_000 + "=") * 900,  # 15 y una a medias
        "wamid." + "\\" * 10_000 + "!",
        "wamid." + "\\" * 1_000_000,
        ("\\" * 999 + "wamid.") * 1_000,
    )
    assert all(len(text) > 10_000 for text in hostile)
    for text in hostile:
        started = time.perf_counter()
        assert redact_text(text) == text  # ninguna tiene 16 piezas
        assert time.perf_counter() - started < 2  # margen para un runner de CI cargado


DATABASE = pytest.mark.usefixtures("tenant_db")


@DATABASE
def test_a_unique_violation_in_a_celery_task_leaves_no_wamid_in_logs_or_errors(
    orgs: dict[str, UUID], out: Output
) -> None:
    """Un error de la base cuyo texto lleva el `wamid`, en una tarea de Celery: `celery.app.trace`
    lo registra en ERROR con `exc_info` y el reporte de errores recibe la misma excepción. La
    tabla temporal no tiene RLS, así que el `DETAIL` lleva el valor: hace de contexto sin RLS
    (superusuario, `crm_migrator`, una tabla sin RLS). En `messages`, con `crm_app`, PostgreSQL no
    lo pone (prueba siguiente)."""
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
    """La clave antigua de la ingesta (`wa:msg:` + el `wamid` con `%XX`) en el `DETAIL` de una
    tabla sin RLS."""
    tasks.DUPLICATED[:] = [f"wa:msg:{QUOTED}"]
    error = tasks.duplicate_external_id.apply(kwargs={"organization_id": str(orgs["A"])}).result
    assert isinstance(error, IntegrityError) and QUOTED in str(error)
    event, hint = event_from_exception(error)
    scrubbed = json.dumps(scrub_sentry_event(dict(event), hint), default=str)
    assert not leaks(out.text, QUOTED, BODY) and not leaks(scrubbed, QUOTED, BODY)
    assert f"wa:msg:{HIDDEN}" in out.text and f"wa:msg:{HIDDEN}" in scrubbed


def collided(org: UUID, write: Any) -> IntegrityError:
    with tenant_scope(ctx(org)), pytest.raises(IntegrityError) as caught:
        write()
    return caught.value


@DATABASE
def test_with_crm_app_postgresql_leaves_the_wamid_out_of_the_detail_of_messages(
    world: SimpleNamespace,
) -> None:
    """`messages` tiene RLS con FORCE y `crm_app` no tiene BYPASSRLS: PostgreSQL omite los valores
    de la clave en el `DETAIL` de `messages_external_uq`. Lo fija en nuestra versión, en el
    `INSERT` de un entrante repetido y en el `UPDATE` de `settle_outbound` (`commands.py`)."""
    assert connection.cursor().connection.info.server_version >= 180000
    convo = first(world)
    message(world.a, convo, external_message_id=WAMID_)
    out = {"direction": "OUTBOUND", "sender_type": "USER", "sender_user_id": world.ana.pk,
           "delivery_status": "QUEUED"}  # fmt: skip
    pk = message(world.a, convo, **out).pk
    sql(world.a, "UPDATE messages SET delivery_status = 'SENDING' WHERE id = %s", [pk])
    errors = [
        collided(world.a, lambda: Message.objects.create(
            direction="INBOUND", sender_type="CONTACT", body="Hola", conversation_id=convo.pk,
            channel_account_id=convo.channel_account_id, external_message_id=WAMID_,
        )),
        collided(world.a, lambda: Message.objects.filter(
            pk=pk, delivery_status="SENDING"
        ).update(external_message_id=WAMID_)),
    ]  # fmt: skip
    for error in errors:
        diag = error.__cause__.diag  # type: ignore[union-attr]
        assert diag.constraint_name == "messages_external_uq"
        assert diag.message_detail is None and "DETAIL" not in str(error)
        assert not leaks(str(error), BODY) and "Key (" not in str(error)
