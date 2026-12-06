# PLANTILLA · Política de respuesta a incidentes

> **Plantilla genérica en borrador. No es asesoría legal ni una política aprobada.** Es un punto de partida para el propietario y para quien lo asesore en lo legal, que la adaptan, la aprueban y la firman **fuera de este repositorio**. Los plazos y destinatarios de los avisos que exige la ley (Ley 29733 y su reglamento) o un contrato los fija esa asesoría: esta plantilla no los decide. El repositorio es **público**: aquí nunca se escriben el nombre de la empresa, personas, correos, teléfonos, dominios, servidores, proveedores ni los detalles de un incidente. Los marcadores `<…>` se completan solo en la copia del propietario. Lo marcado **Pendiente** no existe todavía y no se puede declarar como hecho. Índice y estados: [README](README.md).

| Campo                  | Valor                                                  |
| ---------------------- | ------------------------------------------------------ |
| Organización           | `<razón social>`                                       |
| Versión                | `<n.º de versión>`                                     |
| Aprobada y firmada por | `<nombre y cargo de la dirección>`                     |
| Fecha de aprobación    | `<AAAA-MM-DD>`                                         |
| Próxima revisión       | `<AAAA-MM-DD>` (como máximo 12 meses después)          |
| Responsable            | `<cargo>`; suplente: `<cargo>`                         |
| Contactos de urgencia  | `<lista fuera del repositorio, con su forma de aviso>` |
| Publicada en           | `<lugar donde el personal la consulta>`                |

## 1. Objeto y definiciones

Un **incidente de seguridad** es todo hecho que compromete, o pudo comprometer, la confidencialidad, la integridad o la disponibilidad de los datos o del CRM: un acceso no autorizado, una credencial filtrada, un equipo perdido, un archivo malicioso, una caída larga o la pérdida de datos. **Todo el personal** avisa de inmediato a `<cargo>` de cualquier sospecha, por `<canal>`; avisar no tiene consecuencias.

| Gravedad | Ejemplos                                                                                                   | Respuesta                                            |
| -------- | ---------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| Alta     | Datos de clientes expuestos o alterados; un secreto o una clave del servidor filtrados; el servidor tomado | De inmediato, a cualquier hora; avisa a la dirección |
| Media    | Una cuenta del personal comprometida sin evidencia de acceso a datos; el CRM caído más de `<horas>`        | En `<horas>`                                         |
| Baja     | Un intento bloqueado; un archivo infectado detectado y rechazado                                           | En el siguiente día hábil                            |

## 2. Fases

### 2.1 Detectar

Fuentes que ya existen:

