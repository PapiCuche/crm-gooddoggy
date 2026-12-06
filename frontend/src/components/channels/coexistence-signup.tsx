"use client";

import { useTranslations } from "next-intl";
import { useEffect, useRef, useState } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { isStepUpCancelled, useStepUp } from "@/components/security/use-step-up";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/text-field";
import {
  channelsWhatsappSignup,
  channelsWhatsappSignupStart,
  useChannelsWhatsappSignupAvailable,
} from "@/lib/api/client";
import { ApiError } from "@/lib/http";

import { Plain } from "../inbox/plain";
import { channelError } from "./channel-errors";
import { loadSdk, openSignup, readSignupMessage, type Sdk } from "./meta-signup";

type Step = "notice" | "preparing" | "ready" | "waiting" | "sending" | "done";
const NOTICE = ["disappearing", "viewOnce", "broadcast", "groups", "companions", "inactive"];
const RULES = ["window", "echoes", "consent"];
// `syncDenied`: el 403 `CHANNEL_SYNC_NOT_ALLOWED` (lo elegido del teléfono); `TIMEOUT`: abajo.
const OWN = [
  "CANCEL",
  "ERROR",
  "CLOUD",
  "SDK",
  "CHANNEL_SIGNUP_RESTART",
  "notOnApp",
  "TIMEOUT",
  "syncDenied",
];
const SYNCS = ["sync_history", "sync_contacts"] as const;
type Syncs = Record<(typeof SYNCS)[number], boolean>;
// Con el código o los ids y sin el otro: Meta no terminó el alta de la app (p. ej., un `FINISH_*`
// que esta versión no conoce). Pasado este tiempo, el código sale de la memoria y se vuelve a empezar.
export const GIVE_UP_MS = 60_000;

