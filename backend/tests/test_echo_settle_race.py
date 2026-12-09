"""F7-13d17 (#1406, ADR-032 §4): el eco del teléfono de un envío del CRM registrado antes de que el
despachador guarde la respuesta de ese envío. PostgreSQL real con `crm_app`; el envío sale por el
despachador real (`tasks.deliver`) contra la Graph API falsa y el eco entra por el webhook y la
ingesta reales del simulador, en otra conexión. Nada llama a Meta; los `wamid` son sintéticos.

Los dos caminos necesitan además que Meta mande el eco de un envío de la Cloud API, algo sin
verificar (ADR-032 §4, «SIN VERIFICAR 3»): P1, el envío sigue `SENDING` pasados los intentos de la
carrera (solo con el barredor parado: el plazo de 15 min lo cierra antes); P2, el `to` del eco es
un número que `variants` no relaciona con el teléfono del contacto y el eco no espera."""

import logging
import threading
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from django.db import IntegrityError, connection, transaction

from apps.conversations import commands, ingress, tasks
from apps.conversations.channels import Claim, SendResult, adapter_for
from apps.conversations.models import Message
from core.tenancy.scope import tenant_scope
from tests.meta_sim import coexistence as sim
from tests.meta_sim import webhooks
from tests.meta_sim.webhooks import CUSTOMER, PHONE_NUMBER_ID, WABA_ID
from tests.test_coexistence_echoes import chat, echo, now_at, sending, talk, webhook
from tests.test_contacts_api import crm, real_stack
from tests.test_conversations_dispatch import Retrying
from tests.test_memberships import ctx
from tests.test_meta_webhook import channel, post
from tests.test_webhook_ingress import force
from tests.test_whatsapp_outbound import graph, redis

__all__ = ["channel", "crm", "graph", "real_stack", "redis", "talk"]  # las fixtures, para pytest
pytestmark = pytest.mark.usefixtures("tenant_db", "no_realtime_broker")
DB = psycopg.Connection[Any]
WAMID = "wamid.SIMOUT000001"  # el primero que devuelve la Graph API falsa
OTHER = "51988877766"  # P2: el número con el que Meta nombra al cliente no es el del contacto
LAST = ingress.ECHO_RACE_ATTEMPTS  # forzado así, el reclamo siguiente ya no espera a la carrera
PATHS = {  # (`to` del eco, intentos que se fuerzan tras el primero, lo que deja cada procesado)
    "P1-sending-past-the-race-attempts": (CUSTOMER, [LAST], ["FAILED", "PROCESSED"]),
    "P2-echo-to-outside-the-contact-variants": (OTHER, [], ["PROCESSED"]),
}  # fmt: skip


def queue(talk: SimpleNamespace) -> Message:
    """La respuesta de ana al cliente, en cola por el comando real (`QUEUED`)."""
    with tenant_scope(ctx(talk.crm.a, talk.crm.ana)) as scope:
        made, _ = commands.record_outbound(
            scope, conversation_id=talk.conversation.pk, client_message_id=uuid4(),
            body="Del CRM", purpose="CUSTOMER_REPLY",
        )  # fmt: skip
        return made


class EchoFirst:
    """El adaptador real (Graph API falsa); antes de devolver la respuesta, el eco de ese mismo
    envío entra por el webhook y lo procesa otro worker, en otra conexión."""

    def __init__(self, migrator: DB, to: str, attempts: list[int]) -> None:
        self.migrator, self.to, self.attempts = migrator, to, attempts
        self.seen: list[str] = []  # el estado en que deja cada procesado al eco (uno por vez)

    def arrive(self, wamid: str) -> None:
        post(sim.echoes(echo(wamid=wamid, to=self.to)))
        self.seen.extend(ingress.process())
        for attempt in self.attempts:  # el reintento llega con esos intentos ya gastados
            force(self.migrator, webhooks.key("echo", wamid),
                  f"next_attempt_at = now(), attempts = {attempt}")  # fmt: skip
            self.seen.extend(ingress.process())

    def send(self, claim: Claim) -> SendResult:
        result = adapter_for(claim.platform).send(claim)
        assert result.ok and result.external_id == WAMID
        failure: list[BaseException] = []

        def worker() -> None:
            try:
                self.arrive(WAMID)
            except BaseException as error:  # noqa: BLE001 — se comprueba en el hilo principal
                failure.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=60)
        assert failure == []
        return result


