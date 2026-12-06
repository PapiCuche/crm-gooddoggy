# PLANTILLA · Política de control de acceso

> **Plantilla genérica en borrador. No es asesoría legal ni una política aprobada.** Es un punto de partida para el propietario y para quien lo asesore en lo legal, que la adaptan, la aprueban y la firman **fuera de este repositorio**. El repositorio es **público**: aquí nunca se escriben el nombre de la empresa, personas, correos, teléfonos, dominios, servidores ni proveedores. Los marcadores `<…>` se completan solo en la copia del propietario. Lo marcado **Pendiente** no existe todavía y no se puede declarar como hecho. Índice y estados: [README](README.md).

| Campo                  | Valor                                         |
| ---------------------- | --------------------------------------------- |
| Organización           | `<razón social>`                              |
| Versión                | `<n.º de versión>`                            |
| Aprobada y firmada por | `<nombre y cargo de la dirección>`            |
| Fecha de aprobación    | `<AAAA-MM-DD>`                                |
| Próxima revisión       | `<AAAA-MM-DD>` (como máximo 12 meses después) |
| Responsable            | `<cargo>`                                     |
| Publicada en           | `<lugar donde el personal la consulta>`       |

## 1. Objeto

Cada persona y cada proceso tiene **solo el acceso que su función necesita** (mínimo privilegio y necesidad de conocer), concedido por **rol**, con una cuenta **nominal**, y revisado **al menos una vez al año**. Complementa la [política de seguridad de la información](politica-seguridad-informacion.md).

## 2. Principios

1. Ninguna cuenta compartida: cada persona entra con la suya.
2. El acceso se concede por rol, no persona a persona, y con el alcance más pequeño que sirva.
3. Las cuentas de administración tienen segundo factor.
4. El acceso se retira el mismo día en que deja de hacer falta.
5. Todo cambio de acceso queda registrado.

## 3. Sistemas y cómo se controla el acceso

