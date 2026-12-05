"""Webhooks de la coexistencia con la app WhatsApp Business (ADR-032 §3 y §11, F7-13c): los ecos
de lo enviado desde el teléfono (`smb_message_echoes`), el historial (`history`), la libreta
(`smb_app_state_sync`) y el ciclo de vida (`account_update`), firmados como `webhooks.deliver`.

Formas leídas el 2026-12-05 en las páginas de referencia de cada campo [S6]–[S9] y en la de
coexistencia [S1] de ADR-032. Lo que esas páginas no muestran va marcado SIN CONFIRMAR; el
procesador no debe tomarlo como premisa. Todos los ids, teléfonos y nombres son ficticios.
"""

from typing import Any

from tests.meta_sim.webhooks import (
    BSUID,
    CUSTOMER,
    DISPLAY_NUMBER,
    MEDIA_HOST,
    PHONE_NUMBER_ID,
    WABA_ID,
    Delivery,
    deliver,
    encode,
)

OWNER_BUSINESS_ID = "100000000000003"  # la cartera de la tienda (`waba_info.owner_business_id`)
PARTNER_BUSINESS_ID = "100000000000004"  # la nuestra, como Tech Provider
AT = 1_700_000_000
STATUSES = ("DELIVERED", "ERROR", "PENDING", "PLAYED", "READ", "SENT")  # [S7], en mayúsculas
ECHO_KINDS = ("text", "image", "video", "document", "edit", "revoke")  # [S6]
# [S9]: `reason` y `initiated_by` de `disconnection_info`, solo en `PARTNER_REMOVED`.
REASONS = ("ACCOUNT_DISCONNECTED", "BUSINESS_DOWNGRADE", "CHANGE_NUMBER", "COMPANION_INACTIVITY",
           "PRIMARY_INACTIVITY", "USER_RE_REGISTERED")  # fmt: skip
INITIATED_BY = ("USER", "SYSTEM")
ACCOUNT_EVENTS = ("PARTNER_ADDED", "PARTNER_REMOVED", "ACCOUNT_OFFBOARDED", "ACCOUNT_RECONNECTED")
DECLINED = 2593109  # [S1] [S7]: el negocio no compartió el historial


def signed(field: str, value: dict[str, Any], *, waba_id: str = WABA_ID, **entry: Any) -> Delivery:
    """El sobre de siempre con un solo cambio `field`; `entry` añade claves a la entrada."""
    body = {
        "object": "whatsapp_business_account",
        "entry": [{"id": waba_id, **entry, "changes": [{"field": field, "value": value}]}],
    }
    return deliver(encode(body))  # fmt: skip


def numbered(**rows: Any) -> dict[str, Any]:
    """El `value` de los tres campos que traen el número: producto y `metadata` [S6]–[S8]."""
    metadata = {"display_phone_number": DISPLAY_NUMBER, "phone_number_id": PHONE_NUMBER_ID}
    return {"messaging_product": "whatsapp", "metadata": metadata, **rows}


def _person(phone: str | None, user_id: str, username: str | None) -> dict[str, Any]:
    found: dict[str, Any] = {"user_id": user_id}  # el BSUID va siempre; el teléfono puede faltar
    if phone is not None:
        found["wa_id"] = phone
    if username is not None:
        found["profile"] = {"username": username}
    return found


def _media(kind: str, number: int) -> dict[str, Any]:
    """SIN CONFIRMAR: [S6] no muestra un eco de medio suelto; se usa el objeto `image` de su
    ejemplo de `edit` (`caption`, `mime_type`, `sha256`, `id`, `url`) para los tres tipos."""
    mime = {"image": "image/jpeg", "video": "video/mp4", "document": "application/pdf"}[kind]
    found = {"mime_type": mime, "sha256": "0" * 64, "id": f"{880000 + number}",
             "url": f"https://{MEDIA_HOST}/sim/{kind}/{number}"}  # fmt: skip
    return found | ({"filename": "documento.pdf"} if kind == "document" else {"caption": "Foto"})


def echo(
    kind: str = "text", *, wamid: str = "wamid.SIMECHO000001", to: str | None = CUSTOMER,
    to_user_id: str = BSUID, target: str = "wamid.SIMECHO000000", body: str = "Desde el teléfono",
    at: int = AT,
) -> dict[str, Any]:  # fmt: skip
    """Un ítem de `message_echoes[]`: `from` es el número del negocio; `to=None` lo omite (cliente
    con nombre de usuario y sin teléfono), y `to_user_id` va siempre [S6]. `edit` y `revoke` apuntan
    a `target` con `original_message_id`; `edit` lleva el mensaje nuevo en `message`, con el
    `context` del ejemplo de Meta (`M0`, SIN CONFIRMAR qué es)."""
    found: dict[str, Any] = {"from": DISPLAY_NUMBER, "to": to, "to_user_id": to_user_id,
                             "id": wamid, "timestamp": str(at), "type": kind}  # fmt: skip
    if to is None:
        del found["to"]
    if kind == "text":
        found["text"] = {"body": body}
    elif kind == "revoke":
        found["revoke"] = {"original_message_id": target}
    elif kind == "edit":
        image = _media("image", 0) | {"caption": body}
        new = {"context": {"id": "M0"}, "type": "image", "image": image}
        found["edit"] = {"original_message_id": target, "message": new}
    elif kind in ECHO_KINDS:
        found[kind] = _media(kind, ECHO_KINDS.index(kind))
    else:
        raise ValueError(f"el teléfono no envía ecos {kind!r}")
    return found


