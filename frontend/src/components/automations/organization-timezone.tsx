"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { type FormEvent, useId, useRef, useState } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { Button } from "@/components/ui/button";
import {
  getOrganizationSettingsRetrieveQueryKey,
  organizationSettingsRetrieve,
  organizationSettingsUpdate,
} from "@/lib/api/client";
import type { OrganizationSettings } from "@/lib/api/model";
import { apiErrorKey } from "@/lib/api-errors";
import type { ApiError } from "@/lib/http";

import { Result, type Said } from "./automation-rule";

const BUTTON = "min-h-11 self-start sm:min-h-9";
const FIELD = "border-foreground/50 bg-surface h-11 w-full rounded-[10px] border px-3 text-[16px]";
// Las zonas IANA que conoce el navegador. Sin `Intl.supportedValuesOf` (navegadores antiguos),
// `null`: se escribe a mano. Solo orientan: la API valida y un 400 se dice aquí.
const browserZones = () => {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return null;
  }
};

// La zona horaria de la organización (F11-11b, ADR-049 §5): el horario de las automatizaciones.
// `organization.view` la lee; `organization.manage` (Owner) la cambia. Comodidad: la API decide.
export function OrganizationTimezone() {
  const t = useTranslations("automations.zone");
  const errors = useTranslations("errors");
  const { organization, permissions } = useTenant();
  const slug = organization.slug;
  const held = new Set(permissions.map((grant) => grant.code));
  const [view, manage] = [held.has("organization.view"), held.has("organization.manage")];
  const queryClient = useQueryClient();
  const key = getOrganizationSettingsRetrieveQueryKey(slug);
  const query = useQuery<OrganizationSettings, ApiError>({
    queryKey: key,
    queryFn: ({ signal }) => organizationSettingsRetrieve(slug, { signal }),
    enabled: view,
    ...{ refetchOnWindowFocus: false, refetchOnReconnect: false }, // no mover lo que se elige
  });
  const [zones] = useState(browserZones);
  const [draft, setDraft] = useState<string | null>(null);
  const [said, setSaid] = useState<Said>(null);
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const id = useId();
  if (!view) return null;
  const current = query.data?.timezone;
  const wanted = draft ?? current ?? "";

  async function save(event: FormEvent) {
    event.preventDefault();
    if (sending.current || !current) return;
    if (wanted === current) return setSaid({ text: t("unchanged") });
    sending.current = true;
    setBusy(true);
    setSaid(null);
    try {
      const value = await organizationSettingsUpdate(slug, { timezone: wanted });
      await queryClient.cancelQueries({ queryKey: key });
      queryClient.setQueryData(key, value); // la respuesta es la zona guardada
      setDraft(null);
      setSaid({ text: t("saved", { zone: value.timezone }) });
    } catch (error) {
      // Un 400 del campo se nombra; nunca se repite el texto de la API ni la zona enviada.
      const fields = (error as ApiError).fields;
      const bad = (error as ApiError).code === "VALIDATION_ERROR" && !!fields?.timezone;
      setSaid({ alert: true, text: bad ? t("invalid") : errors(`api.${apiErrorKey(error)}`) });
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  let body;
  if (current) {
    const options = [...new Set([...(zones ?? []), "UTC", current])].sort();
    const field = {
      ...{ className: FIELD, value: wanted, disabled: busy },
      onChange: ({ target }: { target: { value: string } }) => setDraft(target.value),
    };
    body = (
      <>
        <p className="text-sm">{t("current", { zone: current })}</p>
        {manage ? (
          <form onSubmit={(event) => void save(event)} className="flex flex-col gap-3" noValidate>
            <label className="flex min-w-0 flex-col gap-1.5 text-sm sm:max-w-sm">
              {t("label")}
              {zones ? (
                <select {...field}>
                  {options.map((zone) => (
                    <option key={zone}>{zone}</option>
                  ))}
                </select>
              ) : (
                <input {...field} autoComplete="off" spellCheck={false} />
              )}
            </label>
            <Button variant="primary" className={BUTTON} aria-disabled={busy}>
              {busy ? t("saving") : t("save")}
            </Button>
          </form>
        ) : (
          <p className="text-muted text-sm">{t("readOnly")}</p>
        )}
      </>
    );
  } else {
    body = (
      <p role={query.isError ? "alert" : "status"} className="text-muted text-sm">
        {query.isError ? errors(`api.${apiErrorKey(query.error)}`) : t("loading")}
      </p>
    );
  }

  return (
    <section
      aria-labelledby={id}
      className="border-border bg-surface flex flex-col gap-3 rounded-lg border p-4"
    >
      <h2 id={id} className="font-medium">
        {t("title")}
      </h2>
      <p className="text-muted text-sm">{t("about")}</p>
      {body}
      <Result said={said} />
    </section>
  );
}
