"""F7-13d (ADR-032 §2): el alta en coexistencia por Embedded Signup, con middleware, sesión, CSRF,
step-up y PostgreSQL con `crm_app`; la Graph API falsa servida por `core.http`."""

import logging
import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from django.core import signing
from django.db import connections
from django.test import Client

from apps.access.selectors import AccessDenied
from apps.conversations import accounts, coexistence, credentials, graph
from apps.conversations.api import channels
from apps.conversations.models import Credential
from core import http
from core.api.step_up import STEP_UP_REQUIRED
from core.tenancy.scope import tenant_scope
from tests.meta_sim.graph import TEST_TOKEN, FakeGraph
from tests.meta_sim.social import APP_ID
from tests.meta_sim.webhooks import PHONE_NUMBER_ID, TEST_APP_SECRET, WABA_ID
from tests.test_authorization import give
from tests.test_channel_accounts import SECOND, crm, everything, meta, real_stack, run
from tests.test_channel_accounts_api import signed
from tests.test_member_branch import DENIED
from tests.test_memberships import ctx
from tests.test_self_context import NOT_FOUND, reply
from tests.test_self_context import signed as plain
from tests.test_social_page_owner import INSERT as OLD_WRITE  # la forma de la imagen anterior
from tests.test_social_page_owner import app
from tests.test_team_writes import send

__all__ = ["crm", "meta", "real_stack"]  # los fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db")
DB = psycopg.Connection[Any]
BASE = "/api/v1/o/org-a/channels/whatsapp/embedded-signup/"
B = BASE.replace("org-a", "org-b")
CONFIG = "100000000000777"
CODE = "sim-code-valid"
RESTART = (409, "CHANNEL_SIGNUP_RESTART")
BODY = {"name": "Tienda", "waba_id": WABA_ID, "phone_number_id": PHONE_NUMBER_ID}
COEXIST = (
    "INSERT INTO channel_accounts (id, organization_id, platform, name, external_account_id,"
    " external_parent_id, display_identifier, status, created_at, updated_at, version,"
    " connection_mode, coexistence_onboarded_at)"
    " VALUES (%s, %s, %s, 'T', %s, %s, '', 'PENDING', now(), now(), 1, %s, %s)"
)
COUNTS = "SELECT (SELECT count(*) FROM channel_accounts), (SELECT count(*) FROM credentials)"


@pytest.fixture
def coex(crm: SimpleNamespace, meta: FakeGraph, settings: Any) -> FakeGraph:
    """El alta encendida y configurada, los números en la app; vera, con `channels.manage`."""
    settings.META_COEXISTENCE_ENABLED, settings.META_EMBEDDED_SIGNUP_CONFIG_ID = True, CONFIG
    settings.META_APP_ID, settings.META_APP_SECRETS = APP_ID, [TEST_APP_SECRET]
    settings.CHANNEL_CHECK_THROTTLE = (100, 600)
    meta.on_biz_app |= {PHONE_NUMBER_ID, SECOND}
    meta.codes |= {f"sim-code-{n}": "valid" for n in range(4)}
    give(crm.a, crm.m["vera"], {"channels.manage": None})
    return meta


def begin(client: Client, base: str = BASE) -> Any:
    return send(client, "post", f"{base}start/", None)


def signup(client: Client, base: str = BASE, state: str | None = None, **over: Any) -> Any:
    state = state if state is not None else begin(client, base).json()["state"]
    return send(client, "post", base, BODY | {"code": CODE, "state": state} | over)


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def connected(crm: SimpleNamespace, sent: str = CODE) -> UUID:
    made = run(crm.a, crm.ana, coexistence.connect, code=sent, **BODY)
    return made[0].pk  # type: ignore[no-any-return]


