"use client";

import { useMutation } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useTranslations } from "next-intl";
import { type ReactNode, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { freshFor } from "@/components/inbox/media-audio";
import { conversationAttachmentUrl } from "@/lib/api/client";
import type { MessageAttachment } from "@/lib/api/model";
import type { ApiError } from "@/lib/http";

// El video MP4 del cliente en la burbuja (MEDIA-09, ADR-054 §6). Solo si la API dice `inline` (el
// despliegue lo permite: `MEDIA_INLINE_VIDEO`, apagado por omisión por C4) y la CSP admite el
// almacén; 3GP y lo demás, «Descargar». Nada se pide hasta pulsar «Reproducir el video» (sin
// reproducción automática); `preload="none"`, `playsinline` y sin reproducción remota (la URL
// firmada no sale del navegador). La URL solo vive en el elemento, como el audio (MEDIA-02): un
// error pide otra **una** vez por episodio (se cierra con `canplay`) con la posición y el estado;
// avanzar o esperar datos con una URL vieja (WebKit no avisa con `error`) pide otra antes. Topes:
// 5 URLs en cualquier minuto y 3 errores de una URL joven (menos de 30 s) por montaje; al pasar
// cualquiera, «Descargar» y ese adjunto ya no se reintenta en esta vista de la página.
// Lo que exige WhatsApp al video (H.264 y AAC); un navegador que no lo reproduce, solo descarga.
const CODEC = 'video/mp4; codecs="avc1.42E01E, mp4a.40.2"';
export const VIDEO_TYPES = new Set(["video/mp4"]);
const MAX_URLS = 5;
const WINDOW = 60_000;
const MAX_FAILS = 3;
const YOUNG = 30_000;
const GAVE_UP = new Set<string>();
const noop = () => () => {};
const canPlay = () => document.createElement("video").canPlayType(CODEC) !== "";

export function MediaVideo({
  conversationId,
  attachment,
  origin,
  download,
}: {
  conversationId: string;
  attachment: MessageAttachment;
  origin: string;
  download: ReactNode;
}) {
  const t = useTranslations("inbox.file");
  const { organization } = useTenant();
  const video = useRef<HTMLVideoElement>(null);
  const holder = useRef<HTMLDivElement>(null);
  const fallback = useRef<HTMLDivElement>(null);
  const refocus = useRef(false);
  const asked = useRef<number[]>([]); // cuándo se pidió cada URL (`performance.now()`)
  const retried = useRef(false);
  const failures = useRef(0);
  const got = useRef({ mono: 0, wall: 0, fresh: 0 });
  const want = useRef(false); // la persona quiere verlo (sobrevive a un error y a la URL nueva)
  const resume = useRef<number | null>(null);
  const asking = useRef(false);
  const [started, setStarted] = useState(false);
  const [failed, setFailed] = useState(() => GAVE_UP.has(attachment.id));
  const playable = useSyncExternalStore(noop, canPlay, () => true);
  const age = () => Math.max(performance.now() - got.current.mono, Date.now() - got.current.wall);
  const giveUp = () => {
    GAVE_UP.add(attachment.id);
    refocus.current = !!holder.current?.contains(document.activeElement);
    want.current = false;
    video.current?.pause();
    setFailed(true);
  };
  // `play()` sin permiso del navegador (Safari, tras esperar la URL): queda en pausa con sus
  // controles. Cualquier otro rechazo llega por `error`.
  const start = (node: HTMLVideoElement) =>
    node.play().catch((error: unknown) => {
      if ((error as Error | null)?.name === "NotAllowedError") want.current = false;
    });
  // `<video>` no tiene `referrerpolicy`: por eso el ajuste del despliegue (C4, decisión pendiente).
  const sign = useMutation<void, ApiError, number>({
    mutationFn: async (at) => {
      const { url, expires_at } = await conversationAttachmentUrl(
        organization.slug,
        conversationId,
        attachment.id,
        { disposition: "inline" },
      );
      const target = new URL(url); // `javascript:` y `data:` tienen el origen `null`
      if (target.origin !== origin) throw new Error("unexpected origin");
      const node = video.current;
      if (!node) return;
      const position =
        node.readyState >= HTMLMediaElement.HAVE_METADATA
          ? node.currentTime
          : (resume.current ?? at);
      resume.current = position > 0 ? position : null;
      node.src = target.href;
      got.current = { mono: performance.now(), wall: Date.now(), fresh: freshFor(expires_at) };
      if (want.current) void start(node);
    },
    onError: giveUp,
    onSettled: () => {
      asking.current = false;
    },
    networkMode: "always",
    gcTime: 0,
  });
  const request = (at: number) => {
    if (asking.current) return;
    const now = performance.now();
    asked.current = asked.current.filter((then) => now - then < WINDOW);
    if (asked.current.length >= MAX_URLS) return giveUp();
    asked.current.push(now);
    asking.current = true;
    sign.mutate(at);
  };
  const begin = () => {
    want.current = true;
    setStarted(true);
    request(0);
  };
  const broken = () => {
    const node = video.current;
    if (!node?.getAttribute("src") || asking.current) return;
    if (retried.current) return giveUp();
    if (age() < YOUNG && ++failures.current > MAX_FAILS) return giveUp();
    retried.current = true;
    request(resume.current ?? node.currentTime);
  };
  const renew = (node: HTMLVideoElement, seeking: boolean) => {
    if (!node.getAttribute("src") || age() < got.current.fresh) return;
    const at = node.currentTime;
    const ranges = node.buffered;
    for (let i = 0; seeking && i < ranges.length; i += 1)
      if (ranges.start(i) <= at && at < ranges.end(i)) return;
    request(at);
  };
  useEffect(() => {
    if (started) video.current?.focus(); // el botón desaparece: el foco pasa a los controles
  }, [started]);
  useEffect(() => {
    if (failed && refocus.current) fallback.current?.querySelector("button")?.focus();
  }, [failed]);
  if (!playable || failed)
    return (
      <div ref={fallback} className="flex flex-col gap-1">
        <p role={failed ? "alert" : undefined} className="text-muted text-sm">
          {t(failed ? "videoFailed" : "videoUnsupported")}
        </p>
        {download}
      </div>
    );
  return (
    <div ref={holder} className="flex w-80 max-w-full flex-col gap-1">
      <div className="relative aspect-video overflow-hidden rounded-[10px] bg-black">
        <video
          ref={video}
          hidden={!started}
          controls
          preload="none"
          playsInline
          disableRemotePlayback
          aria-label={t("video")}
          className="size-full object-contain"
          onPlay={() => {
            want.current = true;
          }}
          onPause={(event) => event.currentTarget.error || (want.current = false)}
          onCanPlay={() => {
            retried.current = false;
          }}
          onLoadedMetadata={(event) => {
            if (resume.current !== null) event.currentTarget.currentTime = resume.current;
            resume.current = null;
          }}
          onError={broken}
          onSeeking={(event) => renew(event.currentTarget, true)}
          onWaiting={(event) => renew(event.currentTarget, false)}
        />
        {started ? null : (
          <button
            type="button"
            aria-label={t("videoPlay")}
            className="focus-visible:outline-foreground absolute inset-0 grid place-items-center text-white transition-transform duration-150 ease-out focus-visible:outline-2 focus-visible:outline-offset-2 active:scale-[0.97]"
            onClick={begin}
          >
            <span className="grid size-12 place-items-center rounded-full bg-white/20">
              <Play aria-hidden />
            </span>
          </button>
        )}
      </div>
      {download}
    </div>
  );
}
