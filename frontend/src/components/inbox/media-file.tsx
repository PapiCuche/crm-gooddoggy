"use client";

import { useMutation } from "@tanstack/react-query";
import {
  Download,
  FileX,
  Hourglass,
  ShieldAlert,
  ShieldEllipsis,
  TriangleAlert,
  X,
} from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import {
  type ReactNode,
  type SyntheticEvent,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { AUDIO_TYPES, MediaAudio } from "@/components/inbox/media-audio";
import { useMediaOrigin } from "@/components/inbox/media-origin";
import { MediaVideo, VIDEO_TYPES } from "@/components/inbox/media-video";
import { Button } from "@/components/ui/button";
import { conversationAttachmentUrl, conversationMessageFileUrl } from "@/lib/api/client";
import type { ConversationAttachmentUrlParams, MessageAttachment } from "@/lib/api/model";
import type { ApiError } from "@/lib/http";

// El archivo de un medio entrante (F7-09a3). Solo se pide la URL firmada al pulsar «Descargar» y solo
// si la API dice `available` (DONE, entrante, antivirus CLEAN, tipo del mapa y contacto visible); si
// no, la burbuja lo explica, también un antivirus INFECTED o ERROR (F7-15), que nunca se abren. La URL
// nunca se guarda (ni en el estado ni en la caché de TanStack: la mutación no devuelve nada) ni va a
// un `src`: el almacén la sirve siempre como `attachment` y se abre una vez, con un enlace temporal, en
// otra pestaña: si el almacén responde un error (firma caducada, objeto borrado, 5xx) sin
// `attachment`, el CRM y el borrador no se pierden.
// MEDIA-01 (D-MEDIA-04): una imagen o un sticker JPEG, PNG o WebP se pinta en la burbuja solo si la
// CSP admite el almacén (`useMediaOrigin`); si no, sigue «Descargar».
// MEDIA-02: igual un audio Ogg, M4A, MP3 o AAC se escucha en la burbuja (`MediaAudio`); AMR, no.
// MEDIA-03: un PDF del cliente nunca se muestra en la burbuja: solo «Descargar» (siempre adjunto).
// MEDIA-09: un video MP4 se reproduce en la burbuja (`MediaVideo`) solo si la API dice `inline`
// (`MEDIA_INLINE_VIDEO` en el backend, apagado por omisión); 3GP, solo «Descargar».
// MEDIA-05: lo que envió el equipo (`sent`, por la dirección del mensaje que pasa la burbuja) usa su
// propia ruta con el id del mensaje; nunca la de los adjuntos. Su imagen, igual; su PDF, «Abrir».
const INLINE_KINDS = new Set(["IMAGE", "STICKER"]);
const INLINE_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
// Por montaje: la URL y una sola más tras un error de carga (firma caducada). Un adjunto que cae a
// «Descargar» ya no se vuelve a pedir en línea en esta vista de la página: un 403 o un 404 del
// almacén nunca repite peticiones a la API.
const URLS_PER_MOUNT = 2;
const GAVE_UP = new Set<string>();
const STATES: Record<string, { icon: ReactNode; text: string }> = {
  PENDING: { icon: <Hourglass aria-hidden />, text: "receiving" },
  DOWNLOADING: { icon: <Hourglass aria-hidden />, text: "receiving" },
  DONE: { icon: <ShieldEllipsis aria-hidden />, text: "waiting" },
  FAILED: { icon: <TriangleAlert aria-hidden />, text: "failed" },
  EXPIRED: { icon: <TriangleAlert aria-hidden />, text: "expired" },
  // MEDIA-10: eliminado por antigüedad (ADR-054 §8); nunca se pide la URL ni se ofrece descargar.
  PURGED: { icon: <FileX aria-hidden />, text: "purged" },
};
const UNKNOWN = { icon: <TriangleAlert aria-hidden />, text: "unknown" };
// F7-15: el veredicto del antivirus de un archivo DONE que no se ofrece (PENDING sigue en `waiting`).
const SCANS: Record<string, { icon: ReactNode; text: string }> = {
  INFECTED: { icon: <ShieldAlert aria-hidden />, text: "infected" },
  ERROR: { icon: <ShieldAlert aria-hidden />, text: "scanFailed" },
};
// MEDIA-03: por qué no se guardó el PDF de un adjunto DOCUMENT FAILED (un código cerrado de la
// API). Un PDF cifrado queda bloqueado por seguridad: el antivirus no lo puede revisar entero. Las
// demás clases siguen con el texto de FAILED: estos textos hablan de PDF.
const FAILURES: Record<string, { icon: ReactNode; text: string }> = {
  ENCRYPTED: { icon: <ShieldAlert aria-hidden />, text: "encrypted" },
  TYPE_NOT_ALLOWED: { icon: <TriangleAlert aria-hidden />, text: "typeNotAllowed" },
  TYPE_MISMATCH: { icon: <TriangleAlert aria-hidden />, text: "typeNotAllowed" },
  TOO_LARGE: { icon: <TriangleAlert aria-hidden />, text: "tooLarge" },
};

// La URL firmada: la ruta la elige `sent` (la dirección del mensaje), nunca el adjunto.
function signUrl(
  slug: string,
  conversationId: string,
  attachment: MessageAttachment,
  sent: boolean,
  params?: ConversationAttachmentUrlParams,
) {
  const sign = sent ? conversationMessageFileUrl : conversationAttachmentUrl;
  return sign(slug, conversationId, attachment.id, params);
}

// Un enlace que no está en el documento, a otra pestaña sin `opener` ni `Referer` (la URL del CRM no
// llega al almacén) y solo a http(s): lo que devuelva la API no puede ser un `javascript:`.
function leave(url: string) {
  const target = new URL(url);
  if (target.protocol !== "https:" && target.protocol !== "http:") throw new Error("unsafe url");
  const link = document.createElement("a");
  link.href = target.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.referrerPolicy = "no-referrer";
  link.click();
}

// El tamaño de un archivo en KB o MB, con un decimal (también el del adjunto del compositor).
export function fileSize(format: ReturnType<typeof useFormatter>, bytes: number) {
  const mb = bytes / 1_048_576;
  return format.number(mb < 1 ? mb * 1024 : mb, {
    style: "unit",
    unit: mb < 1 ? "kilobyte" : "megabyte",
    maximumFractionDigits: 1,
  });
}

export function MediaFile({
  conversationId,
  attachment,
  sent = false,
}: {
  conversationId: string;
  attachment: MessageAttachment;
  sent?: boolean; // un medio saliente (MEDIA-05)
}) {
  const t = useTranslations("inbox.file");
  const origin = useMediaOrigin();
  if (!attachment.available) {
    // `Object.hasOwn`: un estado que esta pantalla no conoce (o `constructor`) no llega a `t()`.
    const scan = attachment.status === "DONE" ? (attachment.scan_status ?? "") : "";
    const pdf = attachment.status === "FAILED" && attachment.kind === "DOCUMENT";
    const failure = pdf ? (attachment.failure_code ?? "") : "";
    const state =
      (Object.hasOwn(SCANS, scan) && SCANS[scan]) ||
      (Object.hasOwn(FAILURES, failure) && FAILURES[failure]) ||
      (Object.hasOwn(STATES, attachment.status) && STATES[attachment.status]) ||
      UNKNOWN;
    return (
      <p className="text-muted flex items-start gap-1.5 text-sm [&_svg]:mt-0.5 [&_svg]:size-4 [&_svg]:shrink-0">
        {state.icon}
        <span>{t(state.text)}</span>
      </p>
    );
  }
  const inline =
    origin !== null &&
    INLINE_KINDS.has(attachment.kind) &&
    INLINE_TYPES.has(attachment.mime_type ?? "") &&
    !GAVE_UP.has(attachment.id);
  const download = <MediaDownload {...{ conversationId, attachment, sent }} />;
  const audio = attachment.kind === "AUDIO" && AUDIO_TYPES.has(attachment.mime_type ?? "");
  if (origin !== null && audio && !sent)
    return <MediaAudio {...{ conversationId, attachment, origin, download }} />;
  const video = attachment.kind === "VIDEO" && VIDEO_TYPES.has(attachment.mime_type ?? "");
  if (origin !== null && video && attachment.inline && !sent)
    return <MediaVideo {...{ conversationId, attachment, origin, download }} />;
  return inline ? <MediaImage {...{ conversationId, attachment, origin, sent }} /> : download;
}

// La imagen en línea (MEDIA-01): la URL `inline` se pide al acercarse a la vista, nunca toda la
// lista a la vez, y solo vive en el estado de este componente (ni TanStack ni el texto del DOM). Se
// usa solo si es del origen que admite la CSP, en un `<img>` sin `Referer`. Tocarla abre el visor.
function MediaImage({
  conversationId,
  attachment,
  origin,
  sent,
}: {
  conversationId: string;
  attachment: MessageAttachment;
  origin: string;
  sent: boolean;
}) {
  const t = useTranslations("inbox.file");
  const { organization } = useTenant();
  const holder = useRef<HTMLDivElement>(null);
  const thumb = useRef<HTMLButtonElement>(null);
  const viewer = useRef<HTMLDialogElement>(null);
  const fallback = useRef<HTMLDivElement>(null);
  const refocus = useRef(false); // el foco estaba en la miniatura o en el visor al rendirse
  const asked = useRef(0);
  const live = useRef<string | null>(null); // la URL vigente, al instante (dos errores a la vez)
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [big, setBig] = useState(false);
  const giveUp = () => {
    GAVE_UP.add(attachment.id);
    refocus.current = !!holder.current?.contains(document.activeElement);
    live.current = null;
    setSrc(null);
    setBig(false);
    setFailed(true);
  };
  const sign = useMutation<void, ApiError>({
    mutationFn: async () => {
      const { url } = await signUrl(organization.slug, conversationId, attachment, sent, {
        disposition: "inline",
      });
      const target = new URL(url); // `javascript:` y `data:` tienen el origen `null`
      if (target.origin !== origin) throw new Error("unexpected origin");
      live.current = target.href;
      setSrc(target.href);
    },
    onError: giveUp,
    networkMode: "always",
    gcTime: 0,
  });
  const request = () => {
    if (asked.current >= URLS_PER_MOUNT) return giveUp();
    asked.current += 1;
    sign.mutate();
  };
  const begin = useEffectEvent(request);
  useEffect(() => {
    const node = holder.current;
    if (!node || asked.current > 0) return;
    if (typeof IntersectionObserver === "undefined") return begin();
    const watch = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting) || asked.current > 0) return;
        watch.disconnect();
        begin();
      },
      { rootMargin: "200px 0px" },
    );
    watch.observe(node);
    return () => watch.disconnect();
  }, []);
  useEffect(() => {
    if (big && viewer.current && !viewer.current.open) viewer.current.showModal();
  }, [big]);
  // Al caer a «Descargar» con el foco dentro (p. ej. en el visor), el foco pasa a ese botón.
  useEffect(() => {
    if (failed && refocus.current) fallback.current?.querySelector("button")?.focus();
  }, [failed]);
  // Solo el error de la URL vigente (el visor y la miniatura comparten la misma) pide otra.
  const broken = (event: SyntheticEvent<HTMLImageElement>) => {
    if (live.current === null || event.currentTarget.src !== live.current) return;
    live.current = null;
    setSrc(null);
    request();
  };
  if (failed)
    return (
      <div ref={fallback}>
        <MediaDownload {...{ conversationId, attachment, sent }} />
      </div>
    );
  const picture = (className: string) =>
    src ? (
      // `next/image` pediría la URL firmada desde el servidor (`/_next/image`) y la guardaría.
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={src}
        alt={t(sent ? "sentImage" : "image")}
        referrerPolicy="no-referrer"
        decoding="async"
        className={className}
        onError={broken}
      />
    ) : null;
  return (
    <div ref={holder} className="w-fit max-w-full">
      {src ? (
        <button
          ref={thumb}
          type="button"
          aria-haspopup="dialog"
          aria-label={t(sent ? "sentEnlarge" : "enlarge")}
          className="focus-visible:outline-foreground block overflow-hidden rounded-[10px] transition-transform duration-150 ease-out focus-visible:outline-2 focus-visible:outline-offset-2 active:scale-[0.97]"
          onClick={() => setBig(true)}
        >
          {picture("block max-h-60 w-auto max-w-[min(240px,100%)] object-contain")}
        </button>
      ) : (
        <div aria-busy="true" className="bg-border/60 size-40 animate-pulse rounded-[10px]">
          <span className="sr-only">{t("loadingImage")}</span>
        </div>
      )}
      {big ? (
        <dialog
          ref={viewer}
          aria-label={t(sent ? "sentImage" : "image")}
          className="step-up-dialog m-0 h-dvh max-h-none w-screen max-w-none bg-black p-0 text-white backdrop:bg-black/80 open:flex"
          onClose={() => {
            setBig(false);
            thumb.current?.focus(); // el foco vuelve a la miniatura
          }}
          onClick={(event) => event.target === event.currentTarget && viewer.current?.close()}
        >
          <div className="flex min-h-0 w-full flex-col gap-3 p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
            <div className="flex items-start justify-end gap-2">
              <MediaDownload {...{ conversationId, attachment, sent }} />
              <Button
                type="button"
                variant="ghost"
                className="size-11 shrink-0 px-0 text-white"
                aria-label={t("close")}
                onClick={() => viewer.current?.close()}
              >
                <X aria-hidden />
              </Button>
            </div>
            {picture("m-auto min-h-0 max-w-full flex-1 object-contain")}
          </div>
        </dialog>
      ) : null}
    </div>
  );
}

