# PLANTILLA · Política de equipos, contraseñas y formación

> **Plantilla genérica en borrador. No es asesoría legal ni una política aprobada.** Es un punto de partida para el propietario y para quien lo asesore en lo legal, que la adaptan, la aprueban y la firman **fuera de este repositorio**. El repositorio es **público**: aquí nunca se escriben el nombre de la empresa, personas, correos, teléfonos, dominios, servidores, proveedores ni el inventario de equipos. Los marcadores `<…>` se completan solo en la copia del propietario. Lo marcado **Pendiente** no existe todavía y no se puede declarar como hecho. Índice y estados: [README](README.md).

| Campo                  | Valor                                         |
| ---------------------- | --------------------------------------------- |
| Organización           | `<razón social>`                              |
| Versión                | `<n.º de versión>`                            |
| Aprobada y firmada por | `<nombre y cargo de la dirección>`            |
| Fecha de aprobación    | `<AAAA-MM-DD>`                                |
| Próxima revisión       | `<AAAA-MM-DD>` (como máximo 12 meses después) |
| Responsable            | `<cargo>`                                     |

## 1. Alcance

Todo equipo (ordenador, teléfono o tableta) con el que una persona entra al CRM, a su servidor, al repositorio o a la cuenta de un proveedor. Equipos personales: `<permitidos con estas mismas reglas / no permitidos>`. El inventario (equipo, persona, cifrado, antivirus, fecha de la última comprobación) se lleva en `<lugar, fuera del repositorio>`.

## 2. Reglas de los equipos

Estas reglas dependen de cada equipo y no del CRM: su estado es **Propietario** hasta que el inventario muestre que se cumplen.

1. **Sistema al día:** un sistema operativo con soporte y las actualizaciones automáticas activas.
2. **Antivirus:** el antivirus o la protección del sistema operativo, o `<herramienta>`, activos, con las firmas al día y un análisis completo al menos `<frecuencia>`.
3. **Bloqueo de pantalla:** automático tras **`<n>` minutos** sin uso (como máximo 15), con contraseña, PIN o biometría.
4. **Cifrado del disco** del sistema operativo activado.
5. **Contraseñas:** únicas por servicio, guardadas en `<gestor de contraseñas aprobado>`; nunca en notas, hojas de cálculo ni chats.
6. **Segundo factor** en el CRM y en toda cuenta de administración ([política de control de acceso](politica-control-acceso.md#4-reglas)).
7. **Datos de clientes:** no se descargan ni se copian fuera del CRM salvo para la tarea que lo exige, y se borran al terminarla.
8. **Redes públicas:** `<regla, p. ej., solo con la conexión del teléfono o una VPN aprobada>`.
9. **Pérdida o robo:** se avisa en el momento como un incidente ([política de respuesta a incidentes](politica-respuesta-incidentes.md#23-contener)).
10. **Baja:** el equipo de la organización se devuelve y se borra; en un equipo personal se cierran las sesiones y se borran los datos de la organización.

## 3. Lo que el CRM ya hace por su lado

Estos controles no sustituyen a los del equipo, pero limitan el daño de uno perdido:

| Control                                                                                                   | Evidencia                                                                                                                            | Estado                                                      |
| --------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- |
| La sesión caduca tras 12 h sin uso y a los 7 días; suspender la membresía revoca sus sesiones             | [ADR-003](../adr/ADR-003-auth-session.md) §2                                                                                         | Hecho                                                       |
| Cookie de sesión `__Host-`, `Secure`, `HttpOnly` y `SameSite=Lax`                                         | ADR-003 §2                                                                                                                           | Hecho                                                       |
| Contraseñas de al menos 12 caracteres contra listas de contraseñas comunes, Argon2id y límite de intentos | [base.py](../../backend/config/settings/base.py); ADR-003 §2                                                                         | Hecho                                                       |
| Segundo factor TOTP para Owner, Administrador y permisos sensibles                                        | [ADR-023](../adr/ADR-023-mfa-totp.md) §9; imposición técnica en modo aviso ([ADR-038](../adr/ADR-038-mfa-membership-policy-hook.md)) | **Pendiente** la imposición técnica                         |
| Ninguna clave de API ni secreto llega al navegador                                                        | [security-boundaries.md §5](../architecture/security-boundaries.md#5-secretos-dónde-vive-cada-uno)                                   | Hecho                                                       |
| Los archivos que envían los clientes se analizan con ClamAV antes de abrirse                              | `core.antivirus` (F7-15); `clamd` en `infra/prod` (F7b-TT-D3)                                                                        | Hecho en el código; **Pendiente** comprobarlo en producción |

**El servidor también es un equipo.** Tiene actualizaciones de seguridad automáticas ([production-first-boot.md §1](../runbooks/production-first-boot.md#1-el-servidor)). ClamAV analiza los archivos de los clientes, no el sistema del servidor: un antivirus o un HIPS del propio servidor es **Pendiente** (brecha B8, decisión D-TT-06).

## 4. Formación

- **Al incorporarse**, antes de recibir acceso, y **una vez al año** (`<duración>`), cada persona con acceso hace una formación breve de seguridad sobre: reconocer el phishing y los mensajes falsos de soporte; contraseñas, gestor y segundo factor; cómo tratar los datos de los clientes; cómo y a quién avisar de un incidente; y que el repositorio del CRM es público (nunca datos, nombres ni secretos en él).
- La imparte `<cargo o proveedor>` con `<material>`.
- Cada sesión se anota en el [registro](registro-revisiones.md#2-formación). **Estado: Pendiente** hasta la primera sesión anotada.

## 5. Firma

| Aprobada por | Cargo     | Fecha          | Firma     |
| ------------ | --------- | -------------- | --------- |
| `<nombre>`   | `<cargo>` | `<AAAA-MM-DD>` | `<firma>` |

## English summary (for the DSPR)

**Endpoint, password and awareness policy of `<company>`, version `<n>`, approved by `<senior leadership role>` on `<date>`.** It applies to every device used to reach the CRM, its server, the code repository or a provider account; devices are tracked in `<inventory>`. Each device must run a supported, auto-updating operating system, have active anti-virus with current signatures and a full scan every `<frequency>`, **lock the screen automatically after at most `<n>` (≤ 15) minutes**, and use full-disk encryption. Passwords are unique and kept in `<approved password manager>`; MFA is used on the CRM and on every administrator account. Lost or stolen devices are reported at once as incidents. The CRM itself limits the impact of a lost device: sessions expire after 12 h idle and 7 days absolute and can be revoked; session cookies are `__Host-`, `Secure`, `HttpOnly`; passwords need at least 12 characters, are checked against common passwords and hashed with Argon2id, with sign-in attempt limits; no API key reaches the browser; customer files are scanned with ClamAV. **Security awareness training** is given on joining and at least once a year and recorded in `<register>`. **Pending:** technical enforcement of MFA in the CRM, anti-virus or HIPS on the server host, the device inventory and the first recorded training session.
