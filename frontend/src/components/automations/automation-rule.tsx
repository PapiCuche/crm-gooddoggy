"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useFormatter, useTranslations } from "next-intl";
import { type FormEvent, useId, useRef, useState } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { Button } from "@/components/ui/button";
import { automationsRuleUpdate, getAutomationsRetrieveQueryKey } from "@/lib/api/client";
import type { AutomationModeEnum, AutomationRule, Automations } from "@/lib/api/model";
import { apiErrorKey } from "@/lib/api-errors";
import type { ApiError } from "@/lib/http";
import { text } from "@/lib/message-text";

import messages from "../../../messages/es-PE.json";
import { SimulateSummary, WHEN } from "./automation-runs";

const MODES: readonly AutomationModeEnum[] = ["OFF", "SIMULATE", "ON"];
const WEEK = [1, 2, 3, 4, 5, 6, 7];
// Los rangos de `apps.automations.params` (`min`/`max` orientan; el formulario no los valida:
// solo un campo vacío, número u hora, se detiene aquí). La API es la que valida.
const NUMBERS: Record<string, readonly [number, number]> = {
  ...{ first_after_minutes: [1, 1440], escalate_after_minutes: [1, 1440], max_recipients: [1, 3] },
  ...{ max_open_per_user: [1, 100], after_hours: [1, 720], before_expiry_hours: [0, 720] },
};
const OWN = ["SIMULATION_TOO_SHORT", "STALE_VERSION", "VALIDATION_ERROR"];
const FIELD = "border-foreground/50 bg-surface h-11 w-full rounded-[10px] border px-3 text-[16px]";
// Un día ISO (1 = lunes) con el nombre corto del idioma: el 1 de enero de 2024 fue lunes.
const dayOf = (day: number) => new Date(Date.UTC(2024, 0, day));
export type Said = { text: string; alert?: boolean } | null;
const start = (rule: AutomationRule) => ({ mode: rule.mode, params: rule.params, reviewed: false });
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