- las alertas de los backups (`backup.failed`, `backup.missing` y el servicio externo de latidos, [backup-restore.md §5](../runbooks/backup-restore.md#5-alertas));
- la comprobación externa de disponibilidad, el disco y los reinicios de contenedores ([ADR-033](../adr/ADR-033-production-hosting.md) §9), y Sentry si el propietario lo activó;
- la auditoría: inicios de sesión fallidos y limitados en `platform_audit_logs` ([ADR-013](../adr/ADR-013-platform-audit.md)) y los cambios de la organización en `audit_logs` ([ADR-011](../adr/ADR-011-observability-and-logs.md));
- la marca de parada de los despliegues ([continuous-delivery.md §12](../runbooks/continuous-delivery.md#12-la-marca-de-parada-y-cómo-quitarla));
- los avisos del personal, de los clientes y de los proveedores (incluidos TikTok y Meta).

**Pendiente:** la monitorización de intrusiones en la red (NIDS o HIPS, brecha B8).

### 2.2 Registrar

`<cargo>` abre un registro del incidente en `<lugar, fuera del repositorio>` con: un identificador, la hora de detección, quién avisó, la gravedad, los sistemas y la clase de datos afectados, y cada decisión con su hora. **Nunca** en un issue, un PR o un commit del repositorio, que es público.

### 2.3 Contener

Según el caso, con las herramientas que ya existen:

| Caso                                           | Acción                                                                                                                                   | Referencia                                                                                                                                                                           |
| ---------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Cuenta del CRM comprometida                    | Suspender la membresía (revoca sus sesiones) y revisar la auditoría de esa cuenta                                                        | [ADR-003](../adr/ADR-003-auth-session.md) §2; [ADR-017](../adr/ADR-017-member-administration-module.md)                                                                              |
| Sesiones robadas de varias cuentas             | Rotar `DJANGO_SECRET_KEY`: cierra todas las sesiones                                                                                     | ADR-033 §6.3                                                                                                                                                                         |
| Clave maestra de los secretos (KEK) expuesta   | Rotarla y dar por expuestos los secretos que protegía: renovar los tokens de los canales y re-enrolar el TOTP                            | [ADR-022](../adr/ADR-022-secrets-at-rest.md) §5                                                                                                                                      |
| Token de un canal o secreto de un proveedor    | Desconectar o rotar en el proveedor y en el CRM                                                                                          | [whatsapp-activation.md §9](../runbooks/whatsapp-activation.md#9-marcha-atrás-y-rotaciones); [social-activation.md §7](../runbooks/social-activation.md#7-marcha-atrás-y-rotaciones) |
| Contraseñas de la base, almacenamiento, correo | Emitir una credencial nueva y revocar la anterior                                                                                        | ADR-033 §6.3                                                                                                                                                                         |
| Servidor comprometido                          | Cerrar el acceso en el cortafuegos del proveedor, conservar las pruebas (registros, una instantánea del disco) y no desplegar nada nuevo | ADR-033 §2; marca de parada de continuous-delivery.md §12                                                                                                                            |
| Equipo del personal perdido o infectado        | Suspender su membresía del CRM (revoca sus sesiones) y cambiar sus contraseñas                                                           | [Política de equipos](politica-equipos.md)                                                                                                                                           |

### 2.4 Erradicar y recuperar

- Corregir la causa (parche, configuración, credencial) por un PR revisado, como todo cambio.
- Si hay que reconstruir: restaurar el último backup bueno en un servidor nuevo ([backup-restore.md §6](../runbooks/backup-restore.md#6-restaurar-en-un-servidor-nuevo)); objetivo de RPO 24 h y RTO 4 h (ADR-033 §8.3).
- Volver a una versión anterior por su digest (ADR-033 §7).

### 2.5 Notificar

- **A la dirección:** siempre en los incidentes de gravedad alta y media.
- **A los afectados y a la autoridad:** según la Ley 29733 y su reglamento, en el plazo y la forma que fije la asesoría legal: `<plazo y procedimiento>`. **Pendiente** de esa asesoría.
- **A las plataformas** (TikTok, Meta) cuando el incidente afecte a sus datos, según sus términos: `<plazo y canal de cada una>`. **Pendiente** de confirmar.
- **A los proveedores** implicados: `<contacto>`.

### 2.6 Cerrar e informar

Todo incidente de gravedad alta o media se cierra con un **informe** guardado en `<lugar, fuera del repositorio>`: resumen sin datos personales, cronología, causa, datos y personas afectados (cantidades, no identidades), acciones de contención y recuperación, avisos enviados con su fecha, y acciones para que no se repita, cada una con responsable y fecha. Las acciones técnicas se convierten en work items del repositorio, redactados sin datos del incidente. Se anota en el [registro](registro-revisiones.md#5-incidentes).

## 3. Simulacro anual

**Al menos una vez al año** se hace un simulacro de incidente que prueba este procedimiento y la recuperación. Se elige un escenario, por ejemplo:

1. una credencial del servidor publicada por error;
2. el servidor perdido: restaurar en uno nuevo y medir el tiempo frente al RTO;
3. la cuenta de un administrador del CRM comprometida;
4. un token de un canal expuesto.

El simulacro de restauración de backups ya corre en CI en cada cambio de `infra/prod/` y de las migraciones, y en un servidor real se hace antes de salir a producción y después cada trimestre ([backup-restore.md §7](../runbooks/backup-restore.md#7-el-simulacro); ADR-033 §8.4). El resultado (fecha, escenario, participantes, qué funcionó, qué falló, acciones) se anota en el [registro](registro-revisiones.md#3-simulacros). **Estado: Pendiente** hasta el primer simulacro de incidente anotado; el de restauración en un servidor real también está pendiente según el registro de su runbook.

## 4. Firma

| Aprobada por | Cargo     | Fecha          | Firma     |
| ------------ | --------- | -------------- | --------- |
| `<nombre>`   | `<cargo>` | `<AAAA-MM-DD>` | `<firma>` |

## English summary (for the DSPR)

**Incident response policy of `<company>`, version `<n>`, approved by `<senior leadership role>` on `<date>` and published to staff at `<location>`.** Any staff member reports a suspected incident immediately to `<role>`; incidents are classified as high, medium or low severity. The process is detect, record, contain, eradicate and recover, notify, and close with a report. Detection uses backup failure alerts with an external heartbeat, external uptime checks, append-only audit logs of sign-ins and in-organization changes, and reports from staff, customers and platforms. Containment uses documented procedures: suspending a CRM membership revokes its sessions, rotating the application secret key ends all sessions, rotating the master encryption key and renewing the secrets it protected, rotating channel tokens and provider credentials, and blocking server access at the provider firewall while keeping evidence. Recovery restores encrypted off-site backups on a new server (24 h RPO, 4 h RTO) or rolls back to a previous image digest. Notification to affected people and to the authority follows Peruvian data protection law (Law 29733) as set by legal counsel, and to TikTok and Meta under their terms. Every high or medium incident ends with a documented report kept at `<location>`. **An incident drill is run at least annually** and recorded in `<register>`; the backup restore drill runs automatically in CI. **Pending:** legal notification deadlines, platform notification channels, network intrusion monitoring, the first recorded incident drill and a restore drill on a real server.
