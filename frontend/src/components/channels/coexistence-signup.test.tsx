import { act, cleanup, configure, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { CoexistenceSignup, GIVE_UP_MS } from "./coexistence-signup";

const BASE = "/api/v1/o/acme/channels/whatsapp/embedded-signup/";
const [AVAILABLE, START, SIGNUP] = [`GET ${BASE}`, `POST ${BASE}start/`, `POST ${BASE}`];
const CODE = "sim-code-valid-0123456789";
const META = "https://www.facebook.com";
const IDS = { waba_id: "208765432109", phone_number_id: "109876543210" };
const FINISH = { type: "WA_EMBEDDED_SIGNUP", event: "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" };
const BOTH = { sync_contacts: true, sync_history: true };
const ON = { status: 200, body: { enabled: true, ...BOTH } };
const NONE = { sync_contacts: false, sync_history: false };
const started = {
  status: 200,
  body: { app_id: "1000001", config_id: "2000002", state: "st-1", graph_version: "v24.0" },
};
const tenant = {
  user: { id: "u1" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  permissions: [{ code: "channels.manage", scopes: [] }],
} as unknown as SelfContext;
configure({ asyncUtilTimeout: 4000 });
vi.setConfig({ testTimeout: 15_000 });

// El SDK de Meta nunca se descarga: el `<script>` que pide la página se intercepta y `FB` es falso.
// `loadSdk` guarda el SDK cargado entre pruebas: `FB` es siempre el mismo y cada prueba pone `login`.
const FB = { init: vi.fn(), login: vi.fn() };
let sdkFails = false;
const scripts: string[] = [];
beforeEach(() => {
  document.cookie = "csrftoken=token-de-prueba";
  [sdkFails, scripts.length, FB.login] = [false, 0, vi.fn()];
  vi.spyOn(document.head, "append").mockImplementation((node) => {
    const script = node as HTMLScriptElement;
    scripts.push(script.src);
    window.FB = sdkFails ? undefined : FB;
    queueMicrotask(() => (sdkFails ? script.onerror : script.onload)?.call(script, new Event("x")));
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const button = (name: string) => screen.getByRole("button", { name });
const calls = (api: ReturnType<typeof mockApi>) =>
  api.mock.calls.map(([url, init]) => `${init?.method ?? "GET"} ${String(url)}`);
const loginGives = (code: string | null) =>
  (FB.login = vi.fn((done) => done({ authResponse: code ? { code } : null })));
const post = (origin: string, data: unknown) =>
  act(() => window.dispatchEvent(new MessageEvent("message", { origin, data })));
const show = (routes: Parameters<typeof mockApi>[0]) => {
  const api = mockApi(routes);
  renderApp(
    <TenantProvider value={tenant}>
      <CoexistenceSignup />
    </TenantProvider>,
  );
  return api;
};
const HISTORY = /Pedir el historial de los chats/;
const CONTACTS = /Pedir la libreta del teléfono/;
const sentBody = (api: ReturnType<typeof mockApi>) =>
  api.mock.calls
    .filter(([url, init]) => init?.method === "POST" && url === BASE)
    .map(([, init]) => JSON.parse(String(init!.body)));
// Monta la página, acepta el aviso, da un nombre, marca `pick` y pulsa «Continuar».
async function start(routes: Parameters<typeof mockApi>[0], pick: RegExp[] = []) {
  const api = show(routes);
  fireEvent.click(await screen.findByLabelText(/Leí lo que cambia en el teléfono/));
  for (const label of pick) fireEvent.click(screen.getByLabelText(label));
  fireEvent.change(screen.getByLabelText("Nombre de la cuenta en el CRM"), {
    target: { value: "Tienda" },
  });
  fireEvent.click(button("Continuar"));
  return api;
}
const openMeta = async () =>
  fireEvent.click(await screen.findByRole("button", { name: "Abrir el alta de Meta" }));

describe("Alta con la app WhatsApp Business (F7-13e)", () => {
  // La primera: `loadSdk` guarda el SDK cargado, así que solo puede fallar antes de cargarlo.
  it("si el SDK no carga lo dice y se puede volver a intentar; solo se pide el de Meta", async () => {
    sdkFails = true;
    await start({ [AVAILABLE]: ON, [START]: started });
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo cargar el alta de Meta");
    expect(scripts).toEqual(["https://connect.facebook.net/en_US/sdk.js"]);
    sdkFails = false;
    fireEvent.click(button("Continuar"));
    await openMeta();
  });

  it.each([
    [{ status: 200, body: { enabled: false } }, /no está disponible en este despliegue/],
    [{ status: 403, body: { code: "PERMISSION_DENIED" } }, /No tienes permiso/],
  ])(
    "apagada o sin permiso: lo dice, sin formulario, sin más peticiones ni SDK",
    async (got, text) => {
      const api = show({ [AVAILABLE]: got });
      expect(await screen.findByText(text)).toBeVisible();
      expect(screen.queryByRole("button", { name: "Continuar" })).toBeNull();
      expect([calls(api), scripts]).toEqual([[AVAILABLE], []]);
    },
  );

  it("no empieza ni carga el SDK hasta aceptar las limitaciones y dar un nombre (D-COEX-08)", async () => {
    const api = show({ [AVAILABLE]: ON, [START]: started });
    const text = (await screen.findByRole("heading", { level: 2 })).parentElement!.textContent;
    for (const item of [/Los estados, las llamadas, el catálogo/, /mensajes temporales/,
      /Ver una vez» y la ubicación en tiempo real/, /solo lectura/, /grupos no se sincronizan/,
      /dispositivos vinculados se desvinculan/, /14 días/, /24 horas/,
      /«Enviado desde WhatsApp Business App»/]) expect(text).toMatch(item); // prettier-ignore
    expect(button("Continuar")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Nombre de la cuenta en el CRM"), {
      target: { value: "Tienda" },
    });
    expect(button("Continuar")).toBeDisabled(); // con nombre pero sin aceptar
    fireEvent.click(screen.getByLabelText(/Leí lo que cambia/));
    expect([calls(api), scripts]).toEqual([[AVAILABLE], []]);
    fireEvent.click(button("Continuar"));
    await openMeta();
    expect(calls(api)).toEqual([AVAILABLE, START]);
    expect(FB.init).toHaveBeenCalledWith(
      expect.objectContaining({ appId: "1000001", version: "v24.0" }),
    );
  });

  it("envía el código, el `state` y los ids en cuanto los tiene y no deja el código en el navegador", async () => {
    loginGives(CODE);
    const api = await start({ [AVAILABLE]: ON, [START]: started, [SIGNUP]: { status: 201 } });
    await openMeta();
    const options = FB.login.mock.calls[0]![1];
    expect(options).toMatchObject({ config_id: "2000002", response_type: "code" });
    expect(options.extras.featureType).toBe("whatsapp_business_app_onboarding");
    post("https://evilfacebook.com", { ...FINISH, data: IDS }); // otro origen: se ignora
    expect(calls(api)).not.toContain(SIGNUP); // el código solo no basta: faltan los ids
    post(META, JSON.stringify({ ...FINISH, data: IDS }));
    expect(await screen.findByText(/quedó conectada en coexistencia/)).toHaveTextContent("Tienda");
    const sent = api.mock.calls.find(([url, init]) => init?.method === "POST" && url === BASE);
    expect(JSON.parse(String(sent![1]!.body))).toEqual({
      ...{ name: "Tienda", code: CODE, state: "st-1", ...IDS, ...NONE },
    });
    const page = new XMLSerializer().serializeToString(document.body) + location.href;
    expect(page + JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(CODE);
  });

  it.each([
    ["CANCEL", "Cerraste la ventana de Meta"],
    ["ERROR", "Meta no pudo completar el alta"],
    ["FINISH", "no se hizo desde la app WhatsApp Business"],
  ])("%s de Meta: texto propio, sin enviar nada ni el texto del proveedor", async (event, text) => {
    const api = await start({ [AVAILABLE]: ON, [START]: started });
    await openMeta();
    const data = { error_message: "<b>texto del proveedor</b>", ...IDS };
    post(META, { type: "WA_EMBEDDED_SIGNUP", event, data });
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(document.body.textContent).not.toContain("texto del proveedor");
    expect(calls(api)).not.toContain(SIGNUP);
    expect(button("Continuar")).toBeEnabled(); // de vuelta al principio
  });

  it("cerrar la ventana sin código es cancelar", async () => {
    loginGives(null);
    await start({ [AVAILABLE]: ON, [START]: started });
    await openMeta();
    expect(await screen.findByRole("alert")).toHaveTextContent("Cerraste la ventana de Meta");
  });

  it.each([
    [409, "CHANNEL_SIGNUP_RESTART", "Vuelve a empezar desde el principio"],
    [400, "CHANNEL_NOT_ON_BUSINESS_APP", "no está en la app WhatsApp Business"],
    [400, "CHANNEL_CREDENTIALS_REJECTED", "Meta no aceptó ese token"],
    [500, "INTERNAL_ERROR", "No se pudo conectar"],
  ])("el backend responde %i %s: lo explica y vuelve al principio", async (status, code, text) => {
    loginGives(CODE);
    await start({ [AVAILABLE]: ON, [START]: started, [SIGNUP]: { status, body: { code } } });
    await openMeta();
    post(META, { ...FINISH, data: IDS });
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(button("Continuar")).toBeEnabled();
  });

  it("apagada entre la carga y el comienzo (409 CHANNEL_NOT_ENABLED): no disponible", async () => {
    await start({
      [AVAILABLE]: ON,
      [START]: { status: 409, body: { code: "CHANNEL_NOT_ENABLED" } },
    });
    expect(await screen.findByText(/no está disponible en este despliegue/)).toBeVisible();
    expect(scripts).toEqual([]);
  });

  // F7-13e2: las dos elecciones, solo las que la API ofrece a quien mira; el alta decide.
  it.each([
    [BOTH, [HISTORY, CONTACTS]],
    [{ sync_contacts: true, sync_history: false }, [CONTACTS]],
    [NONE, []],
  ])("ofrece %j y explica que es una sola vez en 24 h", async (offer, labels) => {
    show({ [AVAILABLE]: { status: 200, body: { enabled: true, ...offer } } });
    const group = await screen.findByRole("group", { name: "Qué pedir del teléfono (opcional)" });
    expect(group).toHaveTextContent(/una vez y dentro de las 24 horas desde el alta/);
    const boxes = screen.queryAllByRole("checkbox").slice(1); // la primera, aceptar el aviso
    expect(boxes.map((box) => (box.closest("label") as HTMLElement).textContent)).toEqual(
      labels.map((label) => expect.stringMatching(label)),
    );
    expect(group.textContent!.includes("no se pueden pedir el historial ni la libreta")).toBe(
      labels.length === 0,
    );
    expect(document.body.textContent).not.toContain("Esta versión no importa el historial");
    if (labels.includes(CONTACTS)) expect(group).toHaveTextContent(/no crea ni cambia contactos/);
  });

  it("envía lo elegido; lo que no se ofrece va en `false`", async () => {
    loginGives(CODE);
    const offer = {
      status: 200,
      body: { enabled: true, sync_contacts: true, sync_history: false },
    };
    const api = await start({ [AVAILABLE]: offer, [START]: started, [SIGNUP]: { status: 201 } }, [
      CONTACTS,
    ]);
    expect(screen.getByLabelText(CONTACTS)).toBeDisabled(); // ni elegir ni el nombre, en el flujo
    expect(screen.getByLabelText(/Leí lo que cambia/)).toBeDisabled();
    await openMeta();
    post(META, { ...FINISH, data: IDS });
    await screen.findByText(/quedó conectada en coexistencia/);
    expect(sentBody(api)).toMatchObject([{ sync_contacts: true, sync_history: false }]);
  });

  it.each([
    ["CHANNEL_SYNC_NOT_ALLOWED", /el historial solo lo pide el propietario/],
    ["PERMISSION_DENIED", /^No se pudo conectar\. Vuelve a empezar\.$/], // otro 403: el genérico
  ])(
    "un 403 %s con el historial elegido: su texto, al principio y sin repetir",
    async (c, text) => {
      loginGives(CODE);
      const denied = { status: 403, body: { code: c } };
      const api = await start({ [AVAILABLE]: ON, [START]: started, [SIGNUP]: denied }, [HISTORY]);
      await openMeta();
      post(META, { ...FINISH, data: IDS });
      expect(await screen.findByRole("alert")).toHaveTextContent(text);
      expect(sentBody(api)).toMatchObject([{ sync_history: true, sync_contacts: false }]);
      expect(button("Continuar")).toBeEnabled();
    },
  );

  it("un CANCEL tardío después de conectar no devuelve la pantalla al principio", async () => {
    const done: ((response: { authResponse: { code: string } | null }) => void)[] = [];
    FB.login = vi.fn((callback) => done.push(callback));
    await start({ [AVAILABLE]: ON, [START]: started, [SIGNUP]: { status: 201 } });
    await openMeta();
    post(META, { ...FINISH, data: IDS });
    act(() => done[0]!({ authResponse: { code: CODE } }));
    await screen.findByText(/quedó conectada en coexistencia/);
    act(() => done[0]!({ authResponse: null })); // el mismo intento, otra vez y sin código
    post(META, { type: "WA_EMBEDDED_SIGNUP", event: "CANCEL" });
    expect(screen.getByText(/quedó conectada en coexistencia/)).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("al dejar de esperar, la página deja de escuchar a Meta", async () => {
    await start({ [AVAILABLE]: ON, [START]: started });
    await openMeta();
    post(META, { type: "WA_EMBEDDED_SIGNUP", event: "CANCEL" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Cerraste la ventana de Meta");
    post(META, { type: "WA_EMBEDDED_SIGNUP", event: "ERROR" }); // ya no escucha
    expect(screen.getByRole("alert")).toHaveTextContent("Cerraste la ventana de Meta");
  });

  it("un nombre en blanco no deja empezar", async () => {
    show({ [AVAILABLE]: ON });
    fireEvent.click(await screen.findByLabelText(/Leí lo que cambia/));
    fireEvent.change(screen.getByLabelText("Nombre de la cuenta en el CRM"), {
      target: { value: "   " },
    });
    expect(button("Continuar")).toBeDisabled();
  });

  it("el código tardío de un intento abandonado no se envía; el del intento nuevo, sí", async () => {
    const done: ((response: { authResponse: { code: string } }) => void)[] = [];
    FB.login = vi.fn((callback) => done.push(callback));
    const api = await start({ [AVAILABLE]: ON, [START]: started, [SIGNUP]: { status: 201 } });
    await openMeta();
    fireEvent.click(button("Volver a empezar"));
    fireEvent.click(button("Continuar"));
    await openMeta();
    act(() => done[0]!({ authResponse: { code: "codigo-del-primero" } }));
    post(META, { ...FINISH, data: IDS });
    expect(calls(api)).not.toContain(SIGNUP); // el primero no cuenta: falta el código del nuevo
    act(() => done[1]!({ authResponse: { code: CODE } }));
    await screen.findByText(/quedó conectada en coexistencia/);
    expect(sentBody(api)).toMatchObject([{ code: CODE }]);
  });

  it("con el código y sin los ids de Meta, al cabo del plazo lo olvida y vuelve a empezar", async () => {
    loginGives(CODE);
    const api = await start({ [AVAILABLE]: ON, [START]: started });
    await screen.findByRole("button", { name: "Abrir el alta de Meta" });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      fireEvent.click(button("Abrir el alta de Meta"));
      post(META, { type: "WA_EMBEDDED_SIGNUP", event: "FINISH_ONLY_WABA", data: IDS });
      act(() => vi.advanceTimersByTime(GIVE_UP_MS - 1));
      expect(screen.queryByRole("alert")).toBeNull();
      act(() => vi.advanceTimersByTime(1));
      expect(screen.getByRole("alert")).toHaveTextContent("Meta no confirmó el número");
    } finally {
      vi.useRealTimers();
    }
    post(META, { ...FINISH, data: IDS }); // ya no espera: nada se envía
    expect(calls(api)).not.toContain(SIGNUP);
  });

  it("volver a empezar con el código a medias apaga el plazo: no salta después", async () => {
    loginGives(CODE);
    await start({ [AVAILABLE]: ON, [START]: started });
    await screen.findByRole("button", { name: "Abrir el alta de Meta" });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      fireEvent.click(button("Abrir el alta de Meta")); // el código, sin los ids
      fireEvent.click(button("Volver a empezar"));
      act(() => vi.advanceTimersByTime(GIVE_UP_MS));
      expect(screen.queryByRole("alert")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