def echoes(*items: dict[str, Any], username: str | None = None) -> Delivery:
    """`smb_message_echoes`: los ecos y un contacto por destinatario (`wa_id` solo si hay `to`)."""
    people = {(e.get("to"), e["to_user_id"]) for e in items}
    contacts = [_person(phone, user, username) for phone, user in sorted(people, key=str)]
    return signed("smb_message_echoes", numbered(contacts=contacts, message_echoes=list(items)))


def said(
    body: str, *, wamid: str, business: bool = False, status: str = "READ",
    phone: str | None = CUSTOMER, user_id: str = BSUID, kind: str = "text", at: int = AT,
) -> dict[str, Any]:  # fmt: skip
    """Un mensaje de un hilo del historial [S7]. Sin `to`: si `from` es el número del negocio, lo
    envió el negocio (y no hay `from_user_id`); si lo envió el cliente, `from` es su teléfono (falta
    si no se conoce) y `from_user_id` su BSUID. `media_placeholder` no trae objeto ni id."""
    if status not in STATUSES:
        raise ValueError(status)
    found: dict[str, Any] = {"id": wamid, "timestamp": str(at), "type": kind}
    if business:
        found["from"] = DISPLAY_NUMBER
    else:
        found |= {"from_user_id": user_id} | ({"from": phone} if phone is not None else {})
    if kind == "text":
        found["text"] = {"body": body}
    return found | {"history_context": {"status": status}}


