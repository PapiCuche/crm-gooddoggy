import { META_ORIGINS } from "@/lib/csp";

// Embedded Signup de Meta en el navegador (F7-13e, ADR-032 §2). Todo lo que llega de la ventana de
// Meta es dato no confiable: solo se aceptan mensajes de una lista EXACTA de orígenes (nunca
// `endsWith('facebook.com')`, que acepta `evilfacebook.com`), del tipo `WA_EMBEDDED_SIGNUP` y con
// ids de solo cifras; lo demás se ignora. De un error de Meta no se guarda ni se pinta su texto.
const ORIGINS: ReadonlySet<string> = new Set(META_ORIGINS);
const ID = /^[0-9]{5,30}$/; // `META_ID` del backend
const VERSION = /^v[0-9]{1,3}\.[0-9]{1,2}$/; // `_META_VERSION` de `config/env.py`
const SDK = "https://connect.facebook.net/en_US/sdk.js";
// `FINISH` es un alta de la Cloud API, no de la app del teléfono.
const KINDS: Record<string, string> = { CANCEL: "cancel", ERROR: "error", FINISH: "cloud" };

export type SignupEvent =
  | { kind: "finish"; waba_id: string; phone_number_id: string }
  | { kind: "cancel" | "error" | "cloud" };

export function readSignupMessage({ origin, data }: Pick<MessageEvent, "origin" | "data">) {
  if (!ORIGINS.has(origin)) return null;
  let message: unknown = data;
  try {
    if (typeof message === "string") message = JSON.parse(message);
  } catch {
    return null;
  }
  const { type, event, data: ids } = (message ?? {}) as Record<string, unknown>;
  if (type !== "WA_EMBEDDED_SIGNUP" || typeof event !== "string") return null;
  if (Object.hasOwn(KINDS, event)) return { kind: KINDS[event]! } as SignupEvent;
  if (event !== "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING") return null;
  const { waba_id, phone_number_id } = (ids ?? {}) as Record<string, unknown>;
  if (typeof waba_id !== "string" || typeof phone_number_id !== "string") return null;
  if (!ID.test(waba_id) || !ID.test(phone_number_id)) return null;
  return { kind: "finish", waba_id, phone_number_id } as SignupEvent;
}

export type Sdk = {
  init: (options: Record<string, unknown>) => void;
  login: (
    done: (response: { authResponse?: { code?: unknown } | null }) => void,
    options: object,
  ) => void;
};
declare global {
  interface Window {
    FB?: Sdk;
  }
}

// El SDK se pide solo desde la página del alta y solo al continuar. Lo inserta este script (que
// lleva el nonce de la página), así que 'strict-dynamic' lo admite sin tocar `script-src`.
let loading: Promise<Sdk> | null = null;
export async function loadSdk(appId: string, version: string): Promise<Sdk> {
  if (!VERSION.test(version)) throw new Error("SDK"); // nunca un valor raro al SDK
  loading ??= new Promise<Sdk>((resolve, reject) => {
    const script = Object.assign(document.createElement("script"), { src: SDK, async: true });
    script.crossOrigin = "anonymous";
    script.onload = () => (window.FB ? resolve(window.FB) : reject(new Error("SDK")));
    script.onerror = () => {
      script.remove();
      loading = null; // se puede volver a intentar
      reject(new Error("SDK"));
    };
    document.head.append(script);
  });
  const sdk = await loading;
  // La versión de la Graph API del backend (`META_GRAPH_VERSION`, de `start/`); sin XFBML ni
  // eventos de la app.
  sdk.init({ appId, version, xfbml: false, autoLogAppEvents: false });
  return sdk;
}

// Abre la ventana de Meta: se llama dentro del clic, o el navegador la bloquearía. Da el código
// intercambiable (o `null` si la persona no terminó), que la página envía al momento.
export function openSignup(sdk: Sdk, configId: string, done: (code: string | null) => void) {
  const extras = { setup: {}, featureType: "whatsapp_business_app_onboarding" };
  sdk.login(
    (response) => {
      const code = response?.authResponse?.code;
      done(typeof code === "string" && code ? code : null);
    },
    {
      ...{ config_id: configId, response_type: "code", override_default_response_type: true },
      extras: { ...extras, sessionInfoVersion: "3" },
    },
  );
}