// El alta en coexistencia con la app WhatsApp Business (F7-13e, ADR-032 §2), en la única ruta con
// excepción de CSP y COOP y la única que pide el SDK de Meta. Primero se acepta lo que cambia en el
// teléfono (D-COEX-08); «Continuar» pide el segundo factor, el `state` y el SDK; «Abrir» abre Meta
// dentro del clic. Código y `state` solo en memoria; el código sale en cuanto llegan los ids.
// F7-13e2: el historial y la libreta se eligen aquí (una sola vez, dentro de las 24 h del alta), solo
// si la API dice que quien mira puede pedirlos; el alta lo vuelve a comprobar (la frontera). La libreta
// no se importa: solo se cruza con los números que ya tienen conversación (D-COEX-03).
export function CoexistenceSignup() {
  const slug = useTenant().organization.slug;
  const t = useTranslations("channels.coexistence");
  const channels = useTranslations("channels");
  const errors = useTranslations("channels.errors");
  const available = useChannelsWhatsappSignupAvailable(slug, { query: { retry: false } });
  const { withStepUp, dialog } = useStepUp();
  const [step, setStep] = useState<Step>("notice");
  const [accepted, setAccepted] = useState(false);
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [off, setOff] = useState(false);
  const [chosen, setChosen] = useState<Syncs>({ sync_history: false, sync_contacts: false });
  // Cada intento tiene su número: lo que llegue tarde de un intento abandonado no se usa.
  const attempt = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const ready = useRef<{ configId: string; state: string; sdk: Sdk } | null>(null);
  const got = useRef<{ code?: string; ids?: { waba_id: string; phone_number_id: string } }>({});

  const stop = () => {
    clearTimeout(timer.current);
    timer.current = undefined;
  };
  const reset = (text: string | null = null) => {
    attempt.current += 1;
    stop();
    ready.current = null;
    got.current = {};
    setStep("notice");
    setProblem(text);
  };
  // Los de Meta y los propios del alta, con texto fijo; los del canal, como al conectar con token.
  const fail = (own: string, error?: unknown) => {
    const code = error instanceof ApiError ? error.code : own;
    const known = error instanceof ApiError ? channelError(error, errors)?.text : null;
    if (code === "CHANNEL_NOT_ENABLED") setOff(true);
    const mine =
      code === "CHANNEL_NOT_ON_BUSINESS_APP"
        ? "notOnApp"
        : code === "CHANNEL_SYNC_NOT_ALLOWED"
          ? "syncDenied"
          : code;
    reset(OWN.includes(mine) ? t(`errors.${mine}`) : (known ?? t("errors.failed")));
  };

  // Con el código y los ids, al backend en el acto (el código caduca). Nada queda en el navegador.
  const send = () => {
    const { code, ids } = got.current;
    const now = ready.current;
    if (!now || !(code || ids)) return;
    if (!code || !ids) {
      timer.current ??= setTimeout(() => fail("TIMEOUT"), GIVE_UP_MS);
      return;
    }
    attempt.current += 1; // lo que llegue después de este intento ya no cuenta
    stop();
    got.current = {};
    ready.current = null;
    setStep("sending");
    const wanted = (key: (typeof SYNCS)[number]) => chosen[key] && available.data?.[key] === true;
    const syncs = { sync_history: wanted("sync_history"), sync_contacts: wanted("sync_contacts") };
    const body = { name, code, state: now.state, ...ids, ...syncs };
    withStepUp(() => channelsWhatsappSignup(slug, body)).then(
      () => setStep("done"),
      (error: unknown) => fail("CHANNEL_SIGNUP_RESTART", isStepUpCancelled(error) ? null : error),
    );
  };

  useEffect(() => {
    if (step !== "waiting") return;
    const listen = (event: MessageEvent) => {
      const message = readSignupMessage(event);
      if (!message) return; // otro origen, otro tipo o ids raros: se ignora
      if (message.kind !== "finish") return fail(message.kind.toUpperCase());
      got.current.ids = { waba_id: message.waba_id, phone_number_id: message.phone_number_id };
      send();
    };
    window.addEventListener("message", listen);
    return () => window.removeEventListener("message", listen);
  });

  if (available.isPending) return <p role="status">{t("loading")}</p>;
  if (available.error) {
    const denied = available.error instanceof ApiError && available.error.status === 403;
    return <p role="alert">{denied ? errors("denied") : t("errors.failed")}</p>;
  }

  const offered = SYNCS.filter((key) => available.data[key] === true);
  const prepare = () => {
    reset();
    setStep("preparing");
    withStepUp(() => channelsWhatsappSignupStart(slug)).then(
      (start) =>
        loadSdk(start.app_id, start.graph_version).then(
          (sdk) => {
            ready.current = { configId: start.config_id, state: start.state, sdk };
            setStep("ready");
          },
          () => fail("SDK"),
        ),
      (error: unknown) => (isStepUpCancelled(error) ? reset() : fail("", error)),
    );
  };
  const open = () => {
    const now = ready.current;
    if (!now) return fail("CHANNEL_SIGNUP_RESTART");
    const mine = ++attempt.current;
    stop();
    got.current = {};
    setStep("waiting");
    openSignup(now.sdk, now.configId, (code) => {
      if (mine !== attempt.current) return; // de un intento abandonado
      if (!code) return fail("CANCEL");
      got.current.code = code;
      send();
    });
  };
  const flow = step === "ready" || step === "waiting" || step === "sending";
  const list = (keys: string[], group: string) => (
    <ul className="flex list-disc flex-col gap-1 pl-5 text-sm">
      {keys.map((key) => (
        <li key={key}>{t(`notice.${group}.${key}`)}</li>
      ))}
    </ul>
  );

  return (
    <section className="flex max-w-3xl flex-col gap-6">
      <div className="flex flex-col gap-2">
        <p className="text-[13px] tracking-wide uppercase">{channels("eyebrow")}</p>
        <h1 className="text-[28px] leading-tight font-bold tracking-[0.02em]">{t("entry")}</h1>
        <p className="text-muted">{t("intro")}</p>
      </div>
      {off || !available.data.enabled ? (
        <p role="status">{t("off")}</p>
      ) : step === "done" ? (
        <p role="status" className="wrap-anywhere">
          {t.rich("done", { name: name.trim(), n: (chunks) => <Plain>{chunks}</Plain> })}
        </p>
      ) : (
        <>
          <div className="border-border bg-surface flex flex-col gap-4 rounded-lg border p-4">
            <h2 className="font-medium">{t("notice.title")}</h2>
            <p className="text-sm">{t("notice.stays")}</p>
            {list(NOTICE, "limits")}
            {list(RULES, "rules")}
            <p className="text-muted text-sm">{t("notice.requirements")}</p>
            <label className="flex min-h-11 items-center gap-2 text-sm font-medium">
              <input
                type="checkbox"
                checked={accepted}
                disabled={step !== "notice"}
                onChange={(event) => setAccepted(event.target.checked)}
              />
              {t("notice.accept")}
            </label>
          </div>
          <fieldset className="border-border flex flex-col gap-2 rounded-lg border p-4">
            <legend className="px-1 font-medium">{t("syncs.title")}</legend>
            <p className="text-sm">{t("syncs.once")}</p>
            {offered.length ? (
              offered.map((key) => (
                <label key={key} className="flex min-h-11 items-start gap-2 pt-3 text-sm">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={chosen[key]}
                    disabled={step !== "notice"}
                    onChange={(event) => setChosen({ ...chosen, [key]: event.target.checked })}
                  />
                  {t(`syncs.${key}`)}
                </label>
              ))
            ) : (
              <p className="text-muted text-sm">{t("syncs.none")}</p>
            )}
          </fieldset>
          <TextField
            label={t("name")}
            maxLength={100}
            value={name}
            disabled={step !== "notice"}
            onChange={(event) => setName(event.target.value)}
          />
          {problem ? (
            <p role="alert" className="text-danger text-sm">
              {problem}
            </p>
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="accent"
              disabled={flow ? step !== "ready" : !accepted || !name.trim() || step !== "notice"}
              onClick={flow ? open : prepare}
            >
              {t(step === "ready" ? "open" : step === "notice" ? "continue" : step)}
            </Button>
            {flow ? (
              <Button variant="ghost" disabled={step === "sending"} onClick={() => reset()}>
                {t("restart")}
              </Button>
            ) : null}
          </div>
          <p role="status" className="text-muted text-sm">
            {step === "ready" || step === "waiting" ? t(`${step}Note`) : ""}
          </p>
        </>
      )}
      {/* Un enlace normal, no del router: la página siguiente se pide entera y vuelve a la CSP de
          siempre (la excepción no se queda en el documento). */}
      <a className="text-sm underline" href={`/o/${slug}/canales`}>
        {t("back")}
      </a>
      {dialog}
    </section>
  );
}