def inside_alone(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Cuántas altas había ya dentro, tras el cerrojo del WABA, cada vez que entra una (lo primero
    tras él es `_db_now`). La que entra espera hasta 1 s a otra: sin el cerrojo, entra (M7)."""
    now, inside, seen = accounts._db_now, set[int](), list[int]()

    def counted(alias: str) -> Any:
        seen.append(len(inside))
        inside.add(threading.get_ident())
        for _ in range(20):
            if len(inside) > 1:
                break
            threading.Event().wait(0.05)
        inside.discard(threading.get_ident())
        return now(alias)

    monkeypatch.setattr(accounts, "_db_now", counted)
    return seen


def paths(meta: FakeGraph) -> list[str]:
    return [f"{c['method']} {c['path'].removeprefix('/v23.0/')}" for c in meta.calls]


def test_permission_second_factor_csrf_and_organization_come_before_the_state_and_meta(
    crm: SimpleNamespace, coex: FakeGraph
) -> None:
    for who in (crm.sam, crm.bea):  # supervisor y sin rol: sin `channels.manage`
        assert reply(begin(signed(who))) == reply(signup(signed(who), state="x")) == DENIED
    for denied in (begin(plain(crm.ana)), signup(plain(crm.ana), state="x")):
        assert code(denied) == (403, STEP_UP_REQUIRED)
    assert begin(Client(enforce_csrf_checks=True)).status_code == 401
    no_csrf = signed(crm.ana).post(f"{BASE}start/", {}, "application/json")
    assert reply(no_csrf) == (403, b'{"code":"CSRF_FAILED"}')
    assert reply(begin(signed(crm.ana), B)) == NOT_FOUND  # ana no es miembro de B
    assert coex.calls == []


def test_the_commands_check_the_permission_themselves(
    crm: SimpleNamespace, coex: FakeGraph
) -> None:
    calls: list[tuple[Any, dict[str, Any]]] = [
        (coexistence.start, {"session": {}}), (coexistence.connect, BODY | {"code": CODE}),
    ]  # fmt: skip
    for command, fields in calls:  # sam (Supervisor) no tiene `channels.manage`
        with pytest.raises(AccessDenied):
            run(crm.a, crm.sam, command, **fields)
    assert coex.calls == []


@pytest.mark.parametrize(
    ("attr", "value"),
    [("META_COEXISTENCE_ENABLED", False), ("META_ENABLED", False), ("META_APP_SECRETS", []),
     ("META_EMBEDDED_SIGNUP_CONFIG_ID", ""), ("META_APP_ID", "no-es-un-id")],
)  # fmt: skip
def test_with_the_signup_off_or_unconfigured_both_routes_say_so_and_meta_is_never_asked(
    crm: SimpleNamespace, coex: FakeGraph, settings: Any, attr: str, value: Any
) -> None:
    ana, was = signed(crm.ana), getattr(settings, attr)
    state = begin(ana).json()["state"]
    setattr(settings, attr, value)
    for answer in (begin(ana), signup(ana, state=state)):
        assert code(answer) == (409, "CHANNEL_NOT_ENABLED")
        assert answer.json()["message"] == channels.COEX_DISABLED
    assert coex.calls == []
    setattr(settings, attr, was)
    assert signup(ana, state=state).status_code == 201  # apagada, el `state` no se gastó


def forged(crm: SimpleNamespace, client: Client, **over: str) -> str:  # firmado, con el `nonce`
    begin(client)
    nonce = client.session[coexistence.NONCE]
    payload = {"n": nonce, "o": str(crm.a), "u": str(crm.ana.pk)} | over
    return signing.dumps(payload, salt=coexistence.STATE_SALT)


@pytest.mark.parametrize(
    "case", ["none", "tampered", "reused", "expired", "org", "user", "other", "older"]
)
def test_a_state_that_is_missing_forged_used_expired_or_of_another_session_means_restart(
    crm: SimpleNamespace, coex: FakeGraph, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    ana = signed(crm.ana)
    if case == "none":
        state = forged(crm, signed(crm.ana))  # la sesión de ana, sin `nonce`
    elif case == "tampered":
        state = begin(ana).json()["state"][:-2] + "AA"
    elif case == "reused":  # gastado por un alta fallida: no vale otra vez
        state = begin(ana).json()["state"]
        assert code(signup(ana, state=state, code="sim-code-expired")) == RESTART
    elif case == "expired":
        state = begin(ana).json()["state"]
        monkeypatch.setattr(coexistence, "STATE_SECONDS", -1)
    elif case == "older":  # otro comienzo lo sustituyó
        state = begin(ana).json()["state"]
        begin(ana)
    elif case == "other":  # el `state` de vera en la sesión de ana
        state = begin(signed(crm.vera)).json()["state"]
        begin(ana)
    else:
        state = forged(crm, ana, **({"o": str(crm.b)} if case == "org" else {"u": str(uuid4())}))
    coex.calls.clear()
    assert code(signup(ana, state=state)) == RESTART
    assert coex.calls == [] and coex.codes[CODE] == "valid"  # el código no se gastó


@pytest.mark.parametrize("why", ["expired", "used", "unknown", "lost", "server", "cut"])
def test_a_code_meta_refuses_or_whose_reply_is_lost_stores_nothing_and_is_never_retried(
    crm: SimpleNamespace, coex: FakeGraph, migrator: DB, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch, why: str,
) -> None:  # fmt: skip
    request = http.request
    sent = {"expired": "sim-code-expired", "unknown": "sim-code-nada"}.get(why, CODE)
    coex.codes[CODE] = "used" if why == "used" else "valid"
    coex.then(*{"lost": ["cut_after"], "server": ["server"], "cut": ["cut"]}.get(why, []))
    asked: list[Any] = []
    monkeypatch.setattr(http, "request", lambda *a, **k: asked.append(k) or request(*a, **k))  # type: ignore[func-returns-value]
    with caplog.at_level(logging.DEBUG):
        answer = signup(signed(crm.ana), code=sent)
    assert [k.get("retry") for k in asked] == [False]  # sin los reintentos de `core.http`
    assert code(answer) == RESTART and "Vuelve a iniciar el alta" in answer.json()["message"]
    assert paths(coex) == ["GET oauth/access_token"]  # una vez: nunca se repite
    assert migrator.execute(COUNTS).fetchone() == (0, 0)
    assert why != "lost" or coex.codes[CODE] == "used"  # Meta lo gastó; la respuesta se perdió
    for secret in (TEST_APP_SECRET, TEST_TOKEN, sent):
        assert secret not in answer.content.decode() + caplog.text + everything(migrator)


@pytest.mark.parametrize(
    "why", ["waba", "not_on_app", "no_flag", "platform", "unsubscribed", "taken_here", "other_org"]
)
def test_a_number_that_meta_or_the_database_refuses_stores_nothing(
    crm: SimpleNamespace, coex: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    over: dict[str, str] = {}
    expected = (400, "VALIDATION_ERROR")
    if why == "waba":
        over, expected = {"waba_id": "100000000000099"}, (400, "CHANNEL_CREDENTIALS_REJECTED")
    elif why in ("not_on_app", "no_flag", "platform"):
        number, expected = coex._number, (400, "CHANNEL_NOT_ON_BUSINESS_APP")
        change: Any = {"no_flag": {"is_on_biz_app": None}, "platform": {"platform_type": "X"}}
        monkeypatch.setattr(coex, "_number", lambda *a: number(*a) | change.get(why, {}))
        coex.on_biz_app -= {PHONE_NUMBER_ID} if why == "not_on_app" else set()
    elif why == "unsubscribed":
        coex.then("ok", "server")  # el intercambio sale bien; la suscripción no
        expected = RESTART
    else:  # el número ya está, en esta organización o en otra: el mismo 400 que uno mal formado
        assert signup(signed(crm.ana), code="sim-code-0").status_code == 201
    before = migrator.execute(COUNTS).fetchone()
    answer = signup(signed(crm.luis), B) if why == "other_org" else signup(signed(crm.ana), **over)
    assert code(answer) == expected
    if expected[1] == "VALIDATION_ERROR":
        assert reply(answer) == reply(signup(signed(crm.ana), phone_number_id="123"))
        assert answer.json()["fields"]["phone_number_id"][0]["message"] == accounts.NUMBER_REFUSED
    assert migrator.execute(COUNTS).fetchone() == before
    assert "POST register" not in " ".join(paths(coex)) and "register" not in str(coex.calls)


def test_the_waba_of_a_coexistence_number_belongs_to_one_organization_only(
    crm: SimpleNamespace, coex: FakeGraph, migrator: DB
) -> None:
    ana = signed(crm.ana)
    assert signup(ana, code="sim-code-0").status_code == 201
    assert signup(ana, code="sim-code-1", phone_number_id=SECOND).status_code == 201  # la misma
    accounts_a = "SELECT id FROM channel_accounts WHERE external_account_id = %s"
    second = migrator.execute(accounts_a, [SECOND]).fetchall()[0][0]
    coex.calls.clear()
    run(crm.a, crm.ana, accounts.disconnect, channel_account_id=second)  # SECOND queda libre
    assert coex.calls == []  # desconectar en coexistencia: ni desregistro ni quitar el WABA
    luis = signed(crm.luis)
    answer = signup(luis, B, code="sim-code-2", phone_number_id=SECOND)  # otro número, mismo WABA
    assert reply(answer) == reply(signup(luis, B, phone_number_id="123"))  # sin oráculo
    with app() as raw:  # como crm_app y con la RLS de B: la fila de A no se ve y aun así protege
        raw.execute("SELECT set_config('app.tenant_id', %s, true)", [str(crm.b)])
        with pytest.raises(psycopg.errors.ExclusionViolation):
            raw.execute(COEXIST, [uuid4(), crm.b, "WHATSAPP", "100000000000555", WABA_ID,
                                  "COEXISTENCE", "2026-12-05T00:00:00Z"])  # fmt: skip
    first = migrator.execute(accounts_a, [PHONE_NUMBER_ID]).fetchall()[0][0]
    run(crm.a, crm.ana, accounts.disconnect, channel_account_id=first)  # A ya no tiene ese WABA
    assert signup(luis, B, code="sim-code-3", phone_number_id=SECOND).status_code == 201  # M9


@pytest.mark.parametrize("same_code", [True, False])
def test_a_double_submit_at_once_leaves_one_account_and_a_clear_answer(
    crm: SimpleNamespace, coex: FakeGraph, migrator: DB, monkeypatch: pytest.MonkeyPatch,
    same_code: bool,
) -> None:  # fmt: skip
    barrier, subscribe, outcome = threading.Barrier(2, timeout=10), graph.subscribe, list[Any]()

    def together(token: str, waba: str, fields: Any = None) -> None:
        subscribe(token, waba, fields=fields)
        barrier.wait()  # las dos, a la vez, hasta la transacción

    monkeypatch.setattr(graph, "subscribe", subscribe if same_code else together)
    seen = inside_alone(monkeypatch)

    def submit(n: int) -> None:
        try:
            if same_code:
                outcome.append(connected(crm))
            else:  # A y B, otro número del mismo WABA: solo el cerrojo las separa (M7)
                who = (crm.a, crm.ana) if n == 0 else (crm.b, crm.luis)
                body: dict[str, Any] = BODY | {"phone_number_id": (PHONE_NUMBER_ID, SECOND)[n]}
                outcome.append(run(*who, coexistence.connect, code=f"sim-code-{n}", **body)[0].pk)
        except Exception as error:  # noqa: BLE001 — se comprueba abajo
            outcome.append(error)
        finally:
            connections.close_all()

    pair = [threading.Thread(target=submit, args=(n,)) for n in range(2)]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(20)
    refused = [o for o in outcome if isinstance(o, Exception)]
    assert len(outcome) == 2 and len(refused) == 1, outcome
    assert isinstance(refused[0], graph.SignupLost if same_code else accounts.BadNumber)
    assert migrator.execute(COUNTS).fetchone() == (1, 1)
    assert seen == ([0] if same_code else [0, 0])  # nunca dos dentro a la vez


@pytest.mark.parametrize("first", [True, False])
def test_the_code_is_exchanged_with_the_first_app_secret(
    crm: SimpleNamespace, coex: FakeGraph, settings: Any, first: bool
) -> None:
    """ADR-032 §2: con dos secretos (una rotación), el intercambio usa el primero (M13)."""
    other = "f" * 32
    settings.META_APP_SECRETS = [TEST_APP_SECRET, other] if first else [other, TEST_APP_SECRET]
    if first:
        assert connected(crm)
    else:
        with pytest.raises(graph.SignupLost):
            connected(crm)


def test_a_signup_stores_a_pending_coexistence_account_sealed_and_leaks_nothing(
    crm: SimpleNamespace, coex: FakeGraph, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    ana = signed(crm.ana)
    started = begin(ana).json()
    assert (started["app_id"], started["config_id"], started["expires_in"]) == (APP_ID, CONFIG, 900)
    with caplog.at_level(logging.DEBUG):
        made = signup(ana, state=started["state"])
    account = made.json()
    assert made.status_code == 201
    assert (account["status"], account["status_detail"]) == ("PENDING", "WEBHOOK_NOT_SEEN")
    assert paths(coex) == [
        "GET oauth/access_token", f"GET {WABA_ID}/phone_numbers", f"GET {PHONE_NUMBER_ID}",
        f"POST {WABA_ID}/subscribed_apps",
    ]  # fmt: skip
    assert coex.subscribed == [WABA_ID] and coex.syncs == []  # nada de sincronizaciones
    row = "SELECT connection_mode, coexistence_onboarded_at IS NOT NULL, credential_id::text FROM"
    mode, onboarded, credential = migrator.execute(row + " channel_accounts").fetchall()[0]
    assert (mode, onboarded) == ("COEXISTENCE", True)
    audited = "SELECT metadata FROM audit_logs WHERE action = 'channel_account.connected'"
    assert migrator.execute(audited).fetchall()[0][0]["connection_mode"] == "COEXISTENCE"
    events = migrator.execute("SELECT event_type, payload FROM outbox_events").fetchall()
    assert events == [("channel_account.connected", {"credential_id": credential})]
    leaked = made.content.decode() + caplog.text + everything(migrator) + started["state"]
    for secret in (TEST_TOKEN, TEST_APP_SECRET, CODE):
        assert secret not in leaked, secret
    with tenant_scope(ctx(crm.a)):  # el token, solo cifrado y para esa cuenta
        sealed = Credential.objects.get(owner_id=account["id"])
        assert credentials.open_token(sealed) == TEST_TOKEN


def test_the_database_keeps_the_mode_fixed_and_accepts_every_write_of_the_previous_image(
    crm: SimpleNamespace, coex: FakeGraph
) -> None:
    """Como crm_app: el `INSERT` de la imagen anterior (sin las columnas nuevas) vale y queda
    `CLOUD_API`; el modo y la hora del alta no se actualizan; los `CHECK` cierran el resto."""
    account = connected(crm)
    with app() as raw:
        raw.autocommit = True  # cada sentencia, su transacción
        raw.execute("SELECT set_config('app.tenant_id', %s, false)", [str(crm.a)])
        raw.execute(OLD_WRITE, [uuid4(), crm.a, "WHATSAPP", "100000000000444", "100000000000445"])
        made = "SELECT connection_mode, coexistence_onboarded_at FROM channel_accounts WHERE id<>%s"
        assert set(raw.execute(made, [account]).fetchall()) == {("CLOUD_API", None)}
        for column in ("connection_mode = 'CLOUD_API'", "coexistence_onboarded_at = now()"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                raw.execute(f"UPDATE channel_accounts SET {column} WHERE id = %s", [account])  # noqa: S608
        at = "2026-12-05T00:00:00Z"
        for args in (
            ["MESSENGER", "100000000000447", None, "COEXISTENCE", at],  # solo WhatsApp
            ["WHATSAPP", "100000000000448", "100000000000449", "COEXISTENCE", None],  # sin alta
            ["WHATSAPP", "100000000000450", "100000000000451", "CLOUD_API", at],
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                raw.execute(COEXIST, [uuid4(), crm.a, *args])
        assert raw.execute(made.replace("<>", "="), [account]).fetchone()[0] == "COEXISTENCE"  # type: ignore[index]


def test_get_says_only_whether_the_signup_is_on_to_whom_may_manage_channels(
    crm: SimpleNamespace, coex: FakeGraph, settings: Any
) -> None:
    """F7-13e: la pantalla esconde el botón con el alta apagada; el mismo 403 que los demás. Con
    los ajustes de las sincronizaciones encendidos, el alta apagada tampoco ofrece ninguna."""
    settings.META_COEX_HISTORY_SYNC_ALLOWED = settings.META_COEX_CONTACTS_SYNC_ALLOWED = True
    for who in (crm.sam, crm.bea):
        assert reply(signed(who).get(BASE)) == DENIED
    assert reply(signed(crm.ana).get(B)) == NOT_FOUND
    ana = plain(crm.ana)  # leer no pide el segundo factor
    off = b'{"enabled":false,"sync_contacts":false,"sync_history":false}'
    assert reply(ana.get(BASE)) == (200, off.replace(b"false", b"true"))
    for attr, value in [
        ("META_COEXISTENCE_ENABLED", False),
        ("META_EMBEDDED_SIGNUP_CONFIG_ID", ""),
    ]:
        was = getattr(settings, attr)
        setattr(settings, attr, value)
        assert reply(ana.get(BASE)) == (200, off)
        setattr(settings, attr, was)
    assert coex.calls == [] and ana.session.get(coexistence.NONCE) is None  # ni Meta ni `state`
