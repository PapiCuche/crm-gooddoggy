"""F7-13c: el simulador de Meta para la coexistencia (`tests.meta_sim.coexistence` y el alta en
`FakeGraph`, ADR-032 §11). Sin red ni base de datos."""

import json
import re
from typing import Any
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from urllib3.exceptions import ProtocolError

from apps.conversations import meta_webhook
from core import http
from tests.meta_sim import GRAPH_VERSION, coexistence, transport, webhooks
from tests.meta_sim.graph import CODES, SIGNUP_ERRORS, SYNC_TYPES, TEST_TOKEN, FakeGraph
from tests.meta_sim.social import APP_ID
from tests.meta_sim.webhooks import BSUID, CUSTOMER, DISPLAY_NUMBER, PHONE_NUMBER_ID, WABA_ID

ALLOWED = override_settings(HTTP_ALLOWED_HOSTS=[transport.GRAPH_HOST])
BASE = f"https://{transport.GRAPH_HOST}/{GRAPH_VERSION}"
AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}
SECRET = override_settings(META_APP_SECRETS=[webhooks.TEST_APP_SECRET])


def change(sent: webhooks.Delivery) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """(entrada, `field`, `value`) del único cambio de un cuerpo de coexistencia."""
    (entry,) = sent.json["entry"]
    (found,) = entry["changes"]
    assert sent.json["object"] == "whatsapp_business_account"
    return entry, found["field"], found["value"]


# --- firma y lo que el webhook de hoy acepta -------------------------------------------------


@SECRET
@pytest.mark.parametrize("name", sorted(coexistence.catalogue()))
def test_each_shape_is_signed_like_meta_and_the_real_webhook_verifies_it(name: str) -> None:
    sent = coexistence.catalogue()[name]
    header = sent.headers[webhooks.SIGNATURE_HEADER]
    assert header == webhooks.sign(sent.body) and sent.body.isascii()
    assert meta_webhook.signed(header, sent.body)  # el mismo HMAC que verifica el webhook
    assert not meta_webhook.signed(header, sent.body + b" ")
    with override_settings(META_APP_SECRETS=["otro-secreto-de-prueba"]):
        assert not meta_webhook.signed(header, sent.body)
    parsed = meta_webhook.parse(sent.body)  # bien formado: su ítem de la coexistencia (F7-13f)
    _, field, value = change(sent)
    kind, prefix = {"smb_message_echoes": ("echo", "echo"), "history": ("history", "history"),
                    "smb_app_state_sync": ("contact_sync", "contact"),
                    "account_update": ("account", "account_update")}[field]  # fmt: skip
    assert parsed.rejected == [] and len(parsed.items) == 1 and isinstance(value, dict)
    assert parsed.items[0].kind.startswith(kind) and parsed.items[0].key.startswith(f"wa:{prefix}:")


def test_the_three_numbered_fields_carry_the_number_and_account_update_does_not() -> None:
    for name, sent in coexistence.catalogue().items():
        entry, field, value = change(sent)
        if field == "account_update":
            assert "metadata" not in value and "messaging_product" not in value, name
            assert entry["time"] == coexistence.AT
            continue
        assert field in ("smb_message_echoes", "history", "smb_app_state_sync"), name
        assert entry["id"] == WABA_ID and value["messaging_product"] == "whatsapp"
        assert value["metadata"] == {
            "display_phone_number": DISPLAY_NUMBER, "phone_number_id": PHONE_NUMBER_ID
        }  # fmt: skip


# --- ecos ------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", coexistence.ECHO_KINDS)
def test_an_echo_comes_from_the_business_number_with_its_type_object(kind: str) -> None:
    _, field, value = change(coexistence.echoes(coexistence.echo(kind)))
    (echo,) = value["message_echoes"]
    assert field == "smb_message_echoes" and echo["type"] == kind and kind in echo
    assert (echo["from"], echo["to"], echo["to_user_id"]) == (DISPLAY_NUMBER, CUSTOMER, BSUID)
    assert echo["id"].startswith("wamid.") and echo["timestamp"].isdigit()
    assert value["contacts"] == [{"user_id": BSUID, "wa_id": CUSTOMER}]
    if kind in ("image", "video", "document"):
        assert echo[kind]["id"].isdigit() and echo[kind]["mime_type"].startswith(
            {"image": "image/", "video": "video/", "document": "application/"}[kind]
        )


