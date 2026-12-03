# ADR-051: Renovación hasta el 2026-12-15 de la excepción de `pnpm audit` para GHSA-fc5q

- **Status:** Accepted (2026-12-03, decisión del propietario registrada en #1243)
- **Date:** 2026-12-03
- **Deciders:** propietario del producto; redactado por el programa autónomo (ADR-015).
- **Work items:** SEC-DEV-03c ([#1243](https://github.com/PapiCuche/crm-gooddoggy/issues/1243)); retirada en SEC-DEV-04 ([#929](https://github.com/PapiCuche/crm-gooddoggy/issues/929))
- **Supersedes:** [ADR-042](ADR-042-audit-exception-picomatch-ghsa-fc5q.md) solo en la fecha de caducidad; el resto de ADR-042 sigue vigente.
- **Related:** [ADR-012](ADR-012-engineering-runtime-baseline.md), ADR-015
- **Review date:** cada 7 días (2026-12-08); **caduca el 2026-12-15**

## Context

ADR-042 ignoró GHSA-fc5q-39xc-vjpf (ReDoS en picomatch ≤4.0.7, alto, sin versión corregida) en `pnpm audit` hasta el 2026-12-01. El 2026-12-03 picomatch seguía sin versión corregida (la última publicada es 4.0.7, del 2026-08-24, y el aviso no tiene `first_patched_version`). Desde el 2026-12-02 la prueba `frontend/src/build/audit-exceptions.test.ts` falla, como ADR-042 previó, y con ella el CI «frontend checks» y `make check` de todo PR: ningún merge era posible.

La exposición no cambió: en producción picomatch solo llega por `next-intl > @parcel/watcher > picomatch`, el vigilante del extractor de mensajes de next-intl, que este proyecto no activa; solo carga en build y desarrollo, y sus patrones son los nuestros, nunca texto del usuario.

## Decision

- El propietario renueva la excepción **14 días**: la entrada de `frontend/pnpm-workspace.yaml` pasa a `# caduca: 2026-12-15` y la prueba admite como máximo esa fecha. Vale hasta el 2026-12-15 a las 23:59:59 UTC; **desde el 2026-12-16 (UTC) la prueba falla** si la entrada sigue.
- Todo lo demás de ADR-042 sigue igual: un único aviso, la misma clave (`auditConfig.ignoreGhsas`), los mismos comandos (`--prod`, `--audit-level=high`), revisión cada 7 días en #929 y retirada cuando picomatch publique la corrección y cumpla las 24 h de `minimumReleaseAge` (ADR-012).
- Otra renovación o cualquier otro aviso piden una decisión nueva del propietario y un ADR nuevo.

## Alternatives considered

| Alternativa | Por qué no |
|---|---|
| Renovar 7 días | Ofrecida; el propietario eligió 14 con revisión semanal. |
| No renovar | Deja `main` en rojo para todo PR del frontend hasta una corrección sin fecha. |
| Bajar `--audit-level` o quitar `--prod` | Deja pasar cualquier otro aviso alto (excluido en ADR-042). |
| Override de picomatch | No hay versión corregida. |

## Consequences

- El CI y `make check` vuelven a pasar con «1 ignored: 1 high» y siguen fallando con cualquier otro aviso alto o crítico de producción.
- Si picomatch no publica la corrección antes del 2026-12-15, la prueba bloquea de nuevo los merges el 2026-12-16 hasta otra decisión del propietario.

## Security implications

Igual que ADR-042: excepción acotada a un aviso sin corrección, en una dependencia de build y de desarrollo sin entrada del usuario, con caducidad que se hace cumplir.

## Operational implications

Revisar #929 el 2026-12-08 y el 2026-12-15. Preguntar al propietario antes del 2026-12-15 si la corrección no ha salido.