def statuses(migrator: DB, message_id: Any) -> list[Any]:
    return [
        row[0]
        for row in migrator.execute(
            "SELECT changes->'delivery_status'->>1 FROM audit_logs WHERE entity_id = %s"
            " AND action = 'message.delivery_changed' ORDER BY occurred_at, id",
            [message_id],
        ).fetchall()
    ]


def delivered(wamid: str) -> dict[str, int]:
    """Un `delivered` de Meta para ese id, por el webhook y la ingesta reales."""
    found = webhooks.status(wamid, "delivered", at=now_at(1))
    value = webhooks.value(statuses=[found], phone_number_id=PHONE_NUMBER_ID)
    post(webhooks.deliver(webhooks.encode(webhooks.envelope(value, waba_id=WABA_ID))))
    return ingress.process()


@pytest.mark.parametrize("path", sorted(PATHS))
def test_the_echo_registered_before_the_settle_leaves_the_crm_send_sent_and_no_error(
    talk: SimpleNamespace, migrator: DB, graph: Any, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    org, (to, attempts, expected) = talk.crm.a, PATHS[path]
    caplog.set_level(logging.INFO)
    sent, adapter = queue(talk), EchoFirst(migrator, to, attempts)
    tasks.deliver(Retrying(0), org, sent.pk, resolve=lambda _: adapter)  # sin excepción
    assert adapter.seen == expected  # el eco quedó registrado antes del cierre del envío
    by_id = {m.pk: m for m in chat(org).messages}
    [phone] = [m for m in by_id.values() if m.external_message_id == WAMID]
    assert (phone.origin, phone.sender_type, phone.delivery_status) == (
        "PHONE_APP", "BUSINESS_APP", "SENT",
    )  # fmt: skip
    crm_send = by_id[sent.pk]
    assert (crm_send.delivery_status, crm_send.external_message_id) == ("SENT", None)
    assert crm_send.sent_at is not None and statuses(migrator, sent.pk) == ["SENDING", "SENT"]
    assert "inbox.settle_echo_conflict" in caplog.text
    # Los estados de Meta siguen al eco, que tiene el id, y se aplican una vez: el envío no cambia.
    assert delivered(WAMID) == {"PROCESSED": 1}
    assert delivered(WAMID) == {}  # el mismo estado otra vez: la ingesta ya lo tiene
    after = {m.pk: m for m in chat(org).messages}
    assert (after[phone.pk].delivery_status, after[sent.pk].delivery_status) == (
        "DELIVERED", "SENT",
    )  # fmt: skip
    assert statuses(migrator, phone.pk) == ["DELIVERED"] and len(after) == len(by_id)
    assert WAMID not in caplog.text


def test_without_the_constraint_check_the_settle_raises_and_leaves_the_send_stuck(
    talk: SimpleNamespace, migrator: DB, graph: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lo de antes de #1406, y lo que hace hoy cualquier `IntegrityError` que no sea ese índice: el
    choque sube desde la tarea (sin el `wamid` en su texto: la RLS de `messages` lo deja fuera del
    `DETAIL`, #1404) y el envío queda `SENDING` hasta el plazo, con el eco aparte."""
    org = talk.crm.a
    to, attempts, _ = PATHS["P1-sending-past-the-race-attempts"]
    monkeypatch.setattr(commands, "external_conflict", lambda error: False)
    sent, adapter = queue(talk), EchoFirst(migrator, to, attempts)
    with pytest.raises(IntegrityError) as caught:
        tasks.deliver(Retrying(0), org, sent.pk, resolve=lambda _: adapter)
    assert caught.value.__cause__.diag.constraint_name == "messages_external_uq"  # type: ignore[union-attr]
    assert WAMID not in str(caught.value)  # la RLS de `messages` deja el valor fuera del `DETAIL`
    by_id = {m.pk: m for m in chat(org).messages}
    assert (by_id[sent.pk].delivery_status, by_id[sent.pk].external_message_id) == ("SENDING", None)
    assert [m.origin for m in by_id.values() if m.external_message_id == WAMID] == ["PHONE_APP"]


def test_an_echo_written_by_the_old_image_during_the_deploy_window_is_settled_around(
    talk: SimpleNamespace, migrator: DB, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-033 §7: la imagen anterior (la misma ingesta, sin la defensa en el cierre) registra el
    eco mientras el envío sigue `SENDING`; el cierre de la nueva no lanza, lo deja `SENT` sin el
    id y con su `DELIVERED`; una segunda respuesta ya no cambia nada."""
    org, wamid = talk.crm.a, "wamid.SIMECHO000012"
    crm_send = sending(org, talk.conversation)
    with tenant_scope(webhook(org)) as scope:
        phone, created = commands.record_echo(
            scope, contact_id=talk.conversation.contact_id, channel_account_id=talk.account,
            external_message_id=wamid, body="Del CRM", message_type="TEXT", provider_at=None,
            alert=None,
        )  # fmt: skip
    assert created
    caplog.set_level(logging.INFO)
    result = SendResult(True, external_id=wamid, delivered=True)
    with tenant_scope(ctx(org)) as scope:
        done = commands.settle_outbound(scope, message_id=crm_send.pk, result=result)
    assert done is not None
    assert (done.delivery_status, done.external_message_id) == ("DELIVERED", None)
    assert statuses(migrator, crm_send.pk) == ["SENT", "DELIVERED"]
    with tenant_scope(ctx(org)):
        kept = Message.objects.get(pk=phone.pk)
    assert (kept.external_message_id, kept.origin, kept.delivery_status) == (
        wamid, "PHONE_APP", "SENT",
    )  # fmt: skip
    assert "inbox.settle_echo_conflict" in caplog.text and wamid not in caplog.text
    with tenant_scope(ctx(org)) as scope:
        assert commands.settle_outbound(scope, message_id=crm_send.pk, result=result) is None


def test_only_the_external_id_index_is_a_conflict(talk: SimpleNamespace) -> None:
    """La restricción se reconoce por `diag.constraint_name`, nunca por el texto del error."""
    org, client = talk.crm.a, uuid4()
    with tenant_scope(ctx(talk.crm.a, talk.crm.ana)) as scope:
        commands.record_outbound(
            scope, conversation_id=talk.conversation.pk, client_message_id=client,
            body="Uno", purpose="CUSTOMER_REPLY",
        )  # fmt: skip

    def twice(**fields: Any) -> IntegrityError:
        with tenant_scope(ctx(org)), pytest.raises(IntegrityError) as caught:
            with transaction.atomic():
                for _ in range(1 if "client_message_id" in fields else 2):
                    Message.objects.create(
                        conversation=talk.conversation, channel_account_id=talk.account,
                        direction="OUTBOUND", sender_type="SYSTEM", body="Dos",
                        **{"delivery_status": "SENDING"} | fields,
                    )  # fmt: skip
        return caught.value

    assert commands.external_conflict(twice(external_message_id="wamid.SIMECHO000013"))
    assert not commands.external_conflict(twice(client_message_id=client))
    assert not commands.external_conflict(twice(delivery_status="BOGUS"))  # un `CHECK`
    assert not commands.external_conflict(IntegrityError("messages_external_uq"))