def test_edit_and_revoke_point_at_the_original_message() -> None:
    edit = coexistence.echo("edit", target="wamid.SIMECHO000100", body="Precio corregido")
    revoke = coexistence.echo("revoke", target="wamid.SIMECHO000101")
    assert edit["edit"]["original_message_id"] == "wamid.SIMECHO000100"
    assert edit["edit"]["message"]["type"] == "image"
    assert edit["edit"]["message"]["image"]["caption"] == "Precio corregido"
    assert revoke["revoke"] == {"original_message_id": "wamid.SIMECHO000101"}
    with pytest.raises(ValueError, match="no envía"):
        coexistence.echo("sticker")


def test_an_echo_to_a_customer_without_phone_has_only_the_bsuid() -> None:
    _, _, value = change(coexistence.catalogue()["echo_no_phone"])
    (echo,) = value["message_echoes"]
    assert "to" not in echo and echo["to_user_id"] == BSUID
    assert value["contacts"] == [{"user_id": BSUID, "profile": {"username": "cliente.sim"}}]


# --- historial -------------------------------------------------------------------------------


def test_a_history_chunk_has_phase_order_progress_and_threads_without_to() -> None:
    _, field, value = change(coexistence.catalogue()["history"])
    (chunk,) = value["history"]
    assert field == "history"
    assert chunk["metadata"] == {"phase": 0, "chunk_order": 1, "progress": 100}
    (thread,) = chunk["threads"]
    assert thread["id"] == CUSTOMER and thread["context"] == {"user_id": BSUID, "wa_id": CUSTOMER}
    asked, answered = thread["messages"]
    assert (asked["from"], asked["from_user_id"]) == (CUSTOMER, BSUID)
    assert answered["from"] == DISPLAY_NUMBER and "from_user_id" not in answered
    assert all("to" not in m and m["timestamp"].isdigit() for m in thread["messages"])
    assert [m["history_context"]["status"] for m in thread["messages"]] == ["READ", "DELIVERED"]


def test_history_without_phone_and_a_media_placeholder() -> None:
    catalogue = coexistence.catalogue()
    (thread,) = change(catalogue["history_no_phone"])[2]["history"][0]["threads"]
    assert "id" not in thread
    assert thread["context"] == {"user_id": BSUID, "username": "cliente.sim"}
    assert "from" not in thread["messages"][0] and thread["messages"][0]["from_user_id"] == BSUID
    (media,) = change(catalogue["history_media"])[2]["history"][0]["threads"][0]["messages"]
    assert media["type"] == "media_placeholder" and set(media) == {
        "from", "from_user_id", "id", "timestamp", "type", "history_context",
    }  # fmt: skip
    for status in coexistence.STATUSES:
        assert coexistence.said("x", wamid="wamid.SIMHIST1", status=status)
    with pytest.raises(ValueError):
        coexistence.said("x", wamid="wamid.SIMHIST1", status="read")  # Meta: en mayúsculas


def test_chunks_arrive_out_of_order_and_repeated_with_the_same_signed_body() -> None:
    sent = coexistence.phased()
    meta = [change(s)[2]["history"][0]["metadata"] for s in sent]
    arrival = [(m["phase"], m["chunk_order"]) for m in meta]
    assert arrival == [(1, 2), (0, 1), (1, 1), (1, 1), (2, 1)] and arrival != sorted(arrival)
    assert sent[2].body == sent[3].body and sent[2].headers == sent[3].headers  # el reintento
    assert [m["progress"] for m in meta][-1] == 100 and max(m["progress"] for m in meta[:-1]) < 100
    wamids = [
        m["id"] for s in sent[:3] + sent[4:]
        for t in change(s)[2]["history"][0]["threads"] for m in t["messages"]
    ]  # fmt: skip
    assert len(wamids) == len(set(wamids))  # solo el trozo repetido repite ids


