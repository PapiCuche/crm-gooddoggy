# ADR-051: Retirada de la excepción de `pnpm audit` para GHSA-fc5q (aviso retirado por GitHub)

- **Status:** Accepted (2026-12-03, decisión del propietario registrada en #929)
- **Date:** 2026-12-03
- **Deciders:** propietario del producto; redactado por el programa autónomo (ADR-015).
- **Work items:** SEC-DEV-04 ([#929](https://github.com/PapiCuche/crm-gooddoggy/issues/929))
- **Supersedes:** [ADR-042](ADR-042-audit-exception-picomatch-ghsa-fc5q.md)
- **Related:** [ADR-012](ADR-012-engineering-runtime-baseline.md), ADR-015

## Context

ADR-042 ignoró GHSA-fc5q-39xc-vjpf (ReDoS en picomatch ≤4.0.7) en `pnpm audit` con `auditConfig.ignoreGhsas`, con caducidad 2026-12-01 que hacía cumplir `frontend/src/build/audit-exceptions.test.ts`. Su retirada (#929) esperaba una versión corregida de picomatch.

GitHub **retiró el aviso** el 2026-11-18 a las 15:38 UTC («Withdrawn Advisory»; `withdrawn_at` en la API de avisos). Desde entonces `pnpm audit --prod --audit-level=high` no lo reporta: el 2026-12-03 da «No known vulnerabilities found» con la excepción y sin ella, y los CI de `main` del 2026-11-30 ya mostraban lo mismo. picomatch sigue sin versión nueva (4.0.7), así que la condición de ADR-042 no se iba a cumplir. Desde el 2026-12-02 la prueba fallaba por la caducidad en todo PR del frontend, sin que la excepción callara nada.

## Decision

- Se borra la excepción de `frontend/pnpm-workspace.yaml` (`auditConfig` y su comentario).
- `audit-exceptions.test.ts` pasa a vigilar que el archivo no calle **ningún** aviso: falla con `auditConfig`, `audit`, `auditLevel`, `ignoreGhsas`, `ignoreCves`, `ignore` o un id GHSA/CVE fuera de los comentarios.
- Los comandos no cambian: `pnpm audit --prod --audit-level=high` en el CI («frontend checks») y en `make check`.
- Volver a ignorar un aviso pide una decisión nueva del propietario y un ADR nuevo.

## Alternatives considered

| Alternativa | Por qué no |
|---|---|
| Renovar la excepción 14 días | Decidida primero el 2026-12-03 sin saber que el aviso estaba retirado; con ese dato el propietario eligió quitarla. Renovar no protege nada y obliga a decidir otra vez cada vez que caduca. |
| Dejar la prueba en rojo | Bloquea todos los merges sin ningún beneficio de seguridad. |

## Consequences

- El CI y `make check` vuelven a pasar; la auditoría sigue fallando con cualquier aviso alto o crítico de producción.
- Si GitHub reactiva GHSA-fc5q, la auditoría vuelve a fallar y el propietario decide de nuevo.

## Security implications

Ningún control se relaja: la excepción ya no callaba nada. Se quita una vía de callar la auditoría.

## Operational implications

Ninguna revisión periódica pendiente para este aviso.
