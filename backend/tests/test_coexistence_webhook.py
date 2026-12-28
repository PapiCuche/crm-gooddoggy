"""F7-13f (ADR-032 §3, §10): el webhook acepta los campos de la coexistencia, los enruta solo a la
organización dueña del número o del WABA y confirma con la Graph API (falsa) una desconexión desde
el teléfono antes de cambiar la cuenta. PostgreSQL real con `crm_app`; nada llama a Meta."""

import logging
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.core import mail as django_mail
from django.db import IntegrityError, connection
from django.utils import timezone

from apps.conversations import accounts, credentials, ingress, meta_webhook, tasks
from apps.conversations import graph as graph_api
from apps.conversations.meta_webhook import BODY_MAX, parse
from apps.conversations.models import ChannelAccount
from core.ids import new_id
from core.tenancy.scope import tenant_scope
from tests.factories import make_user
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.graph import TEST_TOKEN, FakeGraph
from tests.meta_sim.webhooks import BSUID, CUSTOMER, PHONE_NUMBER_ID, WABA_ID, deliver, encode
from tests.test_authorization import give
from tests.test_channel_health import OLD, read
from tests.test_memberships import ctx, join
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import force, rows
from tests.test_whatsapp_outbound import graph

__all__ = ["channel", "graph"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
OTHER_WABA, OTHER_NUMBER = "100000000000007", "100000000000008"
NUMBERED = ("echo_text", "history", "history_declined", "contact_add")
GONE = ("partner_removed", "partner_removed_by_phone", "account_offboarded")
COUNTS = (
    "SELECT (SELECT count(*) FROM messages), (SELECT count(*) FROM contacts),"
    " (SELECT count(*) FROM conversations)"
)


@pytest.fixture
def world(orgs: dict[str, UUID], graph: FakeGraph, settings: Any) -> SimpleNamespace:
    """A y B; vera gestiona los canales de A. El número de A está en la app del teléfono."""
    settings.APP_ORIGIN = "https://crm.example"
    vera = make_user(email="vera@example.com")
    give(orgs["A"], join(orgs["A"], vera).pk, {"channels.manage": None})
    graph.on_biz_app.add(PHONE_NUMBER_ID)
    return SimpleNamespace(a=orgs["A"], b=orgs["B"], graph=graph)


def account(org: UUID, number: str = PHONE_NUMBER_ID, waba: str = WABA_ID, **over: Any) -> UUID:
    """Una cuenta de WhatsApp `CONNECTED` con su token cifrado (`CLOUD_API` por omisión)."""
    mine = new_id()
    fields = {"status": "CONNECTED", "quality_rating": "GREEN", "last_healthcheck_at": OLD}
    with tenant_scope(ctx(org)) as tenant:
        stored = credentials.store(tenant, mine, TEST_TOKEN)
        ChannelAccount.objects.create(
            id=mine, platform="WHATSAPP", name="WA", credential_id=stored.pk,
            external_account_id=number, external_parent_id=waba, **fields | over,
        )  # fmt: skip
    return mine


def coex(org: UUID, number: str = PHONE_NUMBER_ID, waba: str = WABA_ID, **over: Any) -> UUID:
    """Con `history_sync_state` o `contacts_sync_state`, nace `NOT_REQUESTED` y llega por sus pasos
    (la guardia de la `0082`, F7-13d2)."""
    now, wanted = (
        timezone.now(),
        {k: over.pop(f"{k}_sync_state", None) for k in ("history", "contacts")},
    )
    mine = account(org, number, waba, connection_mode="COEXISTENCE", coexistence_onboarded_at=now,
                   **over)  # fmt: skip
    with tenant_scope(ctx(org)), connection.cursor() as cursor:
        for kind, state in wanted.items():
            ask(cursor.execute, kind, state or "NOT_REQUESTED", f"id = '{mine}'")
    return mine


def ask(execute: Any, kind: str = "history", state: str = "REQUESTED", where: str = "TRUE") -> None:
    """Lleva las cuentas `NOT_REQUESTED` a `state` por pasos que la guardia admite; `REQUESTED`,
    con quién y cuándo, como la tarea de F7-13d2."""
    path = {"NOT_REQUESTED": (), "IN_PROGRESS": ("REQUESTED", "IN_PROGRESS"),
            "COMPLETE": ("REQUESTED", "COMPLETE")}.get(state, (state,))  # fmt: skip
    if (kind, state) == ("history", "DECLINED"):  # solo de una petición
        path = ("REQUESTED", "DECLINED")
    was = "NOT_REQUESTED"
    for step in path:
        stamp = f", {kind}_sync_requested_by = gen_random_uuid(), {kind}_sync_requested_at = now()"
        sets = f"{kind}_sync_state = %s{stamp * (step == 'REQUESTED')}"
        execute(f"UPDATE channel_accounts SET {sets} WHERE {kind}_sync_state = %s AND {where}",  # noqa: S608
                [step, was])  # fmt: skip
        was = step


def events(migrator: DB) -> list[str]:
    found = migrator.execute("SELECT event_type FROM outbox_events ORDER BY occurred_at, id")
    return [row[0] for row in found.fetchall()]


def state(org: UUID, pk: UUID) -> tuple[str, str | None]:
    found = read(org, pk)
    return found.status, found.status_detail


RECEIVED = SimpleNamespace(time=lambda: 1765000000.9)  # la hora de recepción (F7-13d3)


def ignored(migrator: DB) -> list[tuple[str, str]]:
    return sorted((r["status"], r["ignored_reason"]) for r in rows(migrator).values())


# --- El esquema: un ítem por eco, por trozo, por contacto y por evento; lo malo, solo ---------


def test_every_coexistence_shape_becomes_its_item_with_its_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(meta_webhook, "time", RECEIVED)  # sin `entry.time`
    found = {name: parse(sent.body).items for name, sent in sim.catalogue().items()}
    assert [(i.kind, i.key) for i in found["echo_text"]] == [
        ("echo", webhooks.key("echo", "wamid.SIMECHO000001"))
    ]
    (chunk,) = found["history"]
    assert chunk.kind == "history" and chunk.key.startswith(f"wa:history:{PHONE_NUMBER_ID}:0:1:")
    assert found["history_declined"][0].key == f"wa:history:{PHONE_NUMBER_ID}:declined:1765000000"
    (book,) = found["contact_add"]
    assert book.kind == "contact_sync" and book.key.endswith(f":add:{sim.AT}")
    assert book.key.startswith(f"wa:contact:{PHONE_NUMBER_ID}:")  # por número (ADR-040)
    assert BSUID not in book.key and book.key != found["contact_remove"][0].key  # resumido
    for name in ("partner_added", "partner_removed", "account_offboarded", "account_reconnected"):
        (event,) = found[name]  # el WABA de `waba_info`, nunca la cartera del socio
        assert (event.kind, event.waba_id, event.phone_number_id) == ("account", WABA_ID, None)
        assert event.key.startswith(f"wa:account_update:{WABA_ID}:{sim.AT}:")
    for name in NUMBERED:
        assert {(i.waba_id, i.phone_number_id) for i in found[name]} == {(WABA_ID, PHONE_NUMBER_ID)}


def test_a_partner_event_without_waba_info_is_dropped_never_routed_by_the_partner_entry() -> None:
    value: dict[str, Any] = {"event": "PARTNER_REMOVED"}  # `entry.id` = un WABA: no cuenta
    body = {
        "object": "whatsapp_business_account",
        "entry": [{"id": WABA_ID, "changes": [{"field": "account_update", "value": value}]}],
    }
    assert parse(encode(body)) == meta_webhook.Parsed([], ["waba_info"])
    value["waba_info"] = {"waba_id": "no-es-un-id"}
    assert parse(encode(body)).items == []
    value |= {"event": "VERIFIED_ACCOUNT"}  # lo que no es de la coexistencia sigue como hoy
    assert [i.kind for i in parse(encode(body)).items] == ["other"]


def test_a_bad_item_is_discarded_alone_and_the_rest_of_the_change_still_counts() -> None:
    good = sim.chunk(sim.conversation(1))
    bad_phase = sim.chunk(sim.conversation(2), phase=3)
    flag = sim.chunk(sim.conversation(3)) | {"metadata": {"phase": True, "chunk_order": 1,
                                                          "progress": 1}}  # fmt: skip
    parsed = parse(sim.history(good, bad_phase, flag, "x").body)  # type: ignore[arg-type]
    assert [i.kind for i in parsed.items] == ["history"] and len(parsed.rejected) == 3
    edited = sim.contact() | {"action": "edit"}
    anonymous = sim.contact() | {"contact": {"full_name": "Sin id"}}
    parsed = parse(sim.contacts(edited, anonymous, sim.contact("remove")).body)
    assert [i.key.split(":")[4] for i in parsed.items] == ["remove"] and len(parsed.rejected) == 2
    parsed = parse(sim.echoes(sim.echo(wamid=" spaced"), sim.echo(wamid="wamid.OK")).body)
    assert [i.key for i in parsed.items] == [
        webhooks.key("echo", "wamid.OK")
    ] and parsed.rejected == ["mid"]
    media = sim.signed("history", sim.numbered(messages=[{"id": "x"}]))  # D-COEX-10: fuera
    assert parse(media.body) == meta_webhook.Parsed([], ["history"])


def test_a_list_over_its_cap_stores_nothing_and_asks_meta_to_retry(
    monkeypatch: pytest.MonkeyPatch, migrator: DB
) -> None:
    monkeypatch.setattr(meta_webhook, "MAX_ROWS", 2)
    many = sim.echoes(*(sim.echo(wamid=f"wamid.E{n}") for n in range(3)))
    assert post(many).status_code == 503 and rows(migrator) == {}


def test_a_signed_three_megabyte_history_chunk_is_accepted_and_a_larger_body_is_413(
    migrator: DB,
) -> None:
    near = sim.large(BODY_MAX - 200_000)
    assert len(near.body) <= BODY_MAX and post(near).status_code == 200
    assert [r["kind"] for r in rows(migrator).values()] == ["history"]  # un ítem por trozo
    assert post(deliver(near.body + b" " * (BODY_MAX - len(near.body) + 1))).status_code == 413


# --- El enrutado de ecos, historial y contactos -----------------------------------------------


@pytest.mark.parametrize("name", NUMBERED)
def test_a_signed_event_for_another_orgs_number_writes_nothing_and_alerts(
    name: str, world: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    """El número es de B, con otro WABA; el evento trae el WABA de A (que A usa en otro número)."""
    mine = coex(world.a, OTHER_NUMBER)
    theirs = coex(world.b, waba=OTHER_WABA)
    caplog.set_level(logging.INFO)
    assert post(sim.catalogue()[name]).status_code == 200
    assert ingress.process() == {"IGNORED": 1}
    assert ignored(migrator) == [("IGNORED", "WABA_MISMATCH")]
    assert "meta.webhook.waba_mismatch" in caplog.text and str(theirs) in caplog.text
    assert migrator.execute(COUNTS).fetchone() == (0, 0, 0) and events(migrator) == []
    assert state(world.a, mine) == state(world.b, theirs) == ("CONNECTED", None)
    for private in (BSUID, CUSTOMER, "Desde el teléfono", "Pregunta"):
        assert private not in caplog.text, private


@pytest.mark.parametrize("name", NUMBERED)
def test_an_unknown_number_or_a_cloud_api_account_ignores_the_item(
    name: str, world: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    post(sim.catalogue()[name])
    assert ingress.process() == {"IGNORED": 1}  # sin cuenta: lo mismo que una de otra org
    assert ignored(migrator) == [("IGNORED", "UNKNOWN_NUMBER")]
    plain = account(world.a)  # `CLOUD_API`: un eco aquí no puede ser de la app del teléfono
    migrator.execute("DELETE FROM webhook_ingress")
    post(sim.catalogue()[name])
    assert ingress.process() == {"IGNORED": 1} and "meta.webhook.not_coexistence" in caplog.text
    assert [r["ignored_reason"] for r in rows(migrator).values()] == ["NOT_COEXISTENCE"]
    assert migrator.execute(COUNTS).fetchone() == (0, 0, 0) and state(world.a, plain)[0] == (
        "CONNECTED"
    )


@pytest.mark.parametrize("name", ("echo_no_phone",))  # sin teléfono: #1344 (la libreta: F7-13i)
def test_a_routed_coexistence_item_waits_for_its_processor_and_is_never_lost_or_acted_on(
    name: str, world: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(world.a, status="PENDING", status_detail="WEBHOOK_NOT_SEEN")
    post(sim.catalogue()[name])
    post(sim.catalogue()[name])  # Meta repite: la misma clave, un solo ítem
    assert ingress.process() == {"FAILED": 1}
    (item,) = rows(migrator).values()
    assert (item["status"], item["attempts"], item["payload"] is not None) == ("FAILED", 0, True)
    wait = migrator.execute("SELECT next_attempt_at - now() FROM webhook_ingress").fetchone()[0]  # type: ignore[index]
    assert 5.9 * 3600 < wait.total_seconds() <= 6 * 3600  # 6 h, sin gastar intentos
    assert migrator.execute("SELECT count(*) FROM webhook_failures").fetchone() == (0,)
    assert ingress.process() == {}  # no vuelve antes de su hora
    assert migrator.execute(COUNTS).fetchone() == (0, 0, 0)  # ni mensajes, ni contactos, ni chats
    assert state(world.a, mine) == ("CONNECTED", None)  # el primer evento firmado: «visto»
    for _ in range(12):  # el intento nunca se gasta: nunca llega a `DEAD`
        force(migrator, item["event_key"], "next_attempt_at = now()")
        assert ingress.process() == {"FAILED": 1}
    force(migrator, item["event_key"], "received_at = now() - interval '91 days'")
    assert ingress.purge(90, 100) == 1  # la retención de la ingesta (90 días) lo borra


# --- `account_update`: por WABA, una sola organización, y confirmado con la Graph API ----------


def receive(name: str) -> dict[str, int]:
    post(sim.catalogue()[name])
    return ingress.process()


@pytest.mark.parametrize("name", GONE)
def test_a_forged_disconnect_degrades_and_the_graph_check_restores_the_account(
    name: str, world: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(world.a, quality_rating="GREEN")
    assert receive(name) == {"PROCESSED": 1}
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")
    assert events(migrator) == ["channel_account.app_disconnected"]
    assert tasks.check_account(world.a, mine) == "OK"  # Meta: el número sigue en la app
    assert state(world.a, mine) == ("CONNECTED", None)
    found = migrator.execute(
        "SELECT action, metadata::text FROM audit_logs WHERE entity_type = 'channel_account'"
        " ORDER BY occurred_at, id"  # QA-FLAKY-04: sin `ORDER BY` no hay orden fijo
    ).fetchall()
    assert [a for a, _ in found] == ["channel_account.app_disconnected", "channel_account.health"]
    for _, metadata in found:  # ids y códigos, nunca el WABA, el número ni el evento
        assert WABA_ID not in metadata and PHONE_NUMBER_ID not in metadata
    assert django_mail.outbox == []


def test_a_confirmed_disconnect_disconnects_without_deregistering_and_tells_the_managers(
    world: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    mine, other = coex(world.a), coex(world.a, OTHER_NUMBER)  # dos números del WABA
    world.graph.on_biz_app.clear()
    caplog.set_level(logging.INFO)
    assert receive("partner_removed_by_phone") == {"PROCESSED": 1}
    assert state(world.a, other) == ("DEGRADED", "APP_DISCONNECTED")  # sin número: todas
    assert tasks.check_account(world.a, mine) == "APP_GONE"
    found = read(world.a, mine)
    assert (found.status, found.status_detail, found.deleted_at) == (
        "DISCONNECTED", "APP_DISCONNECTED", None)  # fmt: skip
    assert found.credential_id is not None  # se conserva: un regreso confirmado la reutiliza
    assert [m.to for m in django_mail.outbox] == [["vera@example.com"]]
    assert "channel.alert.app_disconnected" in caplog.text and str(mine) in caplog.text
    assert all(m == "GET" for m, _ in world.graph.requests)  # ni desregistro ni nada que escriba
    assert tasks.check_account(world.a, mine) == "APP_GONE"  # ya confirmada: sin otro correo
    assert len(django_mail.outbox) == 1 and state(world.a, mine)[0] == "DISCONNECTED"


# --- F7-13d5 (ADR-032 §9): cada comprobación lee la app; nada se desconecta con una sola lectura --


def biz_reads(graph: FakeGraph) -> int:
    return sum("is_on_biz_app" in ",".join(c["query"].get("fields", [])) for c in graph.calls)


def test_a_number_that_left_the_app_is_caught_by_the_next_check_and_only_confirmed_by_another(
    world: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    mine = coex(world.a)
    world.graph.on_biz_app.clear()
    caplog.set_level(logging.INFO)
    assert tasks.check_account(world.a, mine) == "APP_LEFT"
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")  # aún no desconectada
    assert events(migrator) == ["channel_account.app_disconnected"]  # pide `confirm_app`
    assert django_mail.outbox == [] and "channel.alert.app_disconnected" not in caplog.text
    assert tasks.check_account(world.a, mine) == "APP_GONE"  # la segunda lectura confirma
    assert state(world.a, mine) == ("DISCONNECTED", "APP_DISCONNECTED")
    assert [m.to for m in django_mail.outbox] == [["vera@example.com"]]
    assert all(m == "GET" for m, _ in world.graph.requests) and biz_reads(world.graph) == 2


def test_a_single_flaky_read_degrades_and_the_confirmation_restores_without_mail(
    world: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(world.a)
    world.graph.on_biz_app.clear()
    assert tasks.check_account(world.a, mine) == "APP_LEFT"
    world.graph.on_biz_app.add(PHONE_NUMBER_ID)  # la lectura de `confirm_app` lo ve en la app
    assert tasks.check_account(world.a, mine) == "OK"
    assert state(world.a, mine) == ("CONNECTED", None) and django_mail.outbox == []


@pytest.mark.parametrize(("error", "outcome"), [
    (graph_api.GraphUnavailable, "UNAVAILABLE"), (graph_api.ChannelNotEnabled, "UNAVAILABLE"),
    (graph_api.GraphRejected, "APP_UNKNOWN"),  # p. ej., `is_on_biz_app` ya no existe (código 100)
])  # fmt: skip
def test_meta_unsure_about_the_app_never_degrades(
    error: type[Exception], outcome: str, world: SimpleNamespace, migrator: DB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    mine = coex(world.a)

    def unsure(*_: Any, **__: Any) -> None:
        raise error

    monkeypatch.setattr(graph_api, "business_app", unsure)
    assert tasks.check_account(world.a, mine) == outcome
    assert state(world.a, mine) == ("CONNECTED", None) and events(migrator) == []


def test_a_rejected_token_on_the_app_read_is_still_a_rejected_token(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = coex(world.a)

    def expired(*_: Any, **__: Any) -> None:
        raise graph_api.TokenRejected

    monkeypatch.setattr(graph_api, "business_app", expired)
    assert tasks.check_account(world.a, mine) == "REJECTED"
    assert state(world.a, mine) == ("ERROR", "TOKEN_INVALID")


@pytest.mark.parametrize("body", [{}, {"platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": "false", "platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": None, "platform_type": "CLOUD_API"},
                                  {"is_on_biz_app": True, "platform_type": "SMB"}])  # fmt: skip
def test_only_an_explicit_false_is_a_definite_answer(
    body: dict[str, Any], world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = coex(world.a)
    monkeypatch.setattr(graph_api, "_ask", lambda *_, **__: body)  # un 200 sin un «no» claro
    for _ in range(2):
        assert tasks.check_account(world.a, mine) == "UNAVAILABLE"
    assert state(world.a, mine) == ("CONNECTED", None) and events(migrator) == []
    assert django_mail.outbox == []


@pytest.mark.parametrize("status", ["PENDING", "ERROR"])
def test_the_app_read_never_moves_an_account_that_is_not_working(
    status: str, world: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(world.a, status=status, status_detail="WEBHOOK_NOT_SEEN")
    world.graph.on_biz_app.clear()
    tasks.check_account(world.a, mine)
    assert state(world.a, mine) == (status, "WEBHOOK_NOT_SEEN") and events(migrator) == []


def test_a_cloud_api_number_is_never_asked(world: SimpleNamespace, migrator: DB) -> None:
    plain = account(world.a)
    world.graph.on_biz_app.clear()
    assert tasks.check_account(world.a, plain) == "OK" and biz_reads(world.graph) == 0
    assert state(world.a, plain) == ("CONNECTED", None)


def test_a_read_with_a_rotated_credential_is_not_demoted(
    world: SimpleNamespace, migrator: DB
) -> None:
    mine = coex(world.a)
    world.graph.on_biz_app.clear()
    with tenant_scope(ctx(world.a)) as tenant:  # leída con otra credencial: ya no vale
        assert not accounts.app_left(tenant, channel_account_id=mine, credential_id=mine)
    assert state(world.a, mine) == ("CONNECTED", None)
    assert tasks.check_account(world.a, mine) == "APP_LEFT"  # y con la suya, sí


def test_a_reconnect_needs_the_graph(world: SimpleNamespace, migrator: DB) -> None:
    gone = coex(world.a, status="DISCONNECTED", status_detail="APP_DISCONNECTED")
    world.graph.on_biz_app.clear()
    assert receive("account_reconnected") == {"PROCESSED": 1}
    assert events(migrator) == ["channel_account.app_reconnecting"]
    assert state(world.a, gone) == ("DISCONNECTED", "APP_DISCONNECTED")  # aún nada
    assert tasks.check_account(world.a, gone) == "APP_GONE"
    assert state(world.a, gone) == ("DISCONNECTED", "APP_DISCONNECTED")  # Meta no lo confirma
    world.graph.on_biz_app.add(PHONE_NUMBER_ID)
    world.graph.quality = "RED"
    assert tasks.check_account(world.a, gone) == "OK"
    assert state(world.a, gone) == ("DEGRADED", "QUALITY_LOW")  # vuelve, y con su calidad


@pytest.mark.parametrize("status", ["PENDING", "ERROR", "DISCONNECTED"])
def test_a_disconnect_never_touches_an_account_that_is_not_working(
    status: str, world: SimpleNamespace, migrator: DB
) -> None:
    detail = {"PENDING": "WEBHOOK_NOT_SEEN", "ERROR": "TOKEN_INVALID",
              "DISCONNECTED": "DISCONNECTED_BY_ADMIN"}[status]  # fmt: skip
    mine = coex(world.a, status=status, status_detail=detail)
    assert receive("partner_removed") == {"PROCESSED": 1} and events(migrator) == []
    assert receive("account_reconnected") == {"PROCESSED": 1} and events(migrator) == []
    assert state(world.a, mine) == (status, detail)


def test_a_waba_in_two_orgs_unknown_or_without_coexistence_changes_nothing(
    world: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    assert receive("partner_removed") == {"IGNORED": 1}  # nadie tiene ese WABA
    plain = account(world.a)
    assert receive("account_offboarded") == {"IGNORED": 1}  # solo `CLOUD_API`
    mine = coex(world.a, OTHER_NUMBER)
    with pytest.raises(IntegrityError):  # el hueco de #1324, cerrado en la base (F7-13d3)
        account(world.b, "100000000000009")
    found = ingress.resolve_parent  # si aun así apareciera en dos, falla cerrado
    monkeypatch.setattr(ingress, "resolve_parent", lambda w: [*found(w), (world.b, new_id())])
    assert receive("partner_removed_by_phone") == {"IGNORED": 1}
    assert sorted(r for _, r in ignored(migrator)) == [
        "NOT_COEXISTENCE", "UNKNOWN_WABA", "WABA_AMBIGUOUS"]  # fmt: skip
    assert "meta.webhook.waba_ambiguous" in caplog.text and WABA_ID not in caplog.text
    assert {state(world.a, plain), state(world.a, mine)} == {("CONNECTED", None)}
    assert events(migrator) == []


def test_a_partner_entry_id_never_routes(world: SimpleNamespace, migrator: DB) -> None:
    mine = coex(world.a)
    value = {"event": "PARTNER_REMOVED"}  # sin `waba_info`; `entry.id` = el WABA de A, por azar
    sent = sim.signed("account_update", value)
    assert post(sent).status_code == 200 and rows(migrator) == {}
    assert ingress.process() == {} and state(world.a, mine) == ("CONNECTED", None)


def test_meta_unavailable_keeps_the_account_degraded_and_the_task_retries(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = coex(world.a)
    receive("partner_removed")
    monkeypatch.setattr(graph_api, "phone_number", unavailable)
    assert tasks.check_account(world.a, mine) == "UNAVAILABLE"
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")
    retried: list[int] = []

    def retry(**kw: Any) -> Exception:
        retried.append(kw["countdown"])
        return RuntimeError("otra vez")

    monkeypatch.setattr(tasks.confirm_app, "retry", retry)
    with pytest.raises(RuntimeError):
        tasks.confirm_app.run(str(mine), str(world.a))
    assert retried == [tasks.BACKOFF_SECONDS]


def unavailable(*_: Any) -> Any:
    raise graph_api.GraphUnavailable


def test_a_stale_confirmation_is_a_no_op(world: SimpleNamespace, migrator: DB) -> None:
    mine = coex(world.a)
    receive("partner_removed")
    with tenant_scope(ctx(world.a)) as tenant:
        other = read(world.a, mine).credential_id
        assert other is not None
        assert not accounts.app_gone(tenant, channel_account_id=mine, credential_id=mine)
        ChannelAccount.objects.filter(pk=mine).update(status_detail="QUALITY_LOW")
        assert not accounts.app_gone(tenant, channel_account_id=mine, credential_id=other)
        ChannelAccount.objects.filter(pk=mine).update(status_detail="APP_DISCONNECTED")
        # una comprobación leída antes del evento no la devuelve
        assert accounts.apply_health(tenant, channel_account_id=mine, credential_id=other,
                                     quality="GREEN", tier="TIER_1K")  # fmt: skip
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")


def test_the_outbox_event_queues_the_check(
    world: SimpleNamespace, migrator: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = coex(world.a)
    receive("partner_removed")
    queued: list[dict[str, str]] = []
    monkeypatch.setattr(tasks.confirm_app, "apply_async", lambda kwargs: queued.append(kwargs))
    event = migrator.execute("SELECT id FROM outbox_events").fetchone()[0]  # type: ignore[index]
    for org in (world.a, world.b):  # el evento de A no existe en B
        done = tasks.app_event.apply(kwargs={"event_id": str(event), "organization_id": str(org)})
        assert done.successful()
    assert queued == [{"account_id": str(mine), "organization_id": str(world.a)}]


# --- La función `SECURITY DEFINER` -------------------------------------------------------------


def test_the_parent_resolver_is_minimal(world: SimpleNamespace, migrator: DB) -> None:
    signature = "public.resolve_channel_accounts_by_parent(text, text)"
    found = migrator.execute(
        "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.proconfig::text,"
        " has_function_privilege('public', p.oid, 'EXECUTE'),"
        " has_function_privilege('crm_app', p.oid, 'EXECUTE'), pg_get_function_result(p.oid)"
        " FROM pg_proc p WHERE p.oid = %s::regprocedure",
        [signature],
    ).fetchone()
    assert found == (True, "crm_migrator", '{"search_path=pg_catalog, public, pg_temp"}', False,
                     True, "TABLE(organization_id uuid, channel_account_id uuid)")  # fmt: skip
    mine, theirs = coex(world.a), account(world.b, OTHER_NUMBER, OTHER_WABA)
    gone = coex(world.a, "100000000000009")
    with tenant_scope(ctx(world.a)):
        ChannelAccount.objects.filter(pk=gone).update(deleted_at=timezone.now())
    assert ingress.resolve_parent(WABA_ID) == [(world.a, mine)]
    assert ingress.resolve_parent(OTHER_WABA) == [(world.b, theirs)]
    assert ingress.resolve_parent(PHONE_NUMBER_ID) == []
    with tenant_scope(ctx(world.a)):  # Instagram con el mismo padre: no es de WhatsApp
        ChannelAccount.objects.create(
            platform="INSTAGRAM", name="IG", external_account_id="100000000000011",
            external_parent_id=WABA_ID, status="PENDING",
        )  # fmt: skip
    assert ingress.resolve_parent(WABA_ID) == [(world.a, mine)]
    sql = "SELECT * FROM public.resolve_channel_accounts_by_parent(%s, %s)"
    assert ingress._call(sql, ["MESSENGER", WABA_ID]) == []


# --- Claves: el mismo evento en otro WABA o en otro momento es otro ítem (revisión de #1341) ---


def offboarded(waba: str = WABA_ID, at: int = sim.AT) -> Any:
    return sim.account("ACCOUNT_OFFBOARDED", waba_id=waba, at=at)


def test_an_account_event_key_carries_its_waba_and_its_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = {parse(sent.body).items[0].key for sent in (
        offboarded(), offboarded(OTHER_WABA), offboarded(at=sim.AT + 1),
        sim.account("PARTNER_REMOVED"), sim.account("PARTNER_REMOVED", at=sim.AT + 1),
    )}  # fmt: skip
    assert len(keys) == 5
    monkeypatch.setattr(meta_webhook, "time", RECEIVED)
    for bad in (None, True, -1, "1700000000", 10**13):  # ni perdido ni descartado (F7-13d3)
        body = offboarded().json
        body["entry"][0]["time"] = bad
        (item,) = parse(encode(body)).items
        assert item.key.startswith(f"wa:account_update:{WABA_ID}:1765000000:"), bad


def test_offboarding_is_per_org(world: SimpleNamespace, migrator: DB) -> None:
    mine, theirs = coex(world.a), coex(world.b, OTHER_NUMBER, OTHER_WABA)
    assert post(offboarded()).status_code == post(offboarded(OTHER_WABA)).status_code == 200
    assert ingress.process() == {"PROCESSED": 2}
    assert state(world.a, mine) == state(world.b, theirs) == ("DEGRADED", "APP_DISCONNECTED")


def test_a_later_disconnect_counts(world: SimpleNamespace, migrator: DB) -> None:
    mine = coex(world.a)
    assert receive("partner_removed") == {"PROCESSED": 1}
    assert tasks.check_account(world.a, mine) == "OK"
    post(sim.account("PARTNER_REMOVED", at=sim.AT + 86400 * 30))  # un mes después
    assert ingress.process() == {"PROCESSED": 1}
    assert state(world.a, mine) == ("DEGRADED", "APP_DISCONNECTED")


def test_a_second_history_refusal_is_its_own_item(migrator: DB) -> None:
    for at in (sim.AT, sim.AT + 60):
        body = sim.declined().json
        body["entry"][0]["time"] = at
        post(deliver(encode(body)))
    assert sorted(rows(migrator)) == [
        f"wa:history:{PHONE_NUMBER_ID}:declined:{sim.AT}",
        f"wa:history:{PHONE_NUMBER_ID}:declined:{sim.AT + 60}",
    ]


def test_a_truncated_waba_is_ambiguous(world: SimpleNamespace, migrator: DB) -> None:
    mine = coex(world.a)
    with tenant_scope(ctx(world.a)):
        for n in range(ingress.PARENT_MAX):  # con la de A, una más de las que caben
            ChannelAccount.objects.create(
                platform="WHATSAPP", name="WA", status="PENDING", external_parent_id=WABA_ID,
                external_account_id=f"2000000000{n:05d}",
            )  # fmt: skip
    assert receive("partner_removed") == {"IGNORED": 1}
    assert ignored(migrator) == [("IGNORED", "WABA_AMBIGUOUS")]
    assert state(world.a, mine) == ("CONNECTED", None)


def test_no_processor_only_defers_a_coexistence_item(migrator: DB) -> None:
    ingress.insert("message", "wa:msg:x", WABA_ID, PHONE_NUMBER_ID, {"id": "x"})
    (item,) = ingress.claim()
    assert ingress.mark(item, "FAILED", reason="NO_PROCESSOR") == "FAILED"
    (row,) = rows(migrator).values()
    assert row["attempts"] == 1  # un mensaje con ese motivo gasta su intento y deja su fila
    assert migrator.execute("SELECT count(*) FROM webhook_failures").fetchone() == (1,)