def thread(
    *messages: dict[str, Any], phone: str | None = CUSTOMER, user_id: str = BSUID,
    username: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Un hilo: `id` es el teléfono del cliente y falta sin él, como `context.wa_id`; `username`
    va en `context.username` si el cliente adoptó uno [S7]."""
    context = _person(phone, user_id, None) | ({"username": username} if username else {})
    found: dict[str, Any] = {"context": context, "messages": list(messages)}
    return ({"id": phone} if phone is not None else {}) | found


def chunk(
    *threads: dict[str, Any], phase: int = 0, order: int = 1, progress: int = 100
) -> dict[str, Any]:
    """Un trozo de `history[]`: `phase` 0/1/2 (días 0–1, 1–90, 90–180), `chunk_order` y
    `progress` (100 = terminado), enteros [S7]."""
    return {"metadata": {"phase": phase, "chunk_order": order, "progress": progress},
            "threads": list(threads)}  # fmt: skip


def history(*chunks: dict[str, Any]) -> Delivery:
    return signed("history", numbered(history=list(chunks)))


def conversation(n: int, *, phase: int = 0) -> dict[str, Any]:
    """Un hilo corto: el cliente pregunta y el negocio responde (ids distintos por `n`)."""
    return thread(
        said(f"Pregunta {n}", wamid=f"wamid.SIMHIST{phase}{n:05d}0", at=AT - n * 60),
        said(f"Respuesta {n}", wamid=f"wamid.SIMHIST{phase}{n:05d}1", at=AT - n * 60 + 5,
             business=True, status="DELIVERED"),
    )  # fmt: skip


def phased(
    order: tuple[tuple[int, int], ...] = ((1, 2), (0, 1), (1, 1), (1, 1), (2, 1)),
) -> list[Delivery]:
    """Trozos que llegan desordenados y repetidos, `(phase, chunk_order)` en orden de llegada: un
    trozo repetido es el mismo cuerpo, con la misma firma (Meta reintenta). `progress` sube con la
    fase y es 100 en el último trozo de la última."""
    last = max(order)
    return [
        history(chunk(conversation(phase * 10 + n, phase=phase), phase=phase, order=n,
                      progress=100 if (phase, n) == last else 30 * phase + 10 * n))
        for phase, n in order
    ]  # fmt: skip


def large(size: int = 2_900_000) -> Delivery:
    """Un trozo con miles de mensajes («un solo webhook podría describir miles» [S7]) cuyo cuerpo
    firmado mide al menos `size` bytes (por defecto, cerca de los 3 MB que admite Meta [S10])."""
    per = len(encode([conversation(n) for n in range(1, 101)])) / 100
    threads = [conversation(n) for n in range(1, int(size / per) + 2)]
    found = history(chunk(*threads))
    while len(found.body) < size:  # los ids y textos crecen con `n`: casi nunca entra
        threads += [conversation(len(threads) + n) for n in range(1, 51)]
        found = history(chunk(*threads))
    return found


def declined() -> Delivery:
    """El rechazo del historial: `history[0]` solo con `errors` [S7]. [S7] no muestra el sobre ni
    `field`: el `history` del sobre es SIN CONFIRMAR."""
    text = "History sync is turned off by the business from the WhatsApp Business App"
    details = {"details": "History sharing is turned off by the business"}
    error = {"code": DECLINED, "title": text, "message": text, "error_data": details}
    return signed("history", numbered(history=[{"errors": [error]}]))


def contact(
    action: str = "add", *, phone: str | None = CUSTOMER, user_id: str = BSUID,
    name: str = "Cliente Libreta", username: str | None = None, at: int = AT,
) -> dict[str, Any]:  # fmt: skip
    """Un ítem de `state_sync[]` [S8]: `add` es también «editado»; `remove` va sin los nombres;
    `phone=None` omite `phone_number` (nombre de usuario sin teléfono, en `contact.username`)."""
    if action not in ("add", "remove"):
        raise ValueError(action)
    found: dict[str, Any] = {"user_id": user_id}
    if action == "add":
        found = {"full_name": name, "first_name": name.split()[0], **found}
    if phone is not None:
        found["phone_number"] = phone
    if username is not None:
        found["username"] = username
    return {"type": "contact", "contact": found, "action": action,
            "metadata": {"timestamp": str(at)}}  # fmt: skip


def contacts(*items: dict[str, Any]) -> Delivery:
    return signed("smb_app_state_sync", numbered(state_sync=list(items)))


def account(
    event: str, *, reason: str | None = None, initiated_by: str | None = None,
    waba_id: str = WABA_ID, at: int = AT,
) -> Delivery:  # fmt: skip
    """`account_update` [S9]: sin `messaging_product` ni `metadata` (ni `phone_number_id`), con
    `entry.time`. `PARTNER_*` llevan `waba_info`; su `entry.id` es aquí una cartera del socio, como
    en los ejemplos de [S9] (coincide con un `solution_partner_business_ids`; SIN CONFIRMAR).
    `ACCOUNT_OFFBOARDED` y `ACCOUNT_RECONNECTED` traen solo `event`, y su `entry.id` es el WABA
    (SIN CONFIRMAR: [S9] no lo dice; el ejemplo de [S1] usa ese mismo número como `waba_id`).
    `disconnection_info` solo en `PARTNER_REMOVED` [S1] [S9]."""
    if event not in ACCOUNT_EVENTS:
        raise ValueError(event)
    value: dict[str, Any] = {"event": event}
    partner = event.startswith("PARTNER_")
    if partner:
        value["waba_info"] = {"waba_id": waba_id, "owner_business_id": OWNER_BUSINESS_ID}
    if reason is not None or initiated_by is not None:
        if event != "PARTNER_REMOVED" or reason not in REASONS or initiated_by not in INITIATED_BY:
            raise ValueError("disconnection_info")
        value["disconnection_info"] = {"reason": reason, "initiated_by": initiated_by}
    return signed("account_update", value, waba_id=PARTNER_BUSINESS_ID if partner else waba_id,
                  time=at)  # fmt: skip


def catalogue() -> dict[str, Delivery]:
    """Cada forma de ADR-032 §3 firmada como Meta: la recorren las pruebas del simulador y las del
    webhook de F7-13f."""
    no_phone = echo(wamid="wamid.SIMECHO000009", to=None)
    found = {f"echo_{k}": echoes(echo(k, wamid=f"wamid.SIMECHO00000{i}"))
             for i, k in enumerate(ECHO_KINDS, start=1)}  # fmt: skip
    return found | {
        "echo_no_phone": echoes(no_phone, username="cliente.sim"),
        "history": history(chunk(conversation(1))),
        "history_no_phone": history(chunk(thread(
            said("Hola", wamid="wamid.SIMHIST000009", phone=None), phone=None,
            username="cliente.sim"))),
        "history_media": history(chunk(thread(
            said("", wamid="wamid.SIMHIST000008", kind="media_placeholder", status="PLAYED")))),
        "history_declined": declined(),
        "contact_add": contacts(contact()),
        "contact_remove": contacts(contact("remove")),
        "contact_no_phone": contacts(contact(phone=None, username="cliente.sim")),
        "partner_added": account("PARTNER_ADDED"),
        "partner_removed": account("PARTNER_REMOVED"),
        "partner_removed_by_phone": account("PARTNER_REMOVED", reason="ACCOUNT_DISCONNECTED",
                                            initiated_by="USER"),
        "account_offboarded": account("ACCOUNT_OFFBOARDED"),
        "account_reconnected": account("ACCOUNT_RECONNECTED"),
    }  # fmt: skip