@SECRET
def test_a_large_chunk_is_close_to_three_megabytes_and_fits_the_webhook() -> None:
    sent = coexistence.large()
    assert 2_900_000 <= len(sent.body) <= meta_webhook.BODY_MAX
    threads = change(sent)[2]["history"][0]["threads"]
    assert sum(len(t["messages"]) for t in threads) > 10_000  # miles de mensajes en un webhook
    assert meta_webhook.signed(sent.headers[webhooks.SIGNATURE_HEADER], sent.body)
    assert meta_webhook.parse(sent.body).rejected == []
    assert len(coexistence.large(3_200_000).body) > meta_webhook.BODY_MAX  # y uno que no cabe


def test_a_declined_history_carries_only_the_error_2593109() -> None:
    _, field, value = change(coexistence.declined())
    (only,) = value["history"]
    (error,) = only["errors"]
    assert field == "history" and set(only) == {"errors"}
    assert error["code"] == coexistence.DECLINED == 2593109
    assert error["title"] == error["message"] and error["error_data"]["details"]


# --- libreta y cuenta ------------------------------------------------------------------------


def test_contact_add_remove_and_without_phone() -> None:
    catalogue = coexistence.catalogue()
    rows = {n: change(catalogue[n])[2]["state_sync"][0] for n in catalogue if "contact" in n}
    added, removed, no_phone = rows["contact_add"], rows["contact_remove"], rows["contact_no_phone"]
    assert added["type"] == "contact" and added["action"] == "add"
    assert added["contact"] == {
        "full_name": "Cliente Libreta", "first_name": "Cliente", "user_id": BSUID,
        "phone_number": CUSTOMER,
    }  # fmt: skip
    assert removed["action"] == "remove" and removed["contact"] == {
        "user_id": BSUID, "phone_number": CUSTOMER,
    }  # fmt: skip
    assert no_phone["contact"] == {
        "full_name": "Cliente Libreta", "first_name": "Cliente", "user_id": BSUID,
        "username": "cliente.sim",
    }  # fmt: skip
    assert added["metadata"]["timestamp"].isdigit()
    with pytest.raises(ValueError):
        coexistence.contact("edit")


@pytest.mark.parametrize("event", coexistence.ACCOUNT_EVENTS)
def test_each_account_event_has_meta_shape(event: str) -> None:
    entry, field, value = change(coexistence.account(event))
    assert field == "account_update" and value["event"] == event
    if event.startswith("PARTNER_"):
        assert entry["id"] == coexistence.PARTNER_BUSINESS_ID
        assert value["waba_info"] == {
            "waba_id": WABA_ID, "owner_business_id": coexistence.OWNER_BUSINESS_ID,
        }  # fmt: skip
    else:
        assert entry["id"] == WABA_ID and value == {"event": event}


def test_only_partner_removed_carries_a_valid_disconnection_info() -> None:
    _, _, value = change(coexistence.catalogue()["partner_removed_by_phone"])
    assert value["disconnection_info"] == {"reason": "ACCOUNT_DISCONNECTED", "initiated_by": "USER"}
    assert "disconnection_info" not in change(coexistence.account("PARTNER_REMOVED"))[2]
    for event, reason, by in (
        ("PARTNER_ADDED", "PRIMARY_INACTIVITY", "SYSTEM"),
        ("PARTNER_REMOVED", "INVENTADO", "SYSTEM"),
        ("PARTNER_REMOVED", "PRIMARY_INACTIVITY", "ADMIN"),
        ("PARTNER_REMOVED", None, "SYSTEM"),
    ):
        with pytest.raises(ValueError):
            coexistence.account(event, reason=reason, initiated_by=by)
    with pytest.raises(ValueError):
        coexistence.account("ACCOUNT_DELETED")


