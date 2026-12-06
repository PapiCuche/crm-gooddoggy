import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { ChannelAccount } from "@/lib/api/model";
import { renderIntl } from "@/test-utils";

import { CoexistenceStatus } from "./coexistence-status";

const ENDS = "2026-12-07T15:30:00Z";
const RECEIVED =
  "Meta la envía; el CRM solo la cruza con los números que ya tienen conversación y no crea ni cambia contactos.";
const show = (changes: Record<string, unknown>) => {
  const account = {
    ...{ history_sync_state: "NOT_REQUESTED", history_sync_progress: 0 },
    ...{ contacts_sync_state: "NOT_REQUESTED", sync_window_ends_at: ENDS, ...changes },
  } as unknown as ChannelAccount;
  renderIntl(<CoexistenceStatus account={account} />);
  return screen.getByRole("list", { name: "Lo que se pidió del teléfono" });
};
const item = (list: HTMLElement, name: RegExp) =>
  within(list)
    .getAllByRole("listitem")
    .find((li) => name.test(li.textContent ?? ""))!.textContent;
afterEach(cleanup);

describe("Coexistencia en la ficha de la cuenta (F7-13e2)", () => {
  it.each([
    ["NOT_REQUESTED", "No se pidió."],
    ["REQUESTED", "Pedido a Meta; esperando los datos."],
    ["DECLINED", "Rechazado en el teléfono."],
    ["EXPIRED", "Caducó: ya no se puede pedir sin desconectar el número y repetir el alta."],
    ["IN_PROGRESS", RECEIVED], // nunca «importando»: la libreta no se importa
    ["COMPLETE", RECEIVED],
    ["BRAND_NEW", "Estado desconocido."],
    ["constructor", "Estado desconocido."], // nunca una clave heredada de `Object`
  ])("la libreta en %s se dice con texto", (state, text) => {
    const list = show({ contacts_sync_state: state });
    expect(item(list, /^Libreta/)).toBe(`Libreta del teléfono: ${text}`);
    expect(list.textContent).not.toMatch(/Importando\.|importa la libreta/);
  });

  it("el historial en curso dice su porcentaje; uno fuera de rango, sin cifra", () => {
    expect(item(show({ history_sync_state: "IN_PROGRESS", history_sync_progress: 40 }), /^Hist/))
      .toBe("Historial de chats: Importando: 40 %."); // prettier-ignore
    cleanup();
    expect(item(show({ history_sync_state: "IN_PROGRESS", history_sync_progress: 400 }), /^Hist/))
      .toBe("Historial de chats: Importando."); // prettier-ignore
  });

  it.each([
    [{ status: "DISCONNECTED" }],
    [{ status: "DEGRADED", status_detail: "APP_DISCONNECTED" }],
  ])("con la app desconectada no dice que sigue en la app: %j", (changes) => {
    show(changes);
    expect(screen.queryByRole("note")).toBeNull();
    expect(document.body.textContent).not.toContain("sigue en la app");
  });

  it("recuerda los 14 días, que la desconexión real es en la app y que las bajas no van al teléfono", () => {
    show({ status: "CONNECTED", status_detail: null });
    const note = screen.getByRole("note").textContent;
    for (const text of [/14 días sin usarse/, /Ajustes > Cuenta > Business Platform/,
      /bajas registradas en el CRM no se aplican/]) expect(note).toMatch(text); // prettier-ignore
  });

  it.each([
    [{ history_sync_state: "REQUESTED" }, 1],
    [{ contacts_sync_state: "IN_PROGRESS" }, 1],
    [{ history_sync_state: "REQUESTED", sync_window_ends_at: null }, 0],
    [{ history_sync_state: "COMPLETE", contacts_sync_state: "EXPIRED" }, 0],
    [{}, 0],
  ])("el plazo de 24 h, solo mientras corre una petición: %j", (changes, n) => {
    show(changes);
    const shown = screen.queryAllByText(/Se pidió dentro de las 24 horas del alta/);
    expect(shown.map((p) => p.textContent)).toEqual(
      Array(n).fill(expect.stringMatching(/\(hasta el 7 dic.* 10:30[^)]*\)\.$/)),
    );
  });
});
