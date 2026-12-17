"""Simulador local de Gmail y del OAuth de Google (F12-01, ADR-052 §11), con el patrón de ADR-041:
`api` es el OAuth de Google y la Gmail API v1 falsos y `server` los sirve por http en el stack de
desarrollo. Sin red hacia Google ni credenciales reales: todos los valores son ficticios.

ADR-052 sigue `Proposed` (decisión abierta del propietario, #1299): los alcances, los hosts y el
flujo de tokens de aquí son la copia del borrador para el simulador, no una decisión tomada.
"""

ADDRESS = "buzon@negocio-sim.example"  # el buzón conectado (RFC 2606: nunca un dominio real)
CLIENT_ID = "gmail-sim-client-id-not-real"
CLIENT_SECRET = "gmail-sim-client-secret-not-real"  # noqa: S105 — ficticio
# Los dos alcances del borrador de ADR-052 §3 (Proposed, #1299); cualquier otro es `invalid_scope`.
READONLY = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
SCOPES = frozenset({READONLY, SEND})