// Una regla (F11-08a, ADR-049 §2, E2): su modo y sus parámetros; con `automations.manage` se
// edita y sin él se lee. `ON` solo tras 7 días en SIMULATE (`on_allowed_at`) y con la revisión
// del propietario marcada; es comodidad: la API rechaza `ON` antes de tiempo y aquí se enseña.
export function AutomationRuleCard({ rule, manage }: { rule: AutomationRule; manage: boolean }) {
  const t = useTranslations("automations");
  const errors = useTranslations("errors");
  const format = useFormatter();
  const { organization } = useTenant();
  const queryClient = useQueryClient();
  const key = getAutomationsRetrieveQueryKey(organization.slug);
  const name = text(messages.automations.rules, `${rule.key}.name`) ?? rule.key;
  const id = useId();
  // Lo que se edita y la regla de la que parte (`from`). Si la regla cambia de versión (el guardado
  // de otra regla trae la lectura entera, o se relee), un borrador sin cambios la sigue, igual que
  // tras el guardado propio (`own`); uno con cambios se queda y lo avisa. Guardar envía la versión
  // de partida: la API responde `STALE_VERSION` y nunca se pisa un cambio en silencio.
  const [from, setFrom] = useState(rule);
  const [draft, setDraft] = useState(() => start(rule));
  const [own, setOwn] = useState<number | null>(null);
  const reset = (next: AutomationRule) => {
    setFrom(next);
    setDraft(start(next));
  };
  const dirty = draft.mode !== from.mode || !same(draft.params, from.params);
  if (from.version !== rule.version && (!dirty || rule.version === own)) reset(rule);
  const changed = from.version !== rule.version;
  const [said, setSaid] = useState<Said>(null);
  const [missing, setMissing] = useState(false);
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const review = useRef<HTMLInputElement>(null);
  const [now] = useState(() => Date.now()); // la hora al abrir la pantalla
  const when = (at: string) => format.dateTime(new Date(at), WHEN);
  const allowedAt = rule.mode === "SIMULATE" ? rule.on_allowed_at : null;
  const onAllowed = rule.mode === "ON" || (!!allowedAt && Date.parse(allowedAt) <= now);
  const toOn = draft.mode === "ON" && rule.mode !== "ON";

  async function save(event: FormEvent) {
    event.preventDefault();
    if (sending.current) return;
    const params = Object.fromEntries(
      Object.entries(draft.params).filter(([k, v]) => !same(v, from.params[k])),
    );
    const mode = draft.mode === from.mode ? undefined : draft.mode;
    if (!mode && Object.keys(params).length === 0) return setSaid({ text: t("unchanged") });
    const empty = Object.keys(draft.params).find((param) => draft.params[param] === "");
    if (empty) return setSaid({ alert: true, text: t("errors.field", { field: label(empty) }) });
    if (toOn && !draft.reviewed) {
      setMissing(true);
      return review.current?.focus();
    }
    sending.current = true;
    setBusy(true);
    setSaid(null);
    try {
      const body = { version: from.version, ...(mode ? { mode } : {}) };
      const value = await automationsRuleUpdate(organization.slug, rule.key, {
        ...body,
        ...(Object.keys(params).length ? { params } : {}),
      });
      await queryClient.cancelQueries({ queryKey: key });
      queryClient.setQueryData(key, value);
      setOwn(value.rules.find((one) => one.key === rule.key)?.version ?? null);
      setSaid({ text: t("saved", { name }) });
    } catch (error) {
      const code = (error as ApiError).code;
      if (code === "STALE_VERSION") {
        await queryClient.invalidateQueries({ queryKey: key });
        const fresh = queryClient.getQueryData<Automations>(key)?.rules;
        const current = fresh?.find((one) => one.key === rule.key);
        if (current) reset(current);
      }
      // De un 400, solo el nombre del parámetro (antes de «:»), con su etiqueta; nunca su texto.
      const bad = String((error as ApiError).fields?.params ?? "").split(":")[0] ?? "";
      const why = OWN.includes(code) ? t(`errors.${code}`) : errors(`api.${apiErrorKey(error)}`);
      const named = Object.hasOwn(rule.params, bad) && t("errors.field", { field: label(bad) });
      setSaid({ alert: true, text: named || why });
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  const set = (param: string, value: unknown) =>
    setDraft((before) => ({ ...before, params: { ...before.params, [param]: value } }));
  const days = (draft.params.days as number[] | undefined) ?? [];
  const label = (param: string) => t(`params.${param}`);
  const weekday = (day: number) =>
    format.dateTime(dayOf(day), { weekday: "short", timeZone: "UTC" });
  const shown = (param: string, value: unknown) =>
    param === "days" && Array.isArray(value) ? value.map(weekday).join(", ") : String(value);

  const left = allowedAt ? format.relativeTime(new Date(allowedAt), now) : "";
  const wait = allowedAt && t("on.wait", { left, at: when(allowedAt) });
  const explain =
    rule.mode === "ON" ? null : (
      <div id={`${id}-on`} className="text-muted flex flex-col gap-1 text-sm">
        <p>{t("on.rule")}</p>
        <p>{rule.mode === "OFF" ? t("on.needsSimulate") : onAllowed ? t("on.ready") : wait}</p>
      </div>
    );

  return (
    <section
      aria-labelledby={`${id}-title`}
      className="border-border bg-surface flex flex-col gap-3 rounded-lg border p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id={`${id}-title`} className="font-medium">
          {name}
        </h2>
        <span className="bg-surface-raised rounded-md px-2 py-0.5 font-mono text-sm">
          {rule.mode}
        </span>
      </div>
      <p className="text-muted text-sm">{text(messages.automations.rules, `${rule.key}.about`)}</p>
      <SimulateSummary rule={rule} />
      {manage ? (
        <form onSubmit={(event) => void save(event)} className="flex flex-col gap-4" noValidate>
          <fieldset disabled={busy} className="flex flex-col gap-2">
            <legend className="mb-1 text-sm font-medium">{t("mode.label")}</legend>
            {MODES.map((mode) => (
              <label key={mode} className="flex min-h-11 items-center gap-2 text-sm sm:min-h-8">
                <input
                  type="radio"
                  name={`${id}-mode`}
                  value={mode}
                  className="size-4 shrink-0"
                  checked={draft.mode === mode}
                  disabled={mode === "ON" && !onAllowed}
                  aria-describedby={mode === "ON" && explain ? `${id}-on` : undefined}
                  onChange={() =>
                    mode === "ON" && !onAllowed ? null : setDraft((b) => ({ ...b, mode }))
                  }
                />
                {t(`mode.${mode}`)}
              </label>
            ))}
          </fieldset>
          {explain}
          {toOn ? (
            <label className="flex min-h-11 items-start gap-2 text-sm">
              <input
                ref={review}
                type="checkbox"
                className="mt-0.5 size-4 shrink-0"
                checked={draft.reviewed}
                aria-invalid={missing && !draft.reviewed}
                onChange={(event) => setDraft((b) => ({ ...b, reviewed: event.target.checked }))}
              />
              {t("on.reviewed")}
            </label>
          ) : null}
          {toOn && missing && !draft.reviewed ? (
            <p role="alert" className="text-danger text-sm">
              {t("on.required")}
            </p>
          ) : null}
          <fieldset disabled={busy} className="grid gap-3 sm:grid-cols-2">
            <legend className="mb-2 text-sm font-medium">{t("params.title")}</legend>
            {Object.entries(draft.params).map(([param, value]) =>
              param === "days" ? (
                <fieldset key={param} className="flex flex-col gap-1.5 sm:col-span-2">
                  <legend className="mb-1 text-sm">{label(param)}</legend>
                  <div className="flex flex-wrap gap-x-4">
                    {WEEK.map((day) => (
                      <label
                        key={day}
                        className="flex min-h-11 items-center gap-2 text-sm sm:min-h-8"
                      >
                        <input
                          type="checkbox"
                          className="size-4"
                          checked={days.includes(day)}
                          onChange={({ target }) =>
                            set(
                              "days",
                              WEEK.filter((d) => (d === day ? target.checked : days.includes(d))),
                            )
                          }
                        />
                        {weekday(day)}
                      </label>
                    ))}
                  </div>
                </fieldset>
              ) : (
                <label key={param} className="flex min-w-0 flex-col gap-1.5 text-sm">
                  {label(param)}
                  <input
                    className={FIELD}
                    type={NUMBERS[param] ? "number" : "time"}
                    min={NUMBERS[param]?.[0]}
                    max={NUMBERS[param]?.[1]}
                    value={String(value)}
                    onChange={({ target }) =>
                      set(
                        param,
                        NUMBERS[param] && target.value !== "" ? Number(target.value) : target.value,
                      )
                    }
                  />
                </label>
              ),
            )}
          </fieldset>
          {changed ? (
            <div className="flex flex-col items-start gap-2">
              <p role="status" className="text-sm">
                {t("changed")}
              </p>
              <Button
                type="button"
                variant="ghost"
                className="border-border min-h-11 border sm:min-h-9"
                onClick={() => {
                  reset(rule);
                  setSaid(null);
                }}
              >
                {t("reload")}
              </Button>
            </div>
          ) : null}
          <Button variant="primary" className="min-h-11 self-start sm:min-h-9" aria-disabled={busy}>
            {busy ? t("saving") : t("save")}
          </Button>
        </form>
      ) : (
        <>
          <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_minmax(0,1fr)]">
            <dt className="text-muted">{t("mode.label")}</dt>
            <dd>{t(`mode.${rule.mode}`)}</dd>
            {Object.entries(rule.params).map(([param, value]) => (
              <div key={param} className="contents">
                <dt className="text-muted">{label(param)}</dt>
                <dd>{shown(param, value)}</dd>
              </div>
            ))}
          </dl>
          {explain}
          <p className="text-muted text-sm">{t("readOnly")}</p>
        </>
      )}
      <Result said={said} />
    </section>
  );
}

// Lo que pasó al guardar, pausar o reanudar. El estado siempre está montado: un lector de
// pantalla anuncia el resultado cuando cambia; un fallo es una alerta.
export function Result({ said }: { said: Said }) {
  const ok = said && !said.alert;
  return (
    <>
      {said?.alert ? (
        <p role="alert" className="text-danger text-sm">
          {said.text}
        </p>
      ) : null}
      <p role="status" className={ok ? "text-sm" : "sr-only"}>
        {ok ? said.text : ""}
      </p>
    </>
  );
}
