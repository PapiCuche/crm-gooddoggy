// @vitest-environment node
// SEC-DEV-04 (#929, ADR-051): pnpm-workspace.yaml no calla ningún aviso de `pnpm audit`. La única
// excepción (GHSA-fc5q, ADR-042) se retiró cuando GitHub retiró el aviso. Volver a ignorar uno
// pide una decisión nueva del propietario y un ADR nuevo. Corre en `pnpm test` (CI «frontend
// checks» y `make check`), antes de la auditoría.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const WORKSPACE = fileURLToPath(new URL("../../pnpm-workspace.yaml", import.meta.url));

const GHSA = /GHSA(?:-[0-9a-z]{4}){3}/i;
const CVE = /CVE-\d{4}-\d+/i;
// Las formas de callar `pnpm audit` o bajar su nivel desde este archivo: no se admite ninguna.
const AUDIT_KEYS = /^\s*(auditConfig|audit|auditLevel|ignoreGhsas|ignoreCves|ignore)\s*:/;

/** La línea sin su comentario de YAML (en este archivo ningún valor lleva `#`). */
const code = (line: string) => line.replace(/(^|\s)#.*$/, "");

/** Lo que calla o rebaja la auditoría sin decisión del propietario. */
function problems(yaml: string): string[] {
  return yaml.split("\n").flatMap((line) => {
    const c = code(line);
    return AUDIT_KEYS.test(c) || GHSA.test(c) || CVE.test(c) ? [line.trim()] : [];
  });
}

describe("excepciones de pnpm audit (pnpm-workspace.yaml)", () => {
  it("no ignora ningún aviso ni rebaja el nivel", () => {
    expect(problems(readFileSync(WORKSPACE, "utf8"))).toEqual([]);
  });

  it("rechaza cualquier forma de ignorar avisos o de bajar el nivel", () => {
    expect(problems("auditConfig:\n  ignoreGhsas:\n    - GHSA-fc5q-39xc-vjpf\n")).toHaveLength(3);
    expect(problems("auditConfig:\n  ignoreGhsas: [GHSA-fc5q-39xc-vjpf]\n")).toHaveLength(2);
    expect(problems("auditConfig:\n  ignoreCves:\n    - CVE-2026-1234\n")).toHaveLength(3);
    expect(problems("audit:\n  ignore:\n    - GHSA-fc5q-39xc-vjpf\n")).toHaveLength(3);
    expect(problems("auditLevel: critical\n")).toHaveLength(1);
  });

  it("no cuenta los avisos citados en comentarios", () => {
    expect(problems("# GHSA-xjj6-f33q-929c (alto)\noverrides:\n  undici@7: 7.30.1\n")).toEqual([]);
  });
});
