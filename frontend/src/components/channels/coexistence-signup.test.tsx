import { act, cleanup, configure, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { CoexistenceSignup } from "./coexistence-signup";

const BASE = "/api/v1/o/acme/channels/whatsapp/embedded-signup/";
const [AVAILABLE, START, SIGNUP] = [`GET ${BASE}`, `POST ${BASE}start/`, `POST ${BASE}`];
const CODE = "sim-code-valid-0123456789";
const META = "https://www.facebook.com";
const IDS = { waba_id: "208765432109", phone_number_id: "109876543210" };
const FINISH = { type: "WA_EMBEDDED_SIGNUP", event: "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" };
const ON = { status: 200, body: { enabled: true } };
const started = { status: 200, body: { app_id: "1000001", config_id: "2000002", state: "st-1" } };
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
// Monta la página, acepta el aviso, da un nombre y pulsa «Continuar».
async function start(routes: Parameters<typeof mockApi>[0]) {
  const api = show(routes);
  fireEvent.click(await screen.findByLabelText(/Leí lo que cambia en el teléfono/));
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
    expect(FB.init).toHaveBeenCalledWith(expect.objectContaining({ appId: "1000001" }));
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
      ...{ name: "Tienda", code: CODE, state: "st-1", ...IDS },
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
});