| Sistema                                                           | Cómo se concede                                                                                                                                                                  | Evidencia técnica                                                                                                                                                                                                                             | Estado                                    |
| ----------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| CRM                                                               | Invitación a la organización y roles con permisos y alcance (propio, equipo, sucursal u organización); siempre queda un Owner activo                                             | [ADR-003](../adr/ADR-003-auth-session.md) §5; [ADR-017](../adr/ADR-017-member-administration-module.md); [ADR-020](../adr/ADR-020-invitations.md); [add-member.md](../runbooks/add-member.md); cada cambio de rol, permiso o estado se audita | Hecho                                     |
| Base de datos                                                     | El runtime usa `crm_app` (sin `BYPASSRLS`); solo el job de migraciones usa `crm_migrator`; el superusuario solo por el socket local, para los backups                            | [ADR-002](../adr/ADR-002-postgresql-rls.md) §1.1; [ADR-033](../adr/ADR-033-production-hosting.md) §6 y §8.1                                                                                                                                   | Hecho                                     |
| Servidor                                                          | Un usuario nominal con `sudo` por persona, entrada solo con clave SSH, sin `root` por SSH; nadie en el grupo `docker` (se usa `sudo docker`, que queda en el registro de `sudo`) | ADR-033 §2 y §6.2; [production-first-boot.md §1](../runbooks/production-first-boot.md#1-el-servidor)                                                                                                                                          | Hecho en modo dedicado; ver la nota de §4 |
| Secretos del servidor                                             | Archivos de `root` con modo `0600`, uno por destinatario; copia del propietario fuera del servidor                                                                               | ADR-033 §6; [ADR-022](../adr/ADR-022-secrets-at-rest.md)                                                                                                                                                                                      | Hecho                                     |
| Claves de los backups                                             | La clave privada nunca está en el servidor; la guardan el propietario y su suplente                                                                                              | [backup-restore.md §2](../runbooks/backup-restore.md#2-claves-quién-guarda-qué)                                                                                                                                                               | Hecho                                     |
| Repositorio, CI y aprobación de despliegues                       | Cuentas nominales con segundo factor; solo `<roles>` aprueban un despliegue                                                                                                      | [ADR-048](../adr/ADR-048-continuous-delivery-policy.md); [continuous-delivery.md](../runbooks/continuous-delivery.md)                                                                                                                         | Propietario                               |
| Proveedores (servidor, almacenamiento, correo, DNS, IA y canales) | Cuentas nominales con segundo factor; credenciales de API con el mínimo permiso: `<lista fuera del repositorio>`                                                                 | —                                                                                                                                                                                                                                             | **Pendiente** (brecha B7)                 |

## 4. Reglas

**Alta.** La pide `<cargo>` por escrito, con la función y el rol mínimo. En el CRM, por invitación (ADR-020); en el servidor, un usuario nominal con su clave SSH. Se anota en `<registro de altas, fuera del repositorio>`.

**Cambio de función.** Se quitan los roles que ya no hacen falta antes de dar los nuevos.

**Baja.** El mismo día: se suspende la membresía del CRM, lo que revoca sus sesiones en la misma transacción (ADR-003 §2; `apps.members`); se borran su usuario y su clave SSH del servidor; se quitan sus cuentas de los proveedores; y se rotan los secretos que conocía (ADR-033 §6.3).

**Contraseñas.** En el CRM: al menos 12 caracteres, contra listas de contraseñas comunes, que no sean solo números ni parecidas a los datos de la cuenta, guardadas con Argon2id y con límite de intentos de inicio de sesión ([base.py](../../backend/config/settings/base.py); ADR-003 §2). El CRM **no** exige clases de caracteres (mayúsculas o símbolos); si la política las exige, es **Pendiente**. Se recomienda un gestor de contraseñas: `<gestor aprobado>`.

**Segundo factor.** El CRM tiene TOTP ([ADR-023](../adr/ADR-023-mfa-totp.md)) y lo exige a quien tiene el rol Owner, el rol Administrador o algún permiso sensible (ADR-023 §9). En producción la imposición está en modo aviso (`MFA_ENFORCEMENT=warn`, [ADR-038](../adr/ADR-038-mfa-membership-policy-hook.md)): hasta pasar a `enforce`, que cada administrador lo active es un **procedimiento**, no un bloqueo técnico (**Pendiente**). En los demás sistemas, el segundo factor en toda cuenta de administración es del propietario (brecha B7).

**Sesiones.** El CRM cierra la sesión tras 12 h sin uso y a los 7 días en todo caso (ADR-003 §2). La opción de que cada persona cierre sus demás sesiones, prevista en ADR-003 §2, no existe todavía en la pantalla: **Pendiente**.

**Registros de acceso.** Se conservan: los inicios de sesión, los fallidos y los cierres en `platform_audit_logs` ([ADR-013](../adr/ADR-013-platform-audit.md)); los cambios dentro de la organización en `audit_logs` ([ADR-011](../adr/ADR-011-observability-and-logs.md)), los dos al menos 2 años; el uso de `sudo` en el servidor, durante `<plazo>`.

**Nota sobre el modo compartido.** Si el CRM corre en un servidor compartido con otra aplicación, el usuario que despliega esa aplicación está en el grupo `docker`, que equivale a `root`: puede leer los secretos y la base del CRM, y ADR-033 §6.2 no se cumple en ese servidor ([ADR-046](../adr/ADR-046-shared-host-variant.md), _Security implications_). Esta política debe declarar cuál de sus opciones eligió el propietario: `<aceptarlo por escrito / sacar a ese usuario del grupo docker / servidor dedicado>`.

## 5. Revisión anual de privilegios

Al menos una vez al año, y además tras una baja con acceso de administración o un incidente, `<cargo>` revisa:

1. Los miembros activos e invitados de cada organización del CRM, sus roles y sus alcances; quién es Owner o Administrador y quién tiene permisos sensibles; que cada uno tenga el segundo factor activo.
2. Los usuarios del servidor, sus claves SSH, `sudo` y el grupo `docker` (vacío en modo dedicado).
3. Los roles de la base: solo los de ADR-002 §1, y que `crm_migrator` no se use fuera de un despliegue.
4. Las cuentas y las credenciales de API de cada proveedor, y quién tiene las copias de los secretos y de las claves de los backups.
5. El acceso al repositorio y quién puede aprobar un despliegue.

Cada acceso que sobra se quita en el momento. El resultado (fecha, sistemas, quién revisó y cambios) se anota en el [registro](registro-revisiones.md#1-revisión-de-privilegios). **Estado: Pendiente** hasta la primera revisión anotada.

## 6. Firma

| Aprobada por | Cargo     | Fecha          | Firma     |
| ------------ | --------- | -------------- | --------- |
| `<nombre>`   | `<cargo>` | `<AAAA-MM-DD>` | `<firma>` |

## English summary (for the DSPR)

**Access control policy of `<company>`, version `<n>`, approved by `<senior leadership role>` on `<date>` and published to staff at `<location>`.** Access follows need-to-know and least privilege, is granted by role with the smallest scope that works, uses named accounts only, and is removed the same day it is no longer needed. In the CRM, access is by invitation and by roles with permissions and scopes; every role, permission and membership change is audited. The application runs with a database role without `BYPASSRLS`; migrations use a separate role; the database superuser is used only over the local socket for backups. Server access is by named users with SSH keys only, no root login, and `sudo`; production secrets are root-owned `0600` files; backup decryption keys never live on the server. CRM passwords: at least 12 characters, checked against common passwords, hashed with Argon2id, with sign-in attempt limits; sessions expire after 12 h idle and 7 days absolute. TOTP second factor is available and required for owners, administrators and sensitive permissions; its technical enforcement is currently in warning mode, so it is applied as a procedure (**pending** enforcement). Sign-ins, failed sign-ins, sign-outs and in-organization changes are kept in append-only audit logs for at least two years. User privileges across the CRM, the server, the database, the code repository and every provider are reviewed **at least annually** and recorded in `<register>`. **Pending:** MFA on every provider administrator account and the first recorded annual review.
