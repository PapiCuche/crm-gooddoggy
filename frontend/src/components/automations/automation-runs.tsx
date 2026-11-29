"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { useFormatter, useTranslations } from "next-intl";
import { useId, useState } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { useMembers } from "@/components/inbox/members";
import { Button } from "@/components/ui/button";
import { automationsRunsList, getAutomationsRunsListQueryKey } from "@/lib/api/client";
import type { AutomationRule, PaginatedAutomationRunList } from "@/lib/api/model";
import { apiErrorKey } from "@/lib/api-errors";
import type { ApiError } from "@/lib/http";
import { text } from "@/lib/message-text";

import messages from "../../../messages/es-PE.json";

export const WHEN = { dateStyle: "medium", timeStyle: "short" } as const;
const { history: HISTORY, rules: RULES } = messages.automations;
const OUTLINE = "border-border min-h-11 self-start border sm:min-h-9";

// El historial (F11-07b, #1220), lo más reciente primero, por páginas de cursor. La lista y los
// resúmenes comparten la caché; es una foto al abrir la pantalla (no relee al volver a la pestaña
// ni al reconectar) que «Cargar más» amplía.
function useRuns() {
  const { organization, permissions } = useTenant();
  const slug = organization.slug;
  const runs = useInfiniteQuery<PaginatedAutomationRunList, ApiError>({
    queryKey: [...getAutomationsRunsListQueryKey(slug), "pages"],
    queryFn: ({ pageParam, signal }) =>
      automationsRunsList(
        slug,
        { limit: 25, ...(pageParam ? { cursor: pageParam as string } : {}) },
        { signal },
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next ?? undefined,
    enabled: permissions.some((grant) => grant.code === "automations.view"),
    ...{ gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false },
  });
  return [runs, runs.data?.pages.flatMap((page) => page.results) ?? []] as const;
}

// Quién recibe, con cuántas tareas: el nombre solo con `users.view` (sin él, `useMembers` ni
// pregunta); si no, `null` y quien lo muestra usa una etiqueta neutra o el conteo.
function usePeople() {
  const { name } = useMembers();
  return (ids: string[]) => {
    const counts = new Map<string, number>();
    for (const one of ids) counts.set(one, (counts.get(one) ?? 0) + 1);
    return [...counts].map(([id, count]) => ({ id, count, name: name(id) }));
  };
}

// Cada ejecución: regla, paso, cuándo, el número del sujeto (o «sin acceso», ADR-049), modo,
// estado y su código, y las tareas creadas o, en SIMULATE, las que habría creado.
export function RunHistory() {
  const t = useTranslations("automations.history");
  const errors = useTranslations("errors");
  const format = useFormatter();
  const [runs, rows] = useRuns();
  const people = usePeople();
  const id = useId();
  const failed = runs.isError && runs.error.status !== 401 && (
    <p role="alert" className="text-danger text-sm">
      {errors(`api.${apiErrorKey(runs.error)}`)}
    </p>
  );

  let body;
  if (!runs.data) {
    body = failed ? (
      <div className="flex flex-col gap-3">
        {failed}
        <Button variant="ghost" className={OUTLINE} onClick={() => void runs.refetch()}>
          {errors("retry")}
        </Button>
      </div>
    ) : (
      <p role="status" className="text-muted text-sm">
        {t("loading")}
      </p>
    );
  } else if (rows.length === 0) {
    body = <p className="text-muted text-sm">{t("empty")}</p>;
  } else {
    body = (
      <ul aria-labelledby={id} className="flex flex-col gap-2">
        {rows.map((run) => {
          const { subject } = run;
          const who = people(run.recipients);
          const named = who.every((one) => one.name);
          const kind = text(HISTORY.subject, subject.type);
          return (
            <li
              key={run.id}
              className="border-border bg-surface grid gap-x-4 gap-y-1 rounded-lg border p-3 text-sm sm:grid-cols-[minmax(0,1fr)_auto]"
            >
              <p className="font-medium wrap-anywhere">
                {text(RULES, `${run.rule_key}.name`) ?? run.rule_key} ·{" "}
                {text(HISTORY.step, String(run.step)) ?? run.step}
              </p>
              <time dateTime={run.created_at} className="text-muted sm:text-right">
                {format.dateTime(new Date(run.created_at), WHEN)}
              </time>
              <p className="wrap-anywhere">
                {!subject.visible || !subject.number
                  ? t("noAccess")
                  : kind
                    ? t(`subject.${subject.type}`, { number: subject.number })
                    : subject.number}
              </p>
              <p className="sm:text-right">
                <span className="font-mono">{run.mode}</span> ·{" "}
                {text(HISTORY.status, run.status) ?? run.status}
                {run.reason ? ` · ${text(HISTORY.reason, run.reason) ?? run.reason}` : null}
              </p>
              <p className="text-muted wrap-anywhere sm:col-span-2">
                {run.mode === "SIMULATE"
                  ? t("would", { count: run.recipients.length })
                  : t("tasks", { count: run.task_ids.length })}
                {who.length
                  ? ` · ${t("for", { people: named ? who.map((one) => one.name).join(", ") : t("people", { count: who.length }) })}`
                  : null}
              </p>
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <h2 id={id} className="text-lg font-medium">
        {t("title")}
      </h2>
      {body}
      {runs.data ? failed : null}
      {runs.hasNextPage ? (
        <Button
          variant="ghost"
          className={OUTLINE}
          aria-disabled={runs.isFetchingNextPage}
          onClick={() => void runs.fetchNextPage({ cancelRefetch: false })} // una sola a la vez
        >
          {runs.isFetchingNextPage ? t("loadingMore") : t("more")}
        </Button>
      ) : null}
    </section>
  );
}

// En SIMULATE (ADR-049 E2): cuántas tareas habría creado y para quién desde que entró, contado
// solo sobre las ejecuciones ya cargadas. Suma los `recipients` de todas: el barrido pasa las
// `DONE` a `CLOSED` y les deja los suyos, y las `SKIPPED`, `FAILED` o `DEAD` no tienen ninguno.
// Dice siempre sobre cuántas y desde cuándo: si quedan páginas más nuevas que `simulate_since`
// sin cargar más allá, el cálculo empieza en la más antigua cargada. Lo mismo si entró hace más de
// `KEPT_DAYS`: la purga del historial (F11-10) ya pudo borrar las cerradas de antes.
const KEPT_DAYS = 180;
export function SimulateSummary({ rule }: { rule: AutomationRule }) {
  const t = useTranslations("automations.summary");
  const format = useFormatter();
  const [runs, rows] = useRuns();
  const people = usePeople();
  const [now] = useState(() => Date.now()); // la hora al abrir la pantalla
  const since = rule.mode === "SIMULATE" ? rule.simulate_since : null;
  if (!since || !runs.data) return null;
  const start = Date.parse(since);
  const mine = rows.filter(
    (run) =>
      run.rule_key === rule.key && run.mode === "SIMULATE" && Date.parse(run.created_at) >= start,
  );
  const oldest = rows.at(-1)?.created_at;
  const purged = start < now - KEPT_DAYS * 86_400_000;
  const partial = (runs.hasNextPage || purged) && !!oldest && Date.parse(oldest) > start;
  const who = people(mine.flatMap((run) => run.recipients));
  const total = who.reduce((sum, one) => sum + one.count, 0);
  return (
    <div className="border-border flex flex-col gap-1.5 rounded-lg border p-3 text-sm">
      <h3 className="font-medium">{t("title")}</h3>
      <p>{t("tasks", { count: total })}</p>
      {who.length ? (
        <ul className="flex flex-col gap-0.5">
          {who.map((one, index) => (
            <li key={one.id}>
              {one.name ?? t("someone", { n: index + 1 })}: {t("count", { count: one.count })}
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-muted">
        {t("coverage", {
          runs: mine.length,
          at: format.dateTime(new Date(partial && oldest ? oldest : since), WHEN),
        })}
        {partial ? ` ${t("partial")}` : null}
      </p>
    </div>
  );
}