def test_every_number_and_id_in_the_fixtures_is_a_simulator_one() -> None:
    """Repo público: ningún teléfono ni id real; solo los ficticios y evidentes del simulador."""
    bodies = b"".join(s.body for s in coexistence.catalogue().values())
    long_numbers = set(re.findall(rb"(?<![\w.])\d{8,}(?![\w])", bodies))
    phones = {DISPLAY_NUMBER.encode(), CUSTOMER.encode()}
    real = [
        n for n in long_numbers
        if n not in phones and not n.startswith(b"10000000000000")  # los ids del simulador
        and not (len(n) == 10 and n[:4] in (b"1699", b"1700"))  # las marcas de tiempo
        and n.strip(b"0")  # el `sha256` de ceros
    ]  # fmt: skip
    assert real == [] and len(long_numbers) > 3


# --- Graph API falsa: el alta -----------------------------------------------------------------


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> FakeGraph:
    fake = FakeGraph()
    transport.install(monkeypatch, fake)
    return fake


def call(method: str, path: str, payload: Any = None, headers: dict[str, str] | None = AUTH) -> Any:
    return http.request(method, f"{BASE}/{path}", headers=headers, json=payload)


def exchange(code: str, **override: str) -> Any:
    query = {"client_id": APP_ID, "client_secret": webhooks.TEST_APP_SECRET, "code": code}
    return call("GET", "oauth/access_token?" + urlencode(query | override), headers=None)


def error_of(response: Any) -> tuple[int, int, int | None]:
    error = json.loads(response.data)["error"]
    return response.status, error["code"], error.get("error_subcode")


def sync(kind: str, number: str = PHONE_NUMBER_ID) -> Any:
    return call(
        "POST", f"{number}/smb_app_data", {"messaging_product": "whatsapp", "sync_type": kind}
    )


def expected(name: str) -> tuple[int, int, int | None]:
    return SIGNUP_ERRORS[name][:3]


@ALLOWED
def test_a_valid_code_is_exchanged_once_for_the_business_token(graph: FakeGraph) -> None:
    response = exchange("sim-code-valid")
    assert response.status == 200
    assert json.loads(response.data) == {"access_token": TEST_TOKEN, "token_type": "bearer"}
    assert error_of(exchange("sim-code-valid")) == expected("code_used") == (400, 100, 36009)
    assert error_of(exchange("sim-code-expired")) == expected("code_expired")
    assert error_of(exchange("sim-code-unknown")) == expected("code_invalid")
    assert graph.codes == CODES | {"sim-code-valid": "used"} and CODES["sim-code-valid"] == "valid"


@ALLOWED
def test_the_exchange_needs_our_app_id_and_secret_and_never_spends_the_code(
    graph: FakeGraph,
) -> None:
    for wrong in ({"client_secret": "otro"}, {"client_id": "100000000000999"}):
        assert error_of(exchange("sim-code-valid", **wrong)) == expected("client")
    response = call("GET", "oauth/access_token?code=sim-code-valid&code=x", headers=None)
    assert error_of(response) == expected("client")
    assert graph.codes["sim-code-valid"] == "valid" and exchange("sim-code-valid").status == 200


@ALLOWED
def test_the_exchange_follows_the_script_and_only_a_lost_reply_spends_the_code(
    graph: FakeGraph,
) -> None:
    graph.then("cut", "server", "rate_limit")
    with pytest.raises(ProtocolError):
        exchange("sim-code-valid")  # cortada antes de llegar: el código sigue valiendo
    assert exchange("sim-code-valid").status == 500
    assert error_of(exchange("sim-code-valid"))[1] == 130429
    assert graph.codes["sim-code-valid"] == "valid" and not graph.script
    graph.then("cut_after")
    with pytest.raises(ProtocolError):
        exchange("sim-code-valid")  # Meta lo gastó y la respuesta se perdió
    assert error_of(exchange("sim-code-valid")) == expected("code_used")
    assert not graph.script and call("POST", f"{WABA_ID}/subscribed_apps").status == 200