// «Descargar» (F7-09a3), o «Abrir» lo enviado (MEDIA-05): la URL se pide al pulsar y se abre una vez
// en otra pestaña.
function MediaDownload({
  conversationId,
  attachment,
  sent,
}: {
  conversationId: string;
  attachment: MessageAttachment;
  sent: boolean;
}) {
  const t = useTranslations("inbox.file");
  const format = useFormatter();
  const { organization } = useTenant();
  const open = useMutation<void, ApiError>({
    mutationFn: async () =>
      leave((await signUrl(organization.slug, conversationId, attachment, sent)).url),
    networkMode: "always",
    gcTime: 0,
  });
  const size = attachment.size_bytes === null ? null : fileSize(format, attachment.size_bytes);
  const type = attachment.mime_type?.split("/")[1]?.toUpperCase() ?? null;
  const detail = [type, size].filter(Boolean).join(" · ");
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button
        variant="accent"
        className="max-lg:h-11"
        aria-disabled={open.isPending}
        aria-label={detail ? t(sent ? "sentOpen" : "download", { detail }) : undefined}
        onClick={() => open.isPending || open.mutate()}
      >
        <Download aria-hidden />
        {open.isPending ? t("opening") : t(sent ? "open" : "save")}
      </Button>
      {detail ? <span className="text-muted text-xs">{detail}</span> : null}
      {open.isError && open.error?.status !== 401 ? (
        <p role="alert" className="text-danger w-full text-sm">
          {t("error")}
        </p>
      ) : null}
    </div>
  );
}
