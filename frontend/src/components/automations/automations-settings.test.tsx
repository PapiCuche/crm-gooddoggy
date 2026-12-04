import { focusManager, onlineManager } from "@tanstack/react-query";
import {
  act,
  cleanup,
  configure,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AutomationsPage from "@/app/o/[orgSlug]/automatizaciones/page";
import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { AutomationRule, AutomationRun, Automations, SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { WHEN } from "./automation-runs";

const BASE = "/api/v1/o/acme/automations";
const GET = `GET ${BASE}/`;
const PATCH = `PATCH ${BASE}/rules/conversation.unanswered/`;
const PAUSE = `POST ${BASE}/pause/`;
const RESUME = `POST ${BASE}/resume/`;
const RUNS = `GET ${BASE}/runs/?limit=25`;
const MEMBERS = "GET /api/v1/o/acme/members/?limit=200";
const DAY = 86_400_000;
const ADMIN = ["automations.view", "automations.manage", "automations.kill_switch"];
const SUPERVISOR = ["automations.view", "automations.kill_switch"];
const tenant = (codes: string[]): SelfContext => ({
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  ...{ membership_id: "m1", mfa: { required: false, missing: false }, roles: [] },
  permissions: codes.map((code) => ({ code, scopes: [] })),
});
// «Conversación sin responder» en SIMULATE desde hace `days` días (versión 3).
const simulating = (days: number): AutomationRule => {
  const since = Date.now() - days * DAY - 60_000;
  return {
    ...{ key: "conversation.unanswered", mode: "SIMULATE", version: 3, updated_at: null },
    params: { first_after_minutes: 15, escalate_after_minutes: 45, max_recipients: 3 },
    simulate_since: new Date(since).toISOString(),
    on_allowed_at: new Date(since + 7 * DAY).toISOString(),
  };
};
const QUOTE: AutomationRule = {
  ...{ key: "quote.no_response", mode: "OFF", version: 0, simulate_since: null },
  ...{ on_allowed_at: null, updated_at: null },
  params: { after_hours: 48, days: [1, 2, 3, 4, 5, 6], opens_at: "09:00", closes_at: "19:00" },
};
const state = (rule: AutomationRule, changes: Partial<Automations> = {}): Automations => ({
  ...{ global_enabled: true, paused: false, paused_changed_at: null, rules: [rule, QUOTE] },
  ...changes,
});
const PAUSED = { paused: true, paused_changed_at: "2026-11-27T15:00:00Z" };
const ok = (body: unknown) => ({ status: 200, body });
const page = (results: unknown[], next: string | null = null) => ok({ results, next });
// La configuración y, si la prueba no dice otra cosa, un historial vacío.
const serve = (routes: Parameters<typeof mockApi>[0]) => mockApi({ [RUNS]: page([]), ...routes });
const fail = (status: number, code: string) => ({ status, body: { code, detail: "SERVIDOR" } });
const show = (codes: string[]) =>
  renderApp(
    <TenantProvider value={tenant(codes)}>
      <AutomationsPage />
    </TenantProvider>,
  );
const sent = (api: ReturnType<typeof mockApi>, route: string) =>
  api.mock.calls
    .filter(([to, init]) => `${init?.method ?? "GET"} ${String(to)}` === route)
    .map(([, init]) => (init?.body ? JSON.parse(String(init.body)) : null));
const card = (name: string) => screen.findByRole("region", { name });
const RULE = "Conversación sin responder";
const TOO_MANY = "max_recipients: un entero de 1 a 3";
const save = (rule: HTMLElement) =>
  fireEvent.click(within(rule).getByRole("button", { name: "Guardar cambios" }));

configure({ asyncUtilTimeout: 4000 });
beforeEach(() => {
  document.cookie = "csrftoken=token-de-prueba";
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Automatizaciones (F11-08a)", () => {
  it("Owner/Admin: modo y parámetros de cada regla, y el aviso del sistema apagado", async () => {
    const api = serve({ [GET]: ok(state(simulating(2), { global_enabled: false })) });
    show(ADMIN);
    expect(screen.getByText("Cargando las automatizaciones…")).toBeVisible();
    const rule = await card(RULE);
    expect(within(rule).getByRole("radio", { name: /^SIMULATE/ })).toBeChecked();
    expect(within(rule).getByLabelText(/Avisar tras/)).toHaveValue(15);
    const status = screen.getByRole("heading", { name: "Apagadas en todo el sistema." });
    expect(status.nextSibling).toHaveTextContent(/AUTOMATIONS_ENABLED.*solo hace el propietario/);
    expect(screen.queryByText(/^Activas/)).toBeNull();
    const quote = await card("Cotización sin respuesta");
    expect(within(quote).getByRole("radio", { name: /^OFF/ })).toBeChecked();
    expect(within(quote).getByRole("checkbox", { name: /lun/i })).toBeChecked();
    expect(within(quote).getByRole("checkbox", { name: /dom/i })).not.toBeChecked();
    expect(within(quote).getByLabelText("Horario: desde")).toHaveValue("09:00");
    // Desde OFF, ON no se ofrece: primero SIMULATE.
    const on = within(quote).getByRole("radio", { name: /^ON/ });
    expect(on).toBeDisabled();
    expect(on).toHaveAccessibleDescription(/tiene que pasar a SIMULATE/);
    expect(screen.getByRole("button", { name: "Pausar todas" })).toBeVisible();
    // Solo la configuración y el historial: sin `users.view`, ni los miembros ni otros módulos.
    const asked = api.mock.calls.map(([to]) => String(to));
    expect(asked.sort()).toEqual([`${BASE}/`, `${BASE}/runs/?limit=25`]);
  });

  it("ON no se puede elegir antes de 7 días en SIMULATE: dice cuánto falta", async () => {
    const api = serve({ [GET]: ok(state(simulating(2))) });
    show(ADMIN);
    const rule = await card(RULE);
    const on = within(rule).getByRole("radio", { name: /^ON/ });
    expect(on).toBeDisabled();
    expect(on).toHaveAccessibleDescription(/7 días seguidos.*propietario.*dentro de 5 días/);
    fireEvent.click(on);
    save(rule);
    expect(await within(rule).findByText("No hay cambios que guardar.")).toBeInTheDocument();
    expect(sent(api, PATCH)).toEqual([]);
  });

  it("ON se habilita justo al pasar `on_allowed_at`, no antes", async () => {
    for (const [offset, disabled] of [
      [-60_000, false],
      [60_000, true],
    ] as const) {
      const at = new Date(Date.now() + offset).toISOString();
      serve({ [GET]: ok(state({ ...simulating(7), on_allowed_at: at })) });
      show(ADMIN);
      const on = within(await card(RULE)).getByRole("radio", { name: /^ON/ });
      expect(on).toHaveProperty("disabled", disabled);
      cleanup();
    }
  });

  it("tras 7 días, ON pide la revisión del propietario y enseña el rechazo de la API", async () => {
    const api = serve({
      [GET]: ok(state(simulating(8))),
      [PATCH]: fail(409, "SIMULATION_TOO_SHORT"),
    });
    show(ADMIN);
    const rule = await card(RULE);
    expect(within(rule).getByText(/Ya lleva 7 días en SIMULATE/)).toBeVisible();
    fireEvent.click(within(rule).getByRole("radio", { name: /^ON/ }));
    save(rule);
    expect(await within(rule).findByRole("alert")).toHaveTextContent(/revisión del propietario/);
    expect(document.activeElement).toBe(within(rule).getByRole("checkbox", { name: /revisó/ }));
    expect(sent(api, PATCH)).toEqual([]);
    fireEvent.click(within(rule).getByRole("checkbox", { name: /propietario revisó/ }));
    save(rule);
    expect(await within(rule).findByRole("alert")).toHaveTextContent(
      "La API rechazó ON: la regla todavía no lleva 7 días seguidos en SIMULATE. No cambió nada.",
    );
    expect(sent(api, PATCH)).toEqual([{ version: 3, mode: "ON" }]);
    expect(within(rule).getByRole("radio", { name: /^ON/ })).toBeChecked(); // lo elegido sigue
  });

  it("guardar envía solo lo que cambió; si otra persona la cambió, la relee", async () => {
    const saved = { ...simulating(2), version: 4, params: { first_after_minutes: 30 } };
    let stale = false;
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [PATCH]: () => (stale ? fail(409, "STALE_VERSION") : ok(state(saved))),
    });
    show(ADMIN);
    const rule = await card(RULE);
    fireEvent.change(within(rule).getByLabelText(/Avisar tras/), { target: { value: "30" } });
    const button = within(rule).getByRole("button", { name: "Guardar cambios" });
    fireEvent.click(button);
    fireEvent.click(button); // la segunda pulsación no es otra petición
    // Mientras se guarda no se edita: lo tecleado entonces se perdería al llegar la respuesta.
    expect(within(rule).getByLabelText(/Avisar tras/)).toBeDisabled();
    expect(within(rule).getByRole("radio", { name: /^OFF/ })).toBeDisabled();
    expect(
      await within(rule).findByText("«Conversación sin responder» quedó guardada."),
    ).toBeVisible();
    expect(sent(api, PATCH)).toEqual([{ version: 3, params: { first_after_minutes: 30 } }]);
    expect(within(rule).getByLabelText(/Avisar tras/)).toHaveValue(30);
    expect(within(rule).getByLabelText(/Avisar tras/)).toBeEnabled();
    stale = true;
    fireEvent.change(within(rule).getByLabelText(/Avisar tras/), { target: { value: "20" } });
    save(rule);
    expect(await within(rule).findByRole("alert")).toHaveTextContent("Otra persona cambió");
    expect(sent(api, PATCH).at(-1)).toEqual({ version: 4, params: { first_after_minutes: 20 } });
    await waitFor(() => expect(sent(api, GET)).toHaveLength(2));
    // Releída tras `STALE_VERSION`, el formulario muestra la versión actual, sin aviso de cambio.
    await waitFor(() => expect(within(rule).getByLabelText(/Avisar tras/)).toHaveValue(15));
    expect(within(rule).queryByText(/cambió desde que empezaste/)).toBeNull();
  });

  it("un parámetro fuera de rango: la API lo rechaza y se dice sin repetir su texto", async () => {
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [PATCH]: { status: 400, body: { code: "VALIDATION_ERROR", fields: { params: [TOO_MANY] } } },
    });
    show(ADMIN);
    const rule = await card(RULE);
    const field = within(rule).getByLabelText(/Personas por aviso/);
    const said = "Revisa «Personas por aviso, como máximo»: falta o está fuera de rango.";
    fireEvent.change(field, { target: { value: "" } }); // vacío: no se envía
    save(rule);
    expect(await within(rule).findByRole("alert")).toHaveTextContent(said);
    expect(sent(api, PATCH)).toEqual([]);
    fireEvent.change(field, { target: { value: "9" } });
    save(rule);
    await waitFor(() => expect(sent(api, PATCH)).toHaveLength(1));
    expect(await within(rule).findByRole("alert")).toHaveTextContent(said);
    expect(rule).not.toHaveTextContent("un entero");
    expect(sent(api, PATCH)).toEqual([{ version: 3, params: { max_recipients: 9 } }]);
  });

  it("Supervisor: lee y pausa; no edita ni reanuda", async () => {
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [PAUSE]: ok({ global_enabled: true, ...PAUSED }),
    });
    show(SUPERVISOR);
    const rule = await card(RULE);
    expect(within(rule).queryByRole("radio")).toBeNull();
    expect(within(rule).queryByRole("textbox")).toBeNull();
    expect(within(rule).queryByRole("button")).toBeNull();
    expect(
      within(rule).getByText("Avisar tras (minutos sin respuesta)").nextSibling,
    ).toHaveTextContent("15");
    expect(within(rule).getByText(/^Podrá pasar a ON dentro de 5 días/)).toBeVisible();
    expect(within(rule).getByText(/^Solo lectura/)).toBeVisible();
    const quote = await card("Cotización sin respuesta");
    expect(within(quote).getByText("Días de atención").nextSibling).toHaveTextContent(
      "lun, mar, mié, jue, vie, sáb",
    );
    fireEvent.click(screen.getByRole("button", { name: "Pausar todas" }));
    expect(await screen.findByText(/^Pausadas desde/)).toBeVisible();
    expect(screen.getByText("Las automatizaciones quedaron pausadas.")).toBeVisible();
    await waitFor(() => expect(document.activeElement).toHaveTextContent(/^Pausadas desde/));
    expect(screen.queryByRole("button", { name: "Reanudar" })).toBeNull();
    expect(screen.getByText(/Reanudarlas pide el permiso/)).toBeVisible();
    expect(sent(api, PAUSE)).toEqual([null]);
    expect(sent(api, PATCH)).toEqual([]);
  });

  it("Administrador: reanuda una organización pausada; un fallo se dice", async () => {
    let refused = true;
    const api = serve({
      [GET]: ok(state(simulating(2), PAUSED)),
      [RESUME]: () =>
        refused
          ? fail(403, "PERMISSION_DENIED")
          : ok({ global_enabled: true, paused: false, paused_changed_at: null }),
    });
    show(ADMIN);
    fireEvent.click(await screen.findByRole("button", { name: "Reanudar" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No tienes permiso para hacer esto.",
    );
    refused = false;
    fireEvent.click(screen.getByRole("button", { name: "Reanudar" }));
    expect(await screen.findByText("Las automatizaciones se reanudaron.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Pausar todas" })).toBeVisible();
    expect(sent(api, RESUME)).toEqual([null, null]);
  });

  it("sin `automations.view` no hay acceso ni peticiones; un 403 de la API, lo mismo", async () => {
    const api = serve({ [GET]: fail(403, "PERMISSION_DENIED") });
    show(["tasks.view"]);
    expect(screen.getByRole("alert")).toHaveTextContent("No tienes acceso a las automatizaciones.");
    expect(api).not.toHaveBeenCalled();
    cleanup();
    show(["automations.view"]);
    expect(await screen.findByRole("alert")).toHaveTextContent("No tienes acceso");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("solo `automations.view`: lee, sin pausar ni editar", async () => {
    serve({ [GET]: ok(state(simulating(2))) });
    show(["automations.view"]);
    expect(await card(RULE)).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("volver a la pestaña o reconectar no relee la regla ni borra lo que se edita", async () => {
    let version = 3;
    const api = serve({ [GET]: () => ok(state({ ...simulating(2), version: version++ })) });
    show(ADMIN);
    const field = within(await card(RULE)).getByLabelText(/Avisar tras/);
    expect(await screen.findByText("Todavía no hay ejecuciones.")).toBeVisible();
    fireEvent.change(field, { target: { value: "30" } });
    act(() => [false, true].forEach((focused) => focusManager.setFocused(focused)));
    act(() => [false, true].forEach((online) => onlineManager.setOnline(online)));
    await new Promise((done) => setTimeout(done, 50));
    focusManager.setFocused(undefined);
    expect(sent(api, GET)).toHaveLength(1);
    expect(sent(api, RUNS)).toHaveLength(1); // el historial tampoco se relee
    expect(field).toHaveValue(30);
  });

  it("si la lectura falla, se dice y se puede reintentar", async () => {
    let down = true;
    serve({ [GET]: () => (down ? fail(500, "INTERNAL_ERROR") : ok(state(simulating(2)))) });
    show(ADMIN);
    expect(await screen.findByRole("alert")).toHaveTextContent("Algo salió mal de nuestro lado");
    down = false;
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await card("Cotización sin respuesta")).toBeVisible();
  });
});

const HOUR = 3_600_000;
const run = (changes: Partial<AutomationRun>): AutomationRun => ({
  ...{ id: "r1", rule_key: "conversation.unanswered", rule_version: 3, step: 1 },
  ...{ mode: "SIMULATE", status: "DONE", reason: null, recipients: ["u2"], task_ids: [] },
  ...{ episode_at: new Date().toISOString(), attempts: 0, closed_at: null },
  subject: { type: "conversation", id: "c1", number: "C-000123", visible: true },
  created_at: new Date().toISOString(),
  ...changes,
});
const member = (id: string, first_name: string, last_name: string) => ({
  status: "ACTIVE",
  user: { id, email: `${id}@acme.pe`, first_name, last_name },
});
const OWNER = [...ADMIN, "users.view"];
const SUMMARY = "Lo que habría hecho en SIMULATE";
const items = async () =>
  within(await screen.findByRole("list", { name: "Historial" })).getAllByRole("listitem");

describe("Automatizaciones: historial y resumen de SIMULATE (F11-08a2)", () => {
  it("Owner con `users.view`: historial con número o «sin acceso» y resumen por persona", async () => {
    const rule = simulating(2);
    const before = new Date(Date.parse(rule.simulate_since!) - HOUR).toISOString();
    const hidden = { type: "quote", id: null, number: null, visible: false };
    serve({
      [GET]: ok(state(rule)),
      [RUNS]: page(
        [
          run({}),
          run({ id: "r2", rule_key: "quote.no_response", mode: "ON", step: 2, subject: hidden }),
          run({ id: "r3", recipients: ["u2", "u3"] }),
          run({ id: "r4", status: "SKIPPED", reason: "CAPPED", recipients: [] }),
          // Cerrada por el barrido: conserva a quién habría avisado y cuenta.
          run({ id: "r9", status: "CLOSED", reason: "RESOLVED", recipients: ["u3"] }),
          run({ id: "r8", status: "FAILED", reason: "DB_ERROR", recipients: [] }),
          // No suman tareas: otra regla, ON y una anterior a entrar en SIMULATE.
          run({ id: "r6", rule_key: "quote.no_response", recipients: ["u3"] }),
          run({ id: "r7", mode: "ON", recipients: ["u3"], task_ids: ["t1"] }),
          run({ id: "r5", created_at: before, recipients: ["u3"] }),
        ],
        "c9",
      ),
      [MEMBERS]: page([member("u2", "Luis", "Paz"), member("u3", "Rosa", "Díaz")]),
    });
    show(OWNER);
    const [first, second, , fourth] = await items();
    expect(first).toHaveTextContent("Conversación sin responder · Aviso");
    expect(first).toHaveTextContent("Conversación C-000123");
    expect(first).toHaveTextContent("SIMULATE · Hecha");
    expect(first).toHaveTextContent("Habría creado 1 tarea · Para: Luis Paz");
    expect(second).toHaveTextContent("Cotización sin respuesta · Escalado");
    expect(second).toHaveTextContent("sin acceso");
    expect(second).not.toHaveTextContent("C-000123");
    expect(second).toHaveTextContent("ON · Hecha");
    expect(second).toHaveTextContent("Sin tareas · Para: Luis Paz");
    expect(fourth).toHaveTextContent("Omitida · tope de tareas abiertas");
    const summary = within(await card(RULE)).getByRole("heading", { name: SUMMARY }).parentElement!;
    expect(summary).toHaveTextContent("Habría creado 4 tareas:");
    expect(
      within(summary)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual(["Luis Paz: 2 tareas", "Rosa Díaz: 2 tareas"]);
    // Quedan páginas, pero más antiguas que `simulate_since`: el cálculo ya está completo.
    expect(summary).toHaveTextContent(/Según las 5 ejecuciones cargadas desde .+\.$/);
    expect(summary).not.toHaveTextContent("No es el total");
    expect(screen.getByRole("button", { name: "Cargar más" })).toBeVisible();
    expect(within(await card("Cotización sin respuesta")).queryByText(SUMMARY)).toBeNull();
  });

  it("sin `users.view`: etiquetas neutras o conteos y ninguna petición de miembros", async () => {
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [RUNS]: page([run({ recipients: ["u2", "u3"] }), run({ id: "r2" })]),
    });
    show(SUPERVISOR);
    const [first] = await items();
    expect(first).toHaveTextContent("Habría creado 2 tareas · Para: 2 personas");
    const summary = within(await card(RULE)).getByText("Habría creado 3 tareas:").parentElement!;
    expect(
      within(summary)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual(["Persona 1: 2 tareas", "Persona 2: 1 tarea"]);
    expect(summary).not.toHaveTextContent(/Luis|u2/);
    expect(api.mock.calls.filter(([to]) => String(to).includes("/members/"))).toEqual([]);
  });

  it("«Cargar más» trae la página siguiente; el resumen dice que no es el total", async () => {
    const NEWEST = new Date(Date.now() - HOUR).toISOString();
    let down = true;
    const older = new Date(Date.now() - DAY).toISOString();
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [RUNS]: page([run({ created_at: NEWEST })], "c2"),
      [`${RUNS}&cursor=c2`]: () =>
        down ? fail(500, "INTERNAL_ERROR") : page([run({ id: "r2", created_at: older })]),
    });
    show(SUPERVISOR);
    const rule = await card(RULE);
    // La fecha es la de la ejecución más antigua cargada, no la de entrar en SIMULATE.
    const at = new Intl.DateTimeFormat("es-PE", { ...WHEN, timeZone: "America/Lima" });
    const first = `Según la 1 ejecución cargada desde ${at.format(new Date(NEWEST))}.`;
    expect(
      await within(rule).findByText(`${first} No es el total`, { exact: false }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Cargar más" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Algo salió mal de nuestro lado");
    expect(await items()).toHaveLength(1); // un fallo no borra lo cargado
    down = false;
    const asked = sent(api, `${RUNS}&cursor=c2`).length;
    const more = screen.getByRole("button", { name: "Cargar más" });
    fireEvent.click(more);
    fireEvent.click(more); // la segunda pulsación no es otra petición
    await waitFor(async () => expect(await items()).toHaveLength(2));
    expect(sent(api, `${RUNS}&cursor=c2`)).toHaveLength(asked + 1);
    expect(within(rule).getByText(/^Según las 2 ejecuciones cargadas desde/)).toBeVisible();
    expect(rule).not.toHaveTextContent("No es el total");
    expect(screen.queryByRole("button", { name: "Cargar más" })).toBeNull();
  });

  it("en SIMULATE hace más de 180 días: la purga (F11-10) pudo borrar, no es el total", async () => {
    const NEWEST = new Date(Date.now() - HOUR).toISOString();
    serve({ [GET]: ok(state(simulating(200))), [RUNS]: page([run({ created_at: NEWEST })]) });
    show(SUPERVISOR);
    const at = new Intl.DateTimeFormat("es-PE", { ...WHEN, timeZone: "America/Lima" });
    const text = `Según la 1 ejecución cargada desde ${at.format(new Date(NEWEST))}. No es el total`;
    expect(await within(await card(RULE)).findByText(text, { exact: false })).toBeVisible();
  });

  it("historial vacío; si falla, se dice, no hay resumen y se puede reintentar", async () => {
    let down = true;
    serve({
      [GET]: ok(state(simulating(2))),
      [RUNS]: () => (down ? fail(500, "INTERNAL_ERROR") : page([])),
    });
    show(["automations.view"]);
    const history = await screen.findByRole("region", { name: "Historial" });
    expect(await within(history).findByRole("alert")).toHaveTextContent("Algo salió mal");
    expect(within(await card(RULE)).queryByText(SUMMARY)).toBeNull();
    down = false;
    fireEvent.click(within(history).getByRole("button", { name: "Reintentar" }));
    expect(await within(history).findByText("Todavía no hay ejecuciones.")).toBeVisible();
    expect(within(await card(RULE)).getByText("No habría creado tareas.")).toBeVisible();
  });

  it("si otro guardado trae la regla cambiada, el borrador con cambios se queda y lo avisa", async () => {
    const changed = { ...QUOTE, version: 1, params: { ...QUOTE.params, after_hours: 24 } };
    const saved = { ...simulating(2), version: 4, params: { first_after_minutes: 30 } };
    const PATCH_QUOTE = `PATCH ${BASE}/rules/quote.no_response/`;
    const api = serve({
      [GET]: ok(state(simulating(2))),
      [PATCH]: ok({ ...state(saved), rules: [saved, changed] }),
      [PATCH_QUOTE]: ok(state(saved)),
    });
    show(ADMIN);
    const [rule, quote] = [await card(RULE), await card("Cotización sin respuesta")];
    const hours = within(quote).getByLabelText(/Seguimiento tras/);
    fireEvent.change(hours, { target: { value: "72" } });
    fireEvent.change(within(rule).getByLabelText(/Avisar tras/), { target: { value: "30" } });
    save(rule);
    expect(await within(quote).findByText(/^Esta regla cambió desde que empezaste/)).toBeVisible();
    expect(hours).toHaveValue(72); // lo editado sigue
    expect(within(rule).getByLabelText(/Avisar tras/)).toHaveValue(30);
    expect(within(rule).queryByText(/cambió desde que empezaste/)).toBeNull(); // guardado propio
    fireEvent.click(within(quote).getByRole("button", { name: "Cargar la versión actual" }));
    expect(hours).toHaveValue(24);
    expect(within(quote).queryByText(/cambió desde que empezaste/)).toBeNull();
    fireEvent.change(hours, { target: { value: "96" } });
    save(quote);
    await waitFor(() =>
      expect(sent(api, PATCH_QUOTE)).toEqual([{ version: 1, params: { after_hours: 96 } }]),
    );
  });

  it("con el aviso, guardar envía la versión de partida y la API lo rechaza: se relee", async () => {
    const changed = { ...QUOTE, version: 1, params: { ...QUOTE.params, after_hours: 24 } };
    const saved = { ...simulating(2), version: 4, params: { first_after_minutes: 30 } };
    const PATCH_QUOTE = `PATCH ${BASE}/rules/quote.no_response/`;
    let reads = 0;
    const api = serve({
      [GET]: () =>
        ok(reads++ ? { ...state(saved), rules: [saved, changed] } : state(simulating(2))),
      [PATCH]: ok({ ...state(saved), rules: [saved, changed] }),
      [PATCH_QUOTE]: fail(409, "STALE_VERSION"),
    });
    show(ADMIN);
    const [rule, quote] = [await card(RULE), await card("Cotización sin respuesta")];
    const hours = within(quote).getByLabelText(/Seguimiento tras/);
    fireEvent.change(hours, { target: { value: "72" } });
    fireEvent.change(within(rule).getByLabelText(/Avisar tras/), { target: { value: "30" } });
    save(rule);
    expect(await within(quote).findByText(/^Esta regla cambió desde que empezaste/)).toBeVisible();
    save(quote);
    expect(await within(quote).findByRole("alert")).toHaveTextContent("Otra persona cambió");
    expect(sent(api, PATCH_QUOTE)).toEqual([{ version: 0, params: { after_hours: 72 } }]);
    await waitFor(() => expect(hours).toHaveValue(24));
    expect(within(quote).queryByText(/cambió desde que empezaste/)).toBeNull();
  });

  it("una hora vacía no se envía y se nombra el campo", async () => {
    const api = serve({ [GET]: ok(state(simulating(2))) });
    show(ADMIN);
    const quote = await card("Cotización sin respuesta");
    fireEvent.change(within(quote).getByLabelText("Horario: desde"), { target: { value: "" } });
    save(quote);
    expect(await within(quote).findByRole("alert")).toHaveTextContent(
      "Revisa «Horario: desde»: falta o está fuera de rango.",
    );
    expect(api.mock.calls.filter(([, init]) => init?.method === "PATCH")).toEqual([]);
  });
});

describe("Zona horaria de la organización (F11-11b)", () => {
  const ORG = "/api/v1/o/acme/organization/";
  const [READ, WRITE] = [`GET ${ORG}`, `PATCH ${ORG}`];
  const OWNER = [...ADMIN, "organization.view", "organization.manage"];
  const zone = (body: unknown = { timezone: "America/Lima" }) => ({ [READ]: ok(body) });
  const pick = (to: string) => {
    fireEvent.change(screen.getByLabelText("Zona horaria (IANA)"), { target: { value: to } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar zona" }));
  };

  it("el Owner la ve, elige otra zona IANA y la guarda con un PATCH", async () => {
    const api = serve({
      [GET]: ok(state(simulating(2))),
      ...zone(),
      [WRITE]: ok({ timezone: "America/New_York" }),
    });
    show(OWNER);
    const region = await card("Zona horaria");
    expect(await within(region).findByText("Zona actual: America/Lima")).toBeVisible();
    const picker = within(region).getByRole("combobox", { name: "Zona horaria (IANA)" });
    expect(picker).toHaveValue("America/Lima");
    const names = within(picker)
      .getAllByRole<HTMLOptionElement>("option")
      .map((o) => o.value);
    expect(names).toEqual(expect.arrayContaining(["America/New_York", "UTC", "Europe/Madrid"]));
    pick("America/Lima");
    expect(await within(region).findByText(/no hay cambios que guardar/)).toBeInTheDocument();
    pick("America/New_York");
    expect(await within(region).findByText(/quedó en America\/New_York/)).toBeInTheDocument();
    expect(within(region).getByText("Zona actual: America/New_York")).toBeVisible();
    expect(sent(api, WRITE)).toEqual([{ timezone: "America/New_York" }]);
    expect(sent(api, READ)).toHaveLength(1);
  });

  it("un 400 nombra el campo sin repetir el texto de la API ni cambiar la zona", async () => {
    const refused = {
      status: 400,
      body: { code: "VALIDATION_ERROR", fields: { timezone: ["SERVIDOR"] } },
    };
    serve({ [GET]: ok(state(simulating(2))), ...zone(), [WRITE]: refused });
    show(OWNER);
    const region = await card("Zona horaria");
    await within(region).findByText("Zona actual: America/Lima");
    pick("Europe/Madrid");
    const alert = await within(region).findByRole("alert");
    expect(alert).toHaveTextContent(/^Revisa «Zona horaria»: el servidor no la reconoce/);
    expect(alert.textContent).not.toMatch(/SERVIDOR|Madrid/);
    expect(within(region).getByText("Zona actual: America/Lima")).toBeVisible();
  });

  it("sin `Intl.supportedValuesOf`, se escribe a mano y la API la valida", async () => {
    vi.spyOn(Intl, "supportedValuesOf").mockImplementation(() => {
      throw new TypeError("no soportado");
    });
    const api = serve({
      [GET]: ok(state(simulating(2))),
      ...zone(),
      [WRITE]: ok({ timezone: "UTC" }),
    });
    show(OWNER);
    const region = await card("Zona horaria");
    const typed = await within(region).findByRole("textbox", { name: "Zona horaria (IANA)" });
    expect(typed).toHaveValue("America/Lima");
    pick("UTC");
    expect(await within(region).findByText("Zona actual: UTC")).toBeVisible();
    expect(sent(api, WRITE)).toEqual([{ timezone: "UTC" }]);
  });

  it("el Administrador (sin `organization.manage`) solo la lee", async () => {
    const api = serve({ [GET]: ok(state(simulating(2))), ...zone() });
    show([...ADMIN, "organization.view"]);
    const region = await card("Zona horaria");
    expect(await within(region).findByText("Zona actual: America/Lima")).toBeVisible();
    expect(within(region).getByText(/^Solo lectura: cambiarla pide/)).toBeVisible();
    expect(within(region).queryByRole("combobox")).toBeNull();
    expect(within(region).queryByRole("button")).toBeNull();
    expect(sent(api, WRITE)).toEqual([]);
  });

  it("un 403 o 404 al leerla es el error genérico, sin zona; sin `organization.view`, ni se pide", async () => {
    for (const [status, code, text] of [
      [403, "PERMISSION_DENIED", "No tienes permiso"],
      [404, "NOT_FOUND", "No encontramos"],
    ] as const) {
      serve({ [GET]: ok(state(simulating(2))), [READ]: fail(status, code) });
      show(OWNER);
      const region = await card("Zona horaria");
      expect(await within(region).findByRole("alert")).toHaveTextContent(text);
      expect(within(region).queryByText(/Zona actual/)).toBeNull();
      expect(within(region).queryByRole("combobox")).toBeNull();
      cleanup();
    }
    const api = serve({ [GET]: ok(state(simulating(2))) });
    show(ADMIN);
    await card(RULE);
    expect(screen.queryByRole("region", { name: "Zona horaria" })).toBeNull();
    expect(sent(api, READ)).toEqual([]);
  });
});
