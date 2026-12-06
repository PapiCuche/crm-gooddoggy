import { Check, CircleHelp, Clock, Minus, Smartphone, TriangleAlert, X } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";

import type { ChannelAccount } from "@/lib/api/model";
import { CoexistenceSyncStateEnum } from "@/lib/api/model";
import { cn } from "@/lib/utils";

// Una cuenta en coexistencia con la app WhatsApp Business (F7-13e2, ADR-032 §2 y §8): lo que el CRM
// no hace en el teléfono y el estado de las dos sincronizaciones de una sola vez (F7-13d2). Cada
// estado lleva icono y texto, nunca solo color; un código que esta versión no conoce se dice como
// desconocido, nunca con la clave en crudo. El fin del plazo de 24 h es el que da la API, solo para
// mostrar: la base decide, y esta pantalla no esconde ni bloquea nada por el reloj de quien mira.
// La libreta nunca se importa (D-COEX-03, F7-13i): solo se cruza con los números que ya tienen
// conversación y nunca llega a `COMPLETE`, así que en curso no se dice «importando». Con la app
// desconectada (o pendiente de confirmarlo) el aviso «sigue en la app» no se muestra.
const STATE = {
  NOT_REQUESTED: { Icon: Minus, tone: "text-muted" },
  REQUESTED: { Icon: Clock, tone: "text-muted" },
  IN_PROGRESS: { Icon: Clock, tone: "text-muted" },
  COMPLETE: { Icon: Check, tone: "text-success" },
  DECLINED: { Icon: X, tone: "text-muted" },
  EXPIRED: { Icon: TriangleAlert, tone: "text-danger" },
  UNKNOWN: { Icon: CircleHelp, tone: "text-muted" },
} as const;
const RUNNING: readonly string[] = ["REQUESTED", "IN_PROGRESS"];

export function CoexistenceStatus({ account }: { account: ChannelAccount }) {
  const t = useTranslations("channels.coexistenceStatus");
  const format = useFormatter();
  const syncs = [
    { key: "history", state: account.history_sync_state, progress: account.history_sync_progress },
    { key: "contacts", state: account.contacts_sync_state, progress: null },
  ] as const;
  const ends = account.sync_window_ends_at;
  const running = ends && syncs.some(({ state }) => RUNNING.includes(state));
  const left = account.status === "DISCONNECTED" || account.status_detail === "APP_DISCONNECTED";
  return (
    <>
      {left ? null : (
        <div role="note" className="border-border flex gap-2 rounded-lg border p-3 text-sm">
          <Smartphone aria-hidden className="text-muted mt-0.5 size-4 shrink-0" />
          <div className="flex min-w-0 flex-col gap-1">
            <p className="font-medium">{t("title")}</p>
            <ul className="flex list-disc flex-col gap-1 pl-5">
              {(["inactive", "offboard", "consent"] as const).map((key) => (
                <li key={key}>{t(key)}</li>
              ))}
            </ul>
          </div>
        </div>
      )}
      <ul aria-label={t("syncs")} className="flex flex-col gap-1 text-sm">
        {syncs.map(({ key, state, progress }) => {
          const code = Object.hasOwn(CoexistenceSyncStateEnum, state) ? state : "UNKNOWN";
          const received = key === "contacts" && (code === "IN_PROGRESS" || code === "COMPLETE");
          const { Icon, tone } = STATE[received ? "COMPLETE" : code];
          const percent = Number.isInteger(progress) && progress! >= 0 && progress! <= 100;
          return (
            <li key={key} className="flex items-start gap-2">
              <Icon aria-hidden className={cn("mt-0.5 size-4 shrink-0", tone)} />
              <span>
                <span className="font-medium">{t(key)}:</span>{" "}
                {received
                  ? t("contactsReceived")
                  : code === "IN_PROGRESS" && percent
                    ? t("state.IN_PROGRESS_PERCENT", { percent: progress! })
                    : t(`state.${code}`)}
              </span>
            </li>
          );
        })}
      </ul>
      {running ? (
        <p className="text-muted text-sm">
          {t("window", {
            date: format.dateTime(new Date(ends), {
              ...{ day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" },
            }),
          })}
        </p>
      ) : null}
    </>
  );
}
