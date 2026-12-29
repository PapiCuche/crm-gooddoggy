"use client";

import { useInfiniteQuery, useMutationState, useQuery } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowLeft,
  AudioLines,
  Check,
  CheckCheck,
  Clock,
  Ellipsis,
  RefreshCw,
  FileQuestionMark,
  FileText,
  ImageIcon,
  StickyNote,
  TriangleAlert,
  UserRound,
  Video,
  WifiOff,
} from "lucide-react";
import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";
import { type ReactNode, type Ref, useEffect, useLayoutEffect, useRef, useState } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import {
  ChannelDot,
  ChannelMark,
  ChannelSource,
  channelOf,
  useChannelName,
} from "@/components/channels/channel-identity";
import { useReads } from "@/components/inventory/cell-picker";
import { Button } from "@/components/ui/button";
import {
  conversationMessagesList,
  conversationsRetrieve,
  getConversationsRetrieveQueryKey,
} from "@/lib/api/client";
import {
  type Conversation,
  type ConversationDetail,
  type Message,
  type PaginatedMessageList,
  PhoneAlertEnum,
  ProviderErrorCodeEnum,
} from "@/lib/api/model";
import type { ApiError } from "@/lib/http";
import { cn } from "@/lib/utils";

import { useAiExclusion } from "./ai-exclusion";
import { Assignee, AssignmentActions } from "./assignment";
import {
  Composer,
  type Inserter,
  keepPending,
  messagesKey,
  pausedId,
  retriedId,
  useResumed,
  writableModes,
} from "./composer";
import { AI_USE, useCopilot } from "./copilot";
import { useHumanRequest } from "./human-request";
import { MediaFile } from "./media-file";
import { useComposing, useKeyboardHeight } from "./mobile";
import { Plain } from "./plain";

const WHEN = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" } as const;
const HOUR = { hour: "2-digit", minute: "2-digit" } as const;
// El día de un mensaje en la zona horaria de la aplicación (la de sus horas), no la del navegador.
const DAY = { year: "numeric", month: "2-digit", day: "2-digit" } as const;
const sideOf = (message: Message) =>
  message.message_type === "NOTE" || message.direction === "INTERNAL" ? "NOTE" : message.direction;
const MARKS: Record<string, ReactNode> = {
  QUEUED: <Clock aria-hidden />,
  SENDING: <Clock aria-hidden />,
  SENT: <Check aria-hidden />,
  DELIVERED: <CheckCheck aria-hidden />,
  READ: <CheckCheck aria-hidden className="text-success" />,
  FAILED: <TriangleAlert aria-hidden />,
};
// F7b-17: dos rótulos más que no son estados del servidor. `RETRYING`, un `QUEUED` que el canal ya
// devolvió (`dispatch_attempts` > 0, p. ej. por un límite de envío); `UNCONFIRMED`, un `FAILED` con
// `PROVIDER_UNKNOWN` (pudo haber salido): ninguno dice «No se pudo enviar».
const LABELS: Record<string, ReactNode> = {
  RETRYING: <RefreshCw aria-hidden />,
  UNCONFIRMED: <Clock aria-hidden />,
};
const END = 8; // px: a menos de esto del final, se lee lo último
const still = () =>
  typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
const PILL = 52; // px: el botón «N mensajes nuevos» (44) y su margen (8) tapan el pie de la región
// La última fila a la vista (y la siguiente) y su altura en la región: al releer no se mueve. Con
// `hidden`, a la vista por encima de esos px del pie (lo que asoma bajo el botón no se ha leído).
const lastSeen = (box: HTMLElement, hidden = 0) => {
  const view = box.getBoundingClientRect();
  const rows = [...box.querySelectorAll<HTMLElement>("li[data-id]")];
  const last = rows.findLastIndex((li) => li.getBoundingClientRect().top < view.bottom - hidden);
  return rows
    .slice(Math.max(last, 0), last + 2)
    .map((li) => ({ id: li.dataset.id!, top: li.getBoundingClientRect().top - view.top }));
};
// El ancla (UX-INBOX-06e): la fila de arriba a la vista (aunque asome), y de reserva la última y la
// siguiente. Como `overflow-anchor`: lo que crece dentro de la vista empuja hacia abajo, no saca por
// arriba lo que se lee; lo que crece encima se compensa; y si al releer sale la de arriba, la última.
const anchorOf = (box: HTMLElement) => {
  const view = box.getBoundingClientRect().top;
  const first = [...box.querySelectorAll<HTMLElement>("li[data-id]")].find(
    (li) => li.getBoundingClientRect().bottom > view,
  );
  const top = first
    ? [{ id: first.dataset.id!, top: first.getBoundingClientRect().top - view }]
    : [];
  return [...top, ...lastSeen(box)];
};
const SAY = 500; // ms: una ráfaga de llegadas se anuncia una vez, con la última cuenta
// Al final (o yendo a él) se sigue lo último; si no, la fila leída vuelve a su altura en la región.
// Solo cambia `scrollTop`, nunca un alto: el `ResizeObserver` que la llama no se realimenta.
const place = (box: HTMLElement, follow: boolean, anchor: ReturnType<typeof lastSeen>) => {
  if (follow) return void (box.scrollTop = box.scrollHeight);
  const view = box.getBoundingClientRect().top;
  const [row, was] = anchor
    .map(({ id, top }) => [box.querySelector(`li[data-id="${CSS.escape(id)}"]`), top] as const)
    .find(([found]) => found) ?? [null, 0];
  if (row) box.scrollTop += row.getBoundingClientRect().top - view - was;
};

