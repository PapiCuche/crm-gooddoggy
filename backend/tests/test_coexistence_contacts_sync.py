"""F7-13i (ADR-032 §7, D-COEX-03): la libreta del teléfono, solo en la cuenta que la pidió, solo
para números con conversación en esa cuenta, sin escribir nada del contacto. PostgreSQL real con
`crm_app`; los contactos, del simulador."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.contacts.models import Contact
from apps.conversations import contacts_sync, ingress
from apps.conversations.models import ChannelAccount
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import BSUID, CUSTOMER
from tests.test_coexistence_echoes import talk, webhook
from tests.test_coexistence_webhook import account, coex, events
from tests.test_coexistence_webhook import ask as reach
from tests.test_contacts_api import crm, real_stack
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import deliver, force, rows

__all__ = ["channel", "crm", "real_stack", "talk"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
NAME = "Cliente Libreta"  # el nombre de la libreta: nunca se guarda ni se registra
STARTED = "channel_account.contacts_sync_started"
OTHER = "51900000077"  # un número sin conversación en la cuenta
WABA_B = "100000000000093"


def send(*items: dict[str, Any]) -> dict[str, int]:
    post(sim.contacts(*items))
    return ingress.process()


def people(org: UUID) -> list[tuple[Any, ...]]:
    """Todo lo que importa de cada contacto: nada de esto cambia con la libreta."""
    with tenant_scope(ctx(org)):
        return list(Contact.objects.order_by("id").values_list(
            "id", "display_name", "primary_phone_e164", "source", "version", "updated_at",
            "deleted_at"))  # fmt: skip


def sync_state(org: UUID, pk: UUID) -> str:
    with tenant_scope(ctx(org)):
        return str(ChannelAccount.objects.get(pk=pk).contacts_sync_state)


def audits(migrator: DB) -> list[tuple[Any, ...]]:
    sql = "SELECT changes::text, metadata::text FROM audit_logs WHERE action = %s"
    return migrator.execute(sql, [STARTED]).fetchall()


def book(migrator: DB) -> list[dict[str, Any]]:
    return [r for r in rows(migrator).values() if r["kind"] == "contact_sync"]


def ask(migrator: DB, state: str = "REQUESTED") -> None:
    reach(migrator.execute, "contacts", state)


# --- La puerta: sin libreta pedida, nada se lee y el payload se vacía --------------------------


@pytest.mark.parametrize("state", ["NOT_REQUESTED", "DECLINED", "EXPIRED"])
def test_the_book_is_never_read_for_an_account_that_did_not_ask_for_it(
    state: str, talk: SimpleNamespace, migrator: DB
) -> None:
    ask(migrator, state)
    before = people(talk.crm.a)
    migrator.execute("DELETE FROM outbox_events")
    sent = (sim.contact(), sim.contact("remove", at=sim.AT + 1), sim.contact(phone=None, at=2))
    assert send(*sent) == {"IGNORED": 3}
    assert {(r["ignored_reason"], r["payload"]) for r in book(migrator)} == {
        ("NOT_AUTHORIZED", None)
    }
    assert people(talk.crm.a) == before and audits(migrator) == [] and events(migrator) == []
    assert sync_state(talk.crm.a, talk.account) == state


# --- Minimizada: solo se mira si el número tiene conversación; nada del contacto cambia ---------


def test_a_related_number_is_processed_once_without_touching_the_contact_or_leaking(
    talk: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    ask(migrator)
    before = people(talk.crm.a)
    migrator.execute("DELETE FROM outbox_events")
    assert send(sim.contact(name=NAME, username="cliente.sim")) == {"PROCESSED": 1}
    assert send(sim.contact(name="Otro Nombre", at=sim.AT + 5)) == {"PROCESSED": 1}  # editado
    post(sim.contacts(sim.contact(name="Otro Nombre", at=sim.AT + 5)))  # Meta repite: nada
    assert ingress.process() == {}
    assert people(talk.crm.a) == before  # ni nombre, ni fusión, ni versión
    assert {r["payload"] for r in book(migrator)} == {None}  # vaciado al procesar
    assert sync_state(talk.crm.a, talk.account) == "IN_PROGRESS"
    assert audits(migrator) == [('{"contacts_sync_state": ["REQUESTED", "IN_PROGRESS"]}', "{}")]
    assert events(migrator) == []  # ni IA, ni automatizaciones, ni avisos
    consents = migrator.execute("SELECT count(*) FROM contact_consent_events").fetchone()
    assert consents == (0,)
    assert "meta.webhook.contact_sync" in caplog.text
    for private in (NAME, "Otro", CUSTOMER, BSUID, "cliente.sim"):
        assert private not in caplog.text, private


def test_an_unrelated_number_never_enters_nor_is_matched_by_another_account_or_org(
    talk: SimpleNamespace, migrator: DB
) -> None:
    ask(migrator)
    other = coex(talk.crm.b, number="100000000000099", waba="100000000000098")
    with tenant_scope(ctx(talk.crm.a)):  # el número, en un contacto de A sin conversación aquí
        lone = Contact.objects.create(display_name="De la tienda", primary_phone_e164=f"+{OTHER}")
    account(talk.crm.a, number="100000000000088", waba="100000000000087")  # otra cuenta de A
    for wamid, waba, number in (("wamid.B1", "100000000000098", "100000000000099"),
                                ("wamid.A2", "100000000000087", "100000000000088")):  # fmt: skip
        deliver(webhooks.text_message("Hola", wamid=wamid, sender=OTHER), waba=waba, number=number)
    assert ingress.process() == {"PROCESSED": 2}  # el número habla con B y con la otra cuenta
    before = people(talk.crm.a)
    assert send(sim.contact(phone=OTHER), sim.contact(phone="0123", at=sim.AT + 1)) == {
        "IGNORED": 2
    }
    reasons = {r["ignored_reason"] for r in book(migrator)}
    assert reasons == {"NOT_RELATED", "BAD_PHONE"}
    assert people(talk.crm.a) == before and lone.pk in {p[0] for p in before}
    assert sync_state(talk.crm.b, other) == "NOT_REQUESTED"  # B no se toca
    with tenant_scope(ctx(talk.crm.a)):  # borrado en el CRM: su conversación ya no lo relaciona
        Contact.objects.filter(primary_phone_e164=f"+{CUSTOMER}").update(deleted_at=timezone.now())
    assert send(sim.contact(at=sim.AT + 9)) == {"IGNORED": 1}
    with tenant_scope(ctx(talk.crm.a)):  # sigue borrado y nadie nuevo nace: nunca se resucita
        assert not Contact.objects.filter(primary_phone_e164=f"+{CUSTOMER}",
                                          deleted_at__isnull=True).exists()  # fmt: skip


def test_a_remove_never_deletes_and_a_contact_without_phone_stays_out(
    talk: SimpleNamespace, migrator: DB
) -> None:
    ask(migrator)
    before = people(talk.crm.a)
    nobody = sim.contact(phone=None, username="cliente.sim", at=sim.AT + 1)  # BSUID: #1344
    blank = sim.contact(phone="", at=sim.AT + 2)
    assert send(sim.contact("remove"), nobody, blank) == {"IGNORED": 3}
    reasons = sorted(r["ignored_reason"] for r in book(migrator))
    assert reasons == ["CONTACT_REMOVE", "NO_PHONE", "NO_PHONE"]
    assert people(talk.crm.a) == before
    assert sync_state(talk.crm.a, talk.account) == "IN_PROGRESS"  # se leyó la libreta


# --- Orden con el historial: un número sin conversación espera, acotado -------------------------


def test_an_unrelated_add_waits_for_a_running_history_and_then_matches_its_import(
    talk: SimpleNamespace, migrator: DB
) -> None:
    ask(migrator)
    reach(migrator.execute, "history", "IN_PROGRESS")
    post(sim.contacts(sim.contact(phone=OTHER)))
    assert ingress.process() == {"FAILED": 1}
    (item,) = book(migrator)
    assert (item["payload"] is not None, item["attempts"]) == (True, 1)  # espera con su payload
    said = sim.said("Antes", wamid="wamid.O1", phone=OTHER)
    post(sim.history(sim.chunk(sim.thread(said, phone=OTHER), progress=40)))
    assert ingress.process() == {"PROCESSED": 1}  # el historial, mientras la libreta espera
    force(migrator, item["event_key"], "next_attempt_at = now()")
    assert ingress.process() == {"PROCESSED": 1}  # lo importado lo relaciona: ya cuenta
    post(sim.contacts(sim.contact(phone="51900000078", at=sim.AT + 1)))
    for attempt in range(1, contacts_sync.WAIT_ATTEMPTS + 1):  # el plazo: después, la regla
        assert ingress.process() == {"FAILED": 1}, attempt
        migrator.execute("UPDATE webhook_ingress SET next_attempt_at = now()"
                         " WHERE status = 'FAILED'")  # fmt: skip
    assert ingress.process() == {"IGNORED": 1}
    with tenant_scope(ctx(talk.crm.a)):
        assert not Contact.objects.filter(primary_phone_e164="+51900000078").exists()


# --- Concurrencia: el mismo resultado, una transición, ningún contacto ---------------------------


def test_two_workers_with_adds_at_once_move_the_state_once_and_create_nothing(
    talk: SimpleNamespace, migrator: DB
) -> None:
    ask(migrator)
    before, start = people(talk.crm.a), threading.Barrier(4)
    sent = [sim.contact(at=sim.AT + n) for n in range(2)] + [
        sim.contact(phone=OTHER, at=sim.AT + n) for n in range(2)
    ]

    def work(row: dict[str, Any]) -> tuple[str, str | None]:
        try:
            start.wait(timeout=10)
            with tenant_scope(webhook(talk.crm.a)) as scope:
                return contacts_sync.receive(scope, talk.account, row, 9)
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:  # una excepción de un hilo sube aquí
        found = list(pool.map(work, sent))
    assert found == [("PROCESSED", None)] * 2 + [("IGNORED", "NOT_RELATED")] * 2
    assert len(audits(migrator)) == 1 and people(talk.crm.a) == before
    migrator.execute("UPDATE channel_accounts SET deleted_at = now()")  # borrada mientras tanto
    with tenant_scope(webhook(talk.crm.a)) as scope:
        late = contacts_sync.receive(scope, talk.account, sent[0], 1)
    assert late == ("IGNORED", "NOT_AUTHORIZED")


# --- La base protege lo que la aplicación promete -----------------------------------------------


def moved(org: UUID, pk: UUID, state: str) -> str | None:
    """Un `UPDATE` crudo como `crm_app`; devuelve la restricción que lo rechaza, o `None`."""
    sql = "UPDATE channel_accounts SET contacts_sync_state = %s WHERE id = %s"
    if state == "REQUESTED":  # F7-13d2: con quién y cuándo
        sql = sql.replace(" WHERE", ", contacts_sync_requested_by = gen_random_uuid(),"
                          " contacts_sync_requested_at = now() WHERE")  # fmt: skip
    with tenant_scope(ctx(org)):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, [state, pk])
        except IntegrityError as error:
            return str(error.__cause__.diag.constraint_name)  # type: ignore[union-attr]
    return None


def test_the_database_allows_only_forward_transitions_and_only_in_coexistence(
    orgs: dict[str, UUID], migrator: DB
) -> None:
    org, guard = orgs["A"], "channel_accounts_contacts_sync_guard"
    mine = coex(org)
    for state in ("IN_PROGRESS", "COMPLETE"):  # sin pedir, nada avanza
        assert moved(org, mine, state) == guard, state
    for step, refused in (("REQUESTED", ("NOT_REQUESTED",)),
                          ("IN_PROGRESS", ("REQUESTED", "NOT_REQUESTED")),
                          ("COMPLETE", ("IN_PROGRESS", "REQUESTED", "NOT_REQUESTED"))):  # fmt: skip
        assert moved(org, mine, step) is None, step
        for back in refused:
            assert moved(org, mine, back) == guard, (step, back)
    for final in ("DECLINED", "EXPIRED"):
        other = coex(org, number=f"10000000000009{len(final)}", waba=WABA_B)
        assert moved(org, other, final) is None
        for back in ("NOT_REQUESTED", "REQUESTED", "IN_PROGRESS", "COMPLETE"):
            assert moved(org, other, back) == guard, (final, back)
    plain = account(org, number="100000000000089", waba="100000000000096")
    assert moved(org, plain, "REQUESTED") == "channel_accounts_contacts_ck"  # solo coexistencia
    assert moved(org, plain, "BOGUS") is not None  # ningún estado fuera de la lista
    with pytest.raises(IntegrityError) as born:  # nace sin pedir: como `crm_app`
        account(org, number="100000000000095", waba="100000000000094",
                connection_mode="COEXISTENCE", coexistence_onboarded_at=timezone.now(),
                contacts_sync_state="REQUESTED")  # fmt: skip
    assert born.value.__cause__.diag.constraint_name == guard  # type: ignore[union-attr]
    found = migrator.execute(
        "SELECT convalidated FROM pg_constraint WHERE conname = 'channel_accounts_contacts_ck'"
    ).fetchone()
    assert found == (True,)
    definer = migrator.execute(
        "SELECT prosecdef FROM pg_proc WHERE proname = 'channel_accounts_contacts_sync_guard'"
    ).fetchone()
    assert definer == (False,)


def test_the_previous_image_write_shapes_still_pass(orgs: dict[str, UUID], migrator: DB) -> None:
    """ADR-033 §7: la imagen anterior no nombra la columna; inserta y actualiza como siempre."""
    org = orgs["A"]
    mine = coex(org)
    names = migrator.execute(
        "SELECT string_agg(quote_ident(column_name), ', ') FROM information_schema.columns"
        " WHERE table_name = 'channel_accounts' AND column_name NOT IN ('id', 'status',"
        " 'contacts_sync_state', 'external_account_id', 'status_detail', 'credential_id')"
        " AND column_name NOT LIKE '%%_sync_requested_%%'"  # F7-13d2: tampoco las nombra
    ).fetchone()[0]  # type: ignore[index]
    with tenant_scope(ctx(org)), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE channel_accounts SET status = 'DISCONNECTED', status_detail = NULL,"
            " history_sync_progress = 1, version = version + 1 WHERE id = %s", [mine]
        )  # fmt: skip
        cursor.execute(
            f"INSERT INTO channel_accounts (id, external_account_id, status, {names})"  # noqa: S608
            f" SELECT gen_random_uuid(), '100000000000091', 'DISCONNECTED', {names}"
            " FROM channel_accounts WHERE id = %s", [mine]
        )  # fmt: skip
    states = migrator.execute("SELECT contacts_sync_state FROM channel_accounts").fetchall()
    assert states == [("NOT_REQUESTED",)] * 2