@ALLOWED
def test_subscribing_the_app_to_the_waba(graph: FakeGraph) -> None:
    response = call("POST", f"{WABA_ID}/subscribed_apps")
    assert response.status == 200 and json.loads(response.data) == {"success": True}
    assert graph.subscribed == [WABA_ID]
    assert error_of(call("POST", "100000000000999/subscribed_apps"))[1] == 100
    assert call("POST", f"{WABA_ID}/subscribed_apps", headers={}).status == 401
    graph.then("server", "cut_after")
    assert call("POST", f"{WABA_ID}/subscribed_apps").status == 500
    with pytest.raises(ProtocolError):
        call("POST", f"{WABA_ID}/subscribed_apps")
    assert graph.subscribed == [WABA_ID, WABA_ID]  # el corte llegó después de suscribir


@ALLOWED
def test_each_sync_runs_once_and_the_second_request_of_a_type_fails(graph: FakeGraph) -> None:
    graph.on_biz_app.add(PHONE_NUMBER_ID)
    first = json.loads(sync("smb_app_state_sync").data)
    assert first == {"messaging_product": "whatsapp", "request_id": "SIMSYNC000001"}
    assert json.loads(sync("history").data)["request_id"] == "SIMSYNC000002"
    for kind in SYNC_TYPES:
        assert error_of(sync(kind)) == expected("sync_repeated")
    assert graph.syncs == [(PHONE_NUMBER_ID, "smb_app_state_sync"), (PHONE_NUMBER_ID, "history")]


@ALLOWED
def test_a_sync_whose_reply_is_lost_still_counts_as_requested(graph: FakeGraph) -> None:
    graph.on_biz_app.add(PHONE_NUMBER_ID)
    graph.then("server", "cut_after")
    assert sync("history").status == 500 and graph.syncs == []  # rechazada: se puede repetir
    with pytest.raises(ProtocolError):
        sync("history")
    assert error_of(sync("history")) == expected("sync_repeated")  # el caso ambiguo de §2.6


@ALLOWED
def test_a_sync_off_the_app_after_24_hours_or_malformed_fails(graph: FakeGraph) -> None:
    assert error_of(sync("history")) == expected("not_on_biz_app")
    graph.on_biz_app.add(PHONE_NUMBER_ID)
    graph.sync_open = False
    assert error_of(sync("smb_app_state_sync")) == expected("sync_expired")
    graph.sync_open = True
    payload: Any
    for payload in ({"sync_type": "history"}, {"messaging_product": "whatsapp"},
                    {"messaging_product": "whatsapp", "sync_type": "contacts"}, []):  # fmt: skip
        assert error_of(call("POST", f"{PHONE_NUMBER_ID}/smb_app_data", payload))[1] == 100
    assert error_of(sync("history", "100000000000999"))[1] == 100
    assert call("POST", f"{PHONE_NUMBER_ID}/smb_app_data", headers={}).status == 401
    assert graph.syncs == []


@ALLOWED
def test_is_on_biz_app_in_and_out_of_coexistence(graph: FakeGraph) -> None:
    path = f"{PHONE_NUMBER_ID}?fields=is_on_biz_app,platform_type"
    out = json.loads(call("GET", path).data)
    assert (out["is_on_biz_app"], out["platform_type"]) == (False, "CLOUD_API")
    graph.on_biz_app.add(PHONE_NUMBER_ID)
    found = json.loads(call("GET", path).data)
    assert (found["id"], found["is_on_biz_app"], found["platform_type"]) == (
        PHONE_NUMBER_ID, True, "CLOUD_API",
    )  # fmt: skip
    assert "is_on_biz_app" not in json.loads(call("GET", PHONE_NUMBER_ID).data)  # solo si se pide