// El chat de una conversación (F6-03): los mensajes de `GET …/conversations/{id}/messages/`
// (F6-02c), de más antiguo a más reciente. La API los da del más nuevo al más antiguo, 50 por
// página; «Cargar mensajes anteriores» pide la página siguiente y deja la vista donde estaba. Solo
// lectura, más el cuadro de redacción (F6-04c, `composer.tsx`); notas y asignar llegan en otros work
// items. Se monta con `key` = la conversación.
export function ChatPanel({
  conversation: row,
  customerOpen = false,
  headingRef,
  onBack,
  onCustomer,
  visible,
}: {
  conversation: Conversation;
  customerOpen?: boolean; // el panel del cliente está abierto (en ≥1536 px, junto al chat)
  headingRef: Ref<HTMLHeadingElement>;
  onBack: () => void;
  // abre el panel del cliente (el chat sigue montado); `null` lo cierra
  onCustomer: (contact: Conversation["contact"] | null) => void;
  visible: boolean; // el chat se oculta (no se desmonta) mientras se ve al cliente
}) {
  const t = useTranslations("inbox");
  const { organization, permissions, user } = useTenant();
  const slug = organization.slug;
  const { failed, retry } = useReads();
  // La fila de la lista es una instantánea: el encabezado se alimenta del detalle (`GET …/{id}/`),
  // y mientras llega, o si falla, se queda con la fila.
  const detail = useQuery<ConversationDetail, ApiError>({
    queryKey: getConversationsRetrieveQueryKey(slug, row.id),
    queryFn: ({ signal }) => conversationsRetrieve(slug, row.id, { signal }),
    gcTime: 0,
  });
  const conversation = detail.data ?? row;
  const modes = writableModes(permissions, conversation, user.id);
  // El copiloto solo inserta en «Responder»: sin `ai.use`, sin poder responder o cerrada, no se ofrece.
  // Excluida de la IA (F8-13), tampoco: ni «Sugerir» ni «Resumir» (el servidor ya lo rechaza).
  const usable =
    modes.reply &&
    conversation.status !== "CLOSED" &&
    permissions.some(({ code }) => code === AI_USE);
  const offered = usable && !conversation.ai_excluded_at;
  const inserter = useRef<Inserter | null>(null);
  const copilot = useCopilot({
    conversationId: conversation.id,
    onInsert: (text) => inserter.current?.(text),
  });
  const exclusion = useAiExclusion(conversation); // excluirla de la IA (F8-13b)
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null); // lo que se desplaza: su alto lo vigila un observador
  const height = useRef(0); // `scrollHeight` tras la última colocación
  const panel = useRef<HTMLDivElement>(null);
  const [composing, release, shut] = useComposing(panel); // UX-INBOX-03b: lo compacto, solo entonces
  useKeyboardHeight(panel, scroller, shut);
  const human = useHumanRequest(conversation, composing); // con `conversations.view`, como ver el chat
  const refresh = useRef<HTMLButtonElement>(null);
  const kept = useRef<{ rest: number; pages: number } | null>(null); // al pedir los anteriores
  const placed = useRef(false);
  const atBottom = useRef(false); // al ocultarse el chat, ¿se leía lo último?
  const toBottom = useRef(false); // acabo de enviar: el mensaje nuevo se ve
  const pinned = useRef(true); // ¿se lee lo último? Se sigue; si no, se cuenta lo ajeno tras `seen`
  const anchor = useRef<ReturnType<typeof anchorOf>>([]);
  const chase = useRef({ on: false, top: 0 }); // el botón va al final: lo que llegue mientras, también
  const [atEnd, setAtEnd] = useState(true);
  const [seen, setSeen] = useState<string | null>(null);
  // La región `status`: la cuenta anterior, si hay una subida por anunciar y lo que dice (0, nada).
  const [voice, setVoice] = useState({ last: 0, due: false, said: 0 });
  const key = messagesKey(slug, conversation.id);
  const resumed = useResumed(conversation.id);
  const list = useInfiniteQuery<PaginatedMessageList, ApiError>({
    queryKey: key,
    // La más reciente conserva la burbuja de un envío propio en curso (UX-INBOX-06c y 06h).
    queryFn: async ({ client, pageParam, signal }) => {
      const cursor = pageParam ? { cursor: pageParam as string } : undefined;
      const page = await conversationMessagesList(slug, conversation.id, cursor, { signal });
      return cursor ? page : keepPending(client, key, page, resumed());
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next ?? undefined,
    gcTime: 0,
  });
  // Cada página viene del más nuevo al más antiguo, y la primera es la más reciente.
  // Sin la lista aún (cargando, o en pausa sin conexión), lo propio aún en curso (UX-INBOX-06h).
  const rows = list.data
    ? list.data.pages.toReversed().flatMap((page) => page.results.toReversed())
    : resumed();
  const newest = rows.findLast(({ id }) => !id.startsWith("pending-"))?.id ?? null;
  const pages = list.data?.pages.length ?? 0;
  const after = rows.findIndex(({ id }) => id === seen);
  const unseen =
    atEnd || !seen
      ? 0
      : after < 0
        ? Infinity
        : rows.slice(after + 1).filter((message) => message.sender_user_id !== user.id).length;
  const tell = (count: number) =>
    count === Infinity ? t("chat.unseenMany") : t("chat.unseen", { count });
  // El lector oye la llegada, no cada paso al bajar leyendo («2», «1»). Cada cambio vacía la región
  // (quitar no se anuncia): una subida se oye aunque repita el número, y una ráfaga (o leer antes del
  // plazo) se dice una vez con la última cuenta. En 0, vacía y callada.
  if (voice.last !== unseen)
    setVoice({ last: unseen, due: unseen > 0 && (voice.due || unseen > voice.last), said: 0 });
  // Envíos en pausa sin conexión (TanStack los suelta al volver la red): su burbuja lo dice.
  const paused = useMutationState({ filters: { status: "pending" }, select: pausedId });
  const retried = useMutationState({ filters: { status: "pending" }, select: retriedId });
  const problem = failed(list, t("denied"));
  const stale = failed(detail, t("denied")); // el detalle no llegó: se sigue con lo que dio la lista

  useLayoutEffect(() => {
    const box = scroller.current;
    if (!box || list.isFetchingNextPage) return;
    if (kept.current && pages > kept.current.pages)
      box.scrollTop = box.scrollHeight - kept.current.rest;
    else {
      const follow = toBottom.current || pinned.current || chase.current.on || !placed.current;
      place(box, follow, anchor.current);
    }
    height.current = box.scrollHeight;
    toBottom.current = false;
    placed.current = placed.current || rows.length > 0;
    kept.current = null;
  }, [rows.length, newest, pages, list.isFetchingNextPage]);

  useEffect(() => {
    if (!voice.due) return;
    const say = () => setVoice((now) => ({ ...now, due: false, said: now.last }));
    const timer = setTimeout(say, SAY);
    return () => clearTimeout(timer);
  }, [voice.due, voice.last]);

  useLayoutEffect(() => {
    const box = scroller.current;
    if (visible && atBottom.current && box) box.scrollTop = box.scrollHeight;
  }, [visible]);

  // Un alto que cambia sin filas nuevas (el aviso de error, un adjunto que pasa a «Descargar», un
  // estado de entrega): con `overflow-anchor: none` nadie lo compensa. Lo ya colocado (mismo alto
  // que tras el efecto de arriba) no se vuelve a tocar.
  useEffect(() => {
    const [box, inner] = [scroller.current, content.current];
    if (!box || !inner || !window.ResizeObserver) return; // jsdom no lo trae
    const observer = new ResizeObserver(() => {
      if (box.scrollHeight === height.current) return;
      place(box, pinned.current || chase.current.on, anchor.current);
      height.current = box.scrollHeight;
      // Sin `scroll` (creció dentro de la vista) las filas de abajo cambiaron de altura: se vuelve a
      // medir. Oculto (`display: none`) todo mide 0: se guarda la de antes para cuando se vea.
      if (box.clientHeight) anchor.current = anchorOf(box);
    });
    observer.observe(inner);
    return () => observer.disconnect();
  }, []);
  const name = conversation.contact.display_name;
  const days = useDays();
  // UX-INBOX-07: separados por día (sobre el primero de cada uno, sin filas que no son mensajes) y
  // agrupados por remitente (los seguidos van juntos, sin repetir a la vista quién los envía).
  const log = rows.length ? (
    <ol aria-label={t("chat.label")} className="relative flex flex-col">
      {rows.map((message, i) => {
        const before = rows[i - 1];
        const day = !before || days.key(before.created_at) !== days.key(message.created_at);
        const grouped =
          !day &&
          !!before &&
          sideOf(before) === sideOf(message) &&
          sideOf(message) !== "NOTE" &&
          before.sender_type === message.sender_type;
        return (
          <Bubble
            key={message.id}
            message={message}
            day={day ? days.label(message.created_at) : undefined}
            grouped={grouped}
            paused={message.id.startsWith("pending-") && paused.includes(message.client_message_id)}
            retried={retried.includes(message.client_message_id)}
            conversationId={conversation.id}
            platform={conversation.channel.platform}
          />
        );
      })}
    </ol>
  ) : null;
  let body;
  if (!list.data && problem) {
    body = (
      <div className="flex flex-col items-start gap-3">
        <p role="alert" className="text-danger">
          {problem}
        </p>
        {retry(list)}
      </div>
    );
  } else if (!list.data) {
    body = (
      <p role="status" className="text-muted">
        {t("chat.loading")}
      </p>
    );
  } else if (!log) {
    body = <p className="text-muted">{t("chat.empty")}</p>;
  }

  return (
    // Alto: en 390 px la pantalla pierde el título de la página (queda solo para lectores) y el panel
    // ocupa lo visible (`--keyboard-vh` en iOS) menos barra y relleno (8rem), con mínimo que deja
    // sitio a las tres zonas; el encabezado y el cuadro no se comprimen y los mensajes (`min-h-0`)
    // absorben el sobrante y se desplazan. En escritorio, todo el alto del panel derecho (UX-INBOX-07).
    <div
      ref={panel}
      data-composing={composing || undefined}
      className="group border-border bg-surface flex h-[calc(var(--keyboard-vh,100dvh)-8rem)] min-h-min flex-col rounded-lg border max-sm:data-composing:relative max-sm:data-composing:z-10 max-sm:data-composing:-mx-(--shell-gutter) max-sm:data-composing:-mt-[calc(var(--shell-bar)+var(--shell-pad))] max-sm:data-composing:-mb-(--shell-pad) max-sm:data-composing:h-[var(--keyboard-vh,100dvh)] max-sm:data-composing:rounded-none max-sm:data-composing:border-0 lg:h-full"
    >
      <header className="border-border relative flex shrink-0 flex-col gap-1 border-b p-2 lg:px-4 lg:py-2">
        {/* Una sola fila que se parte en líneas. El DOM va en el orden de tabulación que se ve
            (volver, nombre, actualizar, ficha) y `order` coloca cada pieza: en 320 px volver, nombre,
            actualizar y ficha (iconos) y debajo número, canal, estado y asignación; en escritorio
            (UX-INBOX-07) iniciales, nombre y acciones en una línea, y debajo, discretos, número,
            canal, estado y asignación con sus «Acciones». */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <Button
            variant="ghost"
            className="border-border order-1 size-11 border px-0 lg:hidden"
            onClick={onBack}
          >
            <ArrowLeft aria-hidden />
            <span className="sr-only">{t("back")}</span>
          </Button>
          <Initials name={name} platform={conversation.channel.platform} />
          <div className="order-2 min-w-0 flex-1 max-sm:min-w-14">
            <h2
              ref={headingRef}
              tabIndex={-1}
              className="line-clamp-1 text-base font-semibold wrap-anywhere focus-visible:outline-none max-sm:group-data-composing:leading-tight lg:line-clamp-2"
            >
              {name === null ? t("contactUnavailable") : <Plain>{name}</Plain>}
            </h2>
            {composing ? (
              <p className="hidden text-xs max-sm:flex">
                <ChannelMark platform={conversation.channel.platform} />
              </p>
            ) : null}
          </div>
          <Button
            variant="ghost"
            className="border-border order-4 hidden size-11 border px-0 max-sm:group-data-composing:inline-flex"
            onClick={() => (release(), refresh.current?.focus())}
          >
            <Ellipsis aria-hidden />
            <span className="sr-only">{t("chat.more")}</span>
          </Button>
          <Button
            ref={refresh}
            variant="ghost"
            className="border-border order-3 border max-lg:size-11 max-lg:px-0 max-sm:group-data-composing:hidden lg:order-2 lg:size-9 lg:px-0"
            title={t("chat.refresh")}
            aria-disabled={list.isFetching}
            onClick={() => {
              if (list.isFetching) return;
              void list.refetch();
              void detail.refetch();
            }}
          >
            <RefreshCw aria-hidden />
            <span className="sr-only">{t("chat.refresh")}</span>
          </Button>
          {human.button}
          {exclusion.button}
          {name === null ? null : (
            <Button
              id="customer-toggle"
              variant="ghost"
              className="text-foreground border-border order-4 text-xs font-medium max-sm:size-11 max-sm:border max-sm:px-0 max-sm:group-data-composing:hidden sm:h-auto sm:px-0 sm:text-sm sm:max-lg:min-h-11 sm:max-lg:underline sm:max-lg:underline-offset-4 lg:order-2 lg:h-9 lg:border lg:px-3"
              // Bajo 1536 px, al abrirse el panel este botón se oculta con el chat; junto al chat, lo cierra.
              aria-expanded={customerOpen}
              aria-controls="customer-panel"
              onClick={() => {
                if (customerOpen) return onCustomer(null);
                const box = scroller.current;
                // Oculto (`display: none`) el chat puede perder su posición: si se leía lo último, se vuelve a ello.
                atBottom.current = !box || box.scrollHeight - box.scrollTop - box.clientHeight < 8;
                onCustomer(conversation.contact);
              }}
            >
              <UserRound aria-hidden className="size-4 sm:max-lg:hidden" />
              <span className="max-sm:sr-only">{t("customer.open")}</span>
            </Button>
          )}
          {/* En escritorio la segunda línea empieza aquí (el nombre crece y no la empuja). */}
          <span aria-hidden className="order-5 hidden h-0 basis-full lg:block" />
          <p className="text-muted order-5 flex basis-full flex-wrap items-center gap-x-2 text-xs max-sm:group-data-composing:hidden lg:basis-auto">
            <span className="font-mono">{conversation.number}</span>
            <ChannelSource
              platform={conversation.channel.platform}
              account={conversation.channel.name}
            />
            <span>{t(`status.${conversation.status}`)}</span>
          </p>
          {/* La asignación, tras el número: en 390 px su propia fila; en escritorio, en la misma. El
              DOM sigue el orden que se ve (el foco no salta hacia atrás desde los avisos de abajo). */}
          <div className="order-5 min-w-0 basis-full lg:flex-1 lg:basis-auto">
            {detail.data ? (
              <AssignmentActions detail={detail.data} />
            ) : (
              <p className="text-sm font-medium max-sm:group-data-composing:hidden lg:text-xs">
                <Assignee who={conversation} />
              </p>
            )}
          </div>
          {/* F7-13j2: la conversación del historial (coexistencia), si quien consulta también la ve. */}
          {detail.data?.history_conversation_id ? (
            <p className="order-5 basis-full text-xs max-sm:group-data-composing:hidden">
              <Link
                href={`/o/${slug}/inbox?c=${detail.data.history_conversation_id}`}
                prefetch={false}
                className="inline-flex min-h-11 items-center underline underline-offset-4 lg:min-h-0"
              >
                {t("chat.history")}
              </Link>
            </p>
          ) : null}
          {name === null ? (
            <p className="text-muted order-5 basis-full text-xs max-sm:group-data-composing:hidden">
              {t("noAccessContact")}
            </p>
          ) : null}
          {human.state}
          {exclusion.state}
        </div>
        {exclusion.dialog}
        {stale ? (
          <p role="alert" className="text-danger text-sm">
            {stale}
          </p>
        ) : null}
      </header>
      {/* El aviso de «N mensajes nuevos» va antes que la región en el DOM, por encima de su pie: con
          teclado se llega a él sin pasar por cada «Guardar» o «Reintentar» del chat. */}
      <div className="relative flex min-h-0 flex-1 flex-col">
        <div className="pointer-events-none absolute inset-x-0 bottom-2 z-10 flex justify-center">
          <p role="status" className="sr-only">
            {voice.said ? tell(voice.said) : null}
          </p>
          {unseen > 0 ? (
            <Button
              variant="primary"
              className="pointer-events-auto h-11 rounded-full px-4 shadow-md transition-[opacity,translate,scale] duration-200 starting:translate-y-2 starting:opacity-0 motion-reduce:starting:translate-y-0"
              onClick={() => {
                const box = scroller.current;
                if (!box) return;
                chase.current.on = true;
                // De lejos, un salto hasta dos pantallas del final y el resto suave (corto, no segundos).
                if (!still())
                  box.scrollTop = Math.max(box.scrollTop, box.scrollHeight - 2 * box.clientHeight);
                box.scrollTo({ top: box.scrollHeight, behavior: still() ? "auto" : "smooth" });
                box.focus({ preventScroll: true }); // el botón se va: el foco no se pierde
              }}
            >
              <ArrowDown aria-hidden />
              {tell(unseen)}
            </Button>
          ) : null}
        </div>
        {/* Una región que se desplaza debe poder enfocarse para recorrerla con el teclado. Con el
            botón a la vista, un control enfocado no queda debajo de él (`scroll-padding`). */}
        <div
          ref={scroller}
          role="region"
          tabIndex={0}
          aria-label={t("chat.scroll")}
          className={cn(
            "bg-background flex min-h-0 flex-1 flex-col overflow-y-auto p-3 contain-size [overflow-anchor:none] lg:px-6",
            unseen > 0 && "scroll-pb-16",
          )}
          onWheel={() => void (chase.current.on = false)} // quien lee toma el control: no se persigue
          onTouchStart={() => void (chase.current.on = false)}
          onPointerDown={() => void (chase.current.on = false)} // la barra
          onScroll={({ currentTarget: box }) => {
            // `seen`, al dejar el final (seguir lo nuevo no siempre da `scroll`) y luego hasta la
            // última fila a la vista (sin la burbuja pendiente): solo cuenta lo que queda debajo.
            const was = pinned.current;
            pinned.current = box.scrollHeight - box.scrollTop - box.clientHeight < END;
            if (pinned.current || box.scrollTop < chase.current.top) chase.current.on = false;
            chase.current.top = box.scrollTop;
            anchor.current = anchorOf(box);
            const read = lastSeen(box, PILL)[0]?.id;
            const shown = rows.findIndex(({ id }) => id === read);
            const upto = rows.findLastIndex(
              (row, i) => i <= shown && !row.id.startsWith("pending-"),
            );
            setAtEnd(pinned.current);
            if (was) setSeen(newest);
            else if (upto > after) setSeen(rows[upto]!.id);
          }}
        >
          <div ref={content} className="flex flex-col gap-3">
            {list.hasNextPage ? (
              <Button
                variant="ghost"
                className="border-border min-h-11 self-center border lg:min-h-9"
                aria-disabled={list.isFetchingNextPage}
                onClick={() => {
                  if (list.isFetchingNextPage) return;
                  const box = scroller.current;
                  kept.current = box && { rest: box.scrollHeight - box.scrollTop, pages };
                  void list.fetchNextPage();
                }}
              >
                {list.isFetchingNextPage ? t("loadingMore") : t("chat.older")}
              </Button>
            ) : null}
            {list.data && problem ? (
              <p role="alert" className="text-danger text-sm">
                {problem}
              </p>
            ) : null}
            {body}
            {log}
          </div>
        </div>
      </div>
      {offered ? copilot.panel : null}
      {usable && !offered ? (
        <p role="note" className="border-border text-muted border-t px-3 py-2 text-sm">
          {t("copilot.excluded")}
        </p>
      ) : null}
      {/* El redactor va el último del panel: `useComposing` lo reconoce así (nada después). */}
      {modes.reply || modes.note ? (
        <Composer
          inserter={inserter}
          tools={
            offered ? (
              <>
                {copilot.summarizer}
                {copilot.trigger}
              </>
            ) : null
          }
          conversation={conversation}
          modes={modes}
          onQueued={() => (toBottom.current = true)}
          uncompact={release}
        />
      ) : (
        <p className="border-border text-muted border-t p-3 text-sm">{t("composer.cannot")}</p>
      )}
    </div>
  );
}

const CODES: readonly string[] = Object.values(ProviderErrorCodeEnum);
const PHONE_ALERTS = Object.values(PhoneAlertEnum);
const META_ERROR = /^[0-9]{1,10}(\/[0-9]{1,10})?$/; // como `messages_error_detail_ck`
// `delivery_status` es un texto libre en el servidor: solo un estado conocido llega a `t()` y a
// `MARKS` (`t.has` dice que sí de claves del prototipo como `constructor`).
const STATES: readonly string[] = Object.keys(MARKS);
// Un medio (F7-09a2b): su clase con un icono y un rótulo fijos, y debajo su archivo (`MediaFile`,
// F7-09a3; el saliente, MEDIA-05). Un documento sale (F7-09b3) y, solo PDF, entra (MEDIA-03).
// `Object.hasOwn`: ni `constructor` ni otra clave del prototipo.
const MEDIA: Record<string, ReactNode> = {
  IMAGE: <ImageIcon aria-hidden className="size-3.5" />,
  AUDIO: <AudioLines aria-hidden className="size-3.5" />,
  VIDEO: <Video aria-hidden className="size-3.5" />,
  DOCUMENT: <FileText aria-hidden className="size-3.5" />,
};

// Las iniciales del cliente (sin nombre, su icono) con el punto de su red (UX-INBOX-01): decorativo,
// el nombre y la red ya se dicen en texto. Desde 640 px: en 320 px la fila no tiene sitio.
function Initials({ name, platform }: { name: string | null; platform: string }) {
  const letters = (name ?? "")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((word) => Array.from(word)[0] ?? "")
    .join("")
    .toLocaleUpperCase();
  return (
    <span
      aria-hidden
      className="bg-background border-border relative order-2 grid size-10 shrink-0 place-items-center rounded-full border text-sm font-semibold max-sm:hidden"
    >
      {letters || <UserRound className="text-muted size-5" />}
      <ChannelDot
        platform={platform}
        className="ring-surface absolute -right-0.5 -bottom-0.5 size-3 ring-2"
      />
    </span>
  );
}

// El día de cada mensaje (separa el chat y corta los grupos) y su rótulo: «Hoy», «Ayer» o la
// fecha, con el año si no es el actual.
function useDays() {
  const t = useTranslations("inbox.chat");
  const format = useFormatter();
  const key = (at: string | number) => format.dateTime(new Date(at), DAY);
  const label = (at: string) => {
    const [day, now] = [key(at), Date.now()];
    if (day === key(now)) return t("today");
    if (day === key(now - 86_400_000)) return t("yesterday");
    const year = (when: string | number) => format.dateTime(new Date(when), { year: "numeric" });
    const other = year(at) !== year(now);
    return format.dateTime(new Date(at), {
      day: "numeric",
      month: "long",
      ...(other ? { year: "numeric" } : {}),
    });
  };
  return { key, label };
}

function Bubble({
  message,
  day,
  grouped,
  paused,
  retried,
  conversationId,
  platform,
}: {
  message: Message;
  day?: string; // el primero de su día: el día va encima (`chat-day`, globals.css)
  grouped: boolean; // sigue a otro del mismo remitente: va pegado y sin repetir quién lo envía
  paused: boolean; // un envío propio sin conexión: sale al volver la red
  retried: boolean; // y repite un intento que ya salió: el anterior pudo llegar (#1204)
  conversationId: string;
  platform: string;
}) {
  const t = useTranslations("inbox");
  const format = useFormatter();
  const network = useChannelName();
  // Una nota interna es otra cosa que un mensaje al cliente: va aparte, rotulada y nunca como uno.
  const note = message.message_type === "NOTE" || message.direction === "INTERNAL";
  // Un medio o un entrante que el canal aún no entiende: su propio marcador con el texto fijo. El
  // cuerpo, si llega, es una frase fija del servidor («Imagen recibida»), nunca el contenido. Un
  // tipo que esta pantalla no conoce es «no soportado», nunca un texto.
  const type = message.message_type;
  // F7-13h: lo eliminado en el teléfono es solo una frase fija de esta pantalla: ni su cuerpo ni
  // su medio. Lo editado allí lo dice junto a la hora.
  const revoked = Boolean(message.revoked_at);
  const media = !note && !revoked && Object.hasOwn(MEDIA, type) ? type : null;
  const unsupported = !note && !media && !revoked && type !== "TEXT";
  // MEDIA-04b: en Instagram y Messenger el texto del cliente manda y su adjunto queda unido al
  // mensaje: se ve debajo del texto, con las mismas reglas que el de un medio recibido.
  const joined = type === "TEXT" && message.direction === "INBOUND" && !revoked;
  const outbound = message.direction === "OUTBOUND";
  // MEDIA-05: lo enviado desde el CRM lleva su archivo (ruta del mensaje); un eco del teléfono, su
  // adjunto (ruta de los adjuntos), como todo lo recibido.
  const sent = outbound && message.origin === "CRM";
  // F7-13g: lo enviado desde el teléfono a un cliente bloqueado o de baja; un valor desconocido, nada.
  const alert = PHONE_ALERTS.find((known) => known === message.phone_alert);
  // El cuerpo de un medio saliente es el pie de foto de quien lo envió (un texto suyo) o, sin él, la
  // misma etiqueta que el rótulo, que no se repite. El de un entrante es una frase fija.
  const label = media && t(`media.${message.attachment?.kind === "STICKER" ? "STICKER" : media}`);
  const fixed = unsupported || (media && !outbound);
  const state = outbound && message.delivery_status ? message.delivery_status : null;
  // El motivo de un fallo sale de una tabla de textos por código cerrado; un código que la tabla
  // no conoce (o ninguno) no muestra nada más que «No se pudo enviar»: nunca el valor crudo.
  const code = message.provider_error_code;
  // `t.has` también dice que sí de `constructor` o `toString` (claves del prototipo): se exige
  // además que el código sea uno del conjunto cerrado del contrato.
  const reason =
    state === "FAILED" && code && CODES.includes(code) && t.has(`failure.${code}`) ? code : null;
  // «Puede que sí se haya enviado» no es un fallo seguro: tono neutro, no el rojo de un error.
  const unsure = reason === "PROVIDER_UNKNOWN";
  // Los textos de `failure` que nombran WhatsApp tienen su versión para Instagram y Messenger
  // (`failureSocial`, F7b-06f), con la red de la conversación; las demás plataformas, los de siempre.
  // La red la nombra el mapa cerrado de `channel-identity` (`social`); nada sale del servidor.
  // F7b-19: un rechazo pasajero tardío (F7b-18) no se reintentó (`dispatch_attempts` = 0): sin «tras
  // varios intentos». Sin el campo (la API anterior), el texto de siempre.
  const why = !reason
    ? null
    : reason === "RETRIES_EXHAUSTED" && message.dispatch_attempts === 0
      ? t("failureOnce")
      : channelOf(platform).social && t.has(`failureSocial.${reason}`)
        ? t(`failureSocial.${reason}`, { network: network(platform) })
        : t(`failure.${reason}`);
  // El error de Meta en números (F7b-13), junto al motivo: solo con la forma `código[/subcódigo]`,
  // y una pista corta si es uno conocido. Nunca otro texto del servidor.
  const raw = message.provider_error_detail;
  const detail = state === "FAILED" && raw && META_ERROR.test(raw) ? raw : null;
  // Sin pista para `código/subcódigo` (p. ej. `10/2018065`), la del código solo (`10`), F7b-17. Solo
  // en un rechazo genérico: con otro motivo el subcódigo ya dijo otra cosa (`10/2018278` es la
  // ventana cerrada, `200/2534041` los mensajes apagados) y la pista del código lo contradiría.
  const bare = reason === "PROVIDER_REJECTED" ? detail?.split("/")[0] : null;
  const known = [detail, bare].find((key) => key && t.has(`failureMeta.${key}`));
  const hint = known ? t(`failureMeta.${known}`) : null;
  const meta = !detail
    ? null
    : hint
      ? t("failureCodeHint", { code: detail, hint })
      : t("failureCode", { code: detail });
  const retrying = state === "QUEUED" && message.dispatch_attempts > 0;
  const shown = retrying ? "RETRYING" : unsure ? "UNCONFIRMED" : state;
  return (
    <li
      data-id={message.id}
      data-day={day}
      className={cn(
        // UX-INBOX-07: a lo sumo ~¾ del panel, los del cliente a la izquierda y los propios a la
        // derecha; el primero de cada grupo, con la esquina hacia quien lo envía.
        "flex max-w-[85%] flex-col gap-1 rounded-[10px] border px-3 py-2 leading-snug sm:max-w-[75%] xl:max-w-[65%]",
        day ? "chat-day" : grouped ? "mt-0.5" : "mt-3",
        outbound && "bg-accent text-accent-foreground border-foreground/10 self-end",
        outbound && !grouped && !note && "rounded-tr-[3px]",
        message.direction === "INBOUND" && "bg-surface border-border self-start",
        message.direction === "INBOUND" && !grouped && "rounded-tl-[3px]",
        fixed && "bg-surface-raised",
        note &&
          "bg-surface-raised border-foreground/40 w-full max-w-full self-stretch border-dashed sm:max-w-full xl:max-w-full",
      )}
    >
      {note ? (
        <p className="flex items-center gap-1.5 text-xs font-semibold uppercase">
          <StickyNote aria-hidden className="size-3.5" />
          {t("note")}
        </p>
      ) : null}
      {unsupported ? (
        <p className="text-muted flex items-center gap-1.5 text-xs font-semibold uppercase">
          <FileQuestionMark aria-hidden className="size-3.5" />
          {t("unsupported")}
        </p>
      ) : null}
      {media ? (
        <p className="text-muted flex items-center gap-1.5 text-xs font-semibold uppercase">
          {MEDIA[media]}
          {label}
        </p>
      ) : null}
      {revoked ? (
        <p className="text-muted text-sm italic">{t("revoked")}</p>
      ) : message.body === null ? (
        unsupported || media ? null : (
          <p className="text-muted text-sm italic">{t("bodyHidden")}</p>
        )
      ) : outbound && media && message.body === label ? null : (
        <p className={fixed ? "text-muted text-sm italic" : undefined}>
          <Plain>{message.body}</Plain>
        </p>
      )}
      {/* Sin `contacts.view` (cuerpo `null`) el contenido no se ve: tampoco el estado del archivo.
          MEDIA-05: lo enviado, solo si se sirve (sus textos de espera hablan de lo recibido) o si
          se eliminó por antigüedad (MEDIA-10). */}
      {(media || joined) &&
      message.attachment &&
      message.body !== null &&
      (!sent || message.attachment.available || message.attachment.status === "PURGED") ? (
        <MediaFile conversationId={conversationId} attachment={message.attachment} sent={sent} />
      ) : null}
      <p className="flex flex-wrap items-center justify-end gap-x-2 text-xs opacity-80">
        <span className={grouped ? "sr-only" : "mr-auto"}>
          {t.has(`sender.${message.sender_type}`) ? t(`sender.${message.sender_type}`) : null}
        </span>
        {/* La hora a la vista (el día va en su separador); el lector oye el día y la hora. */}
        <time dateTime={message.created_at}>
          <span aria-hidden>{format.dateTime(new Date(message.created_at), HOUR)}</span>
          <span className="sr-only">{format.dateTime(new Date(message.created_at), WHEN)}</span>
        </time>
        {message.edited_at && !revoked ? <span>{t("edited")}</span> : null}
        {paused ? (
          <span className="inline-flex items-center gap-1 [&_svg]:size-3.5">
            <WifiOff aria-hidden />
            {t(note ? "pausedNote" : "paused", { retry: String(retried) })}
          </span>
        ) : shown && state && STATES.includes(state) && t.has(`delivery.${shown}`) ? (
          <span
            className={cn(
              "inline-flex items-center gap-1 [&_svg]:size-3.5",
              shown === "FAILED" && "text-danger font-semibold",
            )}
          >
            {LABELS[shown] ?? MARKS[state]}
            {t(`delivery.${shown}`)}
          </span>
        ) : null}
      </p>
      {alert ? (
        <p className="text-danger flex items-center gap-1.5 text-xs font-semibold">
          <TriangleAlert aria-hidden className="size-3.5" />
          {t(`phoneAlert.${alert}`)}
        </p>
      ) : null}
      {why || meta ? (
        <p className={cn("text-xs", unsure ? "text-foreground" : "text-danger")}>
          {[why, meta].filter(Boolean).join(" ")}
        </p>
      ) : null}
    </li>
  );
}
