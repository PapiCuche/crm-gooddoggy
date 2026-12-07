"use client";

import { useMutation } from "@tanstack/react-query";
import { Ellipsis, Pause, Play } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import {
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import { useTenant } from "@/components/app-shell/tenant-context";
import { Button } from "@/components/ui/button";
import { conversationAttachmentUrl } from "@/lib/api/client";
import type { MessageAttachment } from "@/lib/api/model";
import type { ApiError } from "@/lib/http";

// El audio o la nota de voz del cliente en la burbuja (MEDIA-02, D-MEDIA-04, ADR-054 §6). Solo los
// tipos que el backend sirve `inline` (`media.INLINE`); AMR no: ningún navegador lo reproduce.
const CODECS: Record<string, string> = {
  "audio/ogg": "audio/ogg; codecs=opus", // Safari < 18.4 no (D-MEDIA-03: solo descarga)
  "audio/mp4": "audio/mp4",
  "audio/mpeg": "audio/mpeg",
  "audio/aac": "audio/aac",
};
export const AUDIO_TYPES = new Set(Object.keys(CODECS));
const SPEEDS = [1, 1.5, 2];
const STEP = 5; // segundos por tecla
// La URL dura 60 s y `<audio>` la vuelve a pedir (Range) al avanzar: un error pide otra URL **una**
// vez por episodio (se cierra cuando vuelve a haber datos, `canplay`), con la posición y el estado.
// WebKit no avisa con `error` (repite el 403 en silencio): avanzar fuera de lo cargado, o quedarse
// esperando datos, con una URL vieja (`freshFor`) pide otra antes. Tope por montaje: un almacén
// roto nunca repite peticiones a la API sin fin.
const MAX_URLS = 5;
const GAVE_UP = new Set<string>(); // como la imagen: ya no se reintenta en esta vista de la página
let current: HTMLAudioElement | null = null; // un solo audio suena a la vez en el chat

const noop = () => () => {};
// Cuánto vale una URL aquí: hasta 10 s antes de su `expires_at` (60 s en el backend), entre 5 y 50 s:
// un reloj desajustado no la deja sin renovar ni la renueva a cada paso.
const freshFor = (expiresAt: string) => {
  const left = Date.parse(expiresAt) - Date.now() - 10_000;
  return Number.isFinite(left) ? Math.min(Math.max(left, 5_000), 50_000) : 50_000;
};
const canPlay = (mime: string) =>
  document.createElement("audio").canPlayType(CODECS[mime] ?? "") !== "";

function clock(seconds: number) {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

export function MediaAudio({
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
  const format = useFormatter();
  const { organization } = useTenant();
  const audio = useRef<HTMLAudioElement>(null);
  const holder = useRef<HTMLDivElement>(null);
  const fallback = useRef<HTMLDivElement>(null);
  const refocus = useRef(false);
  const urls = useRef(0);
  const retried = useRef(false);
  const want = useRef(false); // la persona quiere oírlo (sobrevive a un error y a la URL nueva)
  const resume = useRef<number | null>(null);
  const staleAt = useRef(0);
  const asking = useRef(false); // una URL en camino: ni otra petición ni un reintento por la vieja
  const [on, setOn] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(Number.NaN);
  const [speed, setSpeed] = useState(0);
  const [menu, setMenu] = useState(false);
  const [failed, setFailed] = useState(() => GAVE_UP.has(attachment.id));
  // En el servidor se supone que sí; el navegador lo corrige al hidratar.
  const playable = useSyncExternalStore(
    noop,
    () => canPlay(attachment.mime_type ?? ""),
    () => true,
  );
  const playing = (value: boolean) => {
    want.current = value;
    setOn(value);
  };
  // `play()` rechazado sin permiso del navegador (`NotAllowedError`): en pausa. `AbortError` (URL
  // nueva) o `NotSupportedError` (la firma caducó antes de los metadatos): el fallo llega por `error`.
  const start = (node: HTMLAudioElement) =>
    node.play().catch((error: unknown) => {
      if ((error as Error | null)?.name === "NotAllowedError") playing(false);
    });
  const giveUp = () => {
    GAVE_UP.add(attachment.id);
    refocus.current = !!holder.current?.contains(document.activeElement);
    playing(false);
    setFailed(true);
  };
  // La URL solo vive en el elemento: la mutación no devuelve nada (ni TanStack ni el estado).
  // `<audio>` no tiene `referrerpolicy`: el almacén recibe la política del documento
  // (`strict-origin-when-cross-origin`), es decir, solo el origen del CRM, nunca la ruta.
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
      const node = audio.current;
      if (!node) return;
      // La posición de ahora (la persona pudo seguir avanzando mientras llegaba), si ya la hay.
      const position = node.readyState >= HTMLMediaElement.HAVE_METADATA ? node.currentTime : at;
      resume.current = position > 0 ? position : null;
      node.src = target.href;
      staleAt.current = Date.now() + freshFor(expires_at);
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
    if (urls.current >= MAX_URLS) return giveUp();
    urls.current += 1;
    asking.current = true;
    sign.mutate(at);
  };
  const toggle = () => {
    const node = audio.current;
    if (!node) return;
    if (want.current) {
      playing(false);
      node.pause();
      return;
    }
    playing(true);
    if (node.getAttribute("src")) void start(node);
    else request(0); // la primera URL, solo al pulsar
  };
  const broken = () => {
    const node = audio.current;
    if (!node?.getAttribute("src") || asking.current) return;
    if (retried.current) return giveUp();
    retried.current = true;
    request(resume.current ?? node.currentTime);
  };
  // Una URL vieja: otra antes de que el almacén la rechace, salvo si lo pedido ya está cargado.
  const renew = (node: HTMLAudioElement, seeking: boolean) => {
    if (Date.now() < staleAt.current) return;
    const at = node.currentTime;
    const ranges = node.buffered;
    for (let i = 0; seeking && i < ranges.length; i += 1)
      if (ranges.start(i) <= at && at < ranges.end(i)) return;
    request(at);
  };
  const seek = (to: number) => {
    const node = audio.current;
    if (!node || !Number.isFinite(duration)) return;
    const at = Math.min(Math.max(to, 0), duration);
    // La URL nueva aún carga: la posición se aplica al llegar sus metadatos.
    if (resume.current !== null) resume.current = at;
    else node.currentTime = at;
    setTime(at);
  };
  const keys = (event: KeyboardEvent<HTMLInputElement>) => {
    const delta = { ArrowRight: STEP, ArrowUp: STEP, ArrowLeft: -STEP, ArrowDown: -STEP }[
      event.key as "ArrowRight"
    ];
    if (delta === undefined) return;
    event.preventDefault();
    seek(time + delta);
  };
  const faster = () => {
    const next = (speed + 1) % SPEEDS.length;
    const node = audio.current;
    if (node) node.defaultPlaybackRate = node.playbackRate = SPEEDS[next]!; // también tras recargar
    setSpeed(next);
  };
  useEffect(() => {
    const node = audio.current;
    return () => {
      if (current === node) current = null;
    };
  }, []);
  useEffect(() => {
    if (failed && refocus.current) fallback.current?.querySelector("button")?.focus();
  }, [failed]);
  if (!playable || failed)
    return (
      <div ref={fallback} className="flex flex-col gap-1">
        <p role={failed ? "alert" : undefined} className="text-muted text-sm">
          {t(failed ? "audioFailed" : "audioUnsupported")}
        </p>
        {download}
      </div>
    );
  const finite = Number.isFinite(duration);
  const total = finite ? clock(duration) : null;
  const rate = `${format.number(SPEEDS[speed]!)}×`;
  return (
    <div ref={holder} className="flex w-60 max-w-full flex-col gap-1">
      <div className="flex items-center gap-2">
        <Button
          variant="accent"
          className="size-11 shrink-0 rounded-full px-0"
          aria-label={on ? t("audioPause") : total ? t("audioPlayFor", { total }) : t("audioPlay")}
          aria-busy={sign.isPending}
          onClick={toggle}
        >
          {on ? <Pause aria-hidden /> : <Play aria-hidden />}
        </Button>
        <input
          type="range"
          min={0}
          max={finite ? duration : 0}
          step="any"
          value={finite ? Math.min(time, duration) : 0}
          disabled={!finite}
          aria-label={t("audioPosition")}
          aria-valuetext={total ? t("audioAt", { time: clock(time), total }) : clock(time)}
          className="accent-foreground h-11 min-w-0 flex-1 disabled:opacity-50"
          onChange={(event) => seek(Number(event.currentTarget.value))}
          onKeyDown={keys}
        />
      </div>
      <div className="flex items-center gap-1">
        <span className="text-muted text-xs tabular-nums">
          {clock(time)}
          {total ? ` / ${total}` : null}
        </span>
        <Button
          className="ml-auto h-11 min-w-11 px-2 tabular-nums"
          aria-label={t("audioSpeed", { rate })}
          onClick={faster}
        >
          {rate}
        </Button>
        <Button
          className="size-11 px-0"
          aria-label={t("audioMore")}
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
        >
          <Ellipsis aria-hidden />
        </Button>
      </div>
      {menu ? download : null}
      <audio
        ref={audio}
        preload="none"
        onPlay={(event) => {
          if (current && current !== event.currentTarget) current.pause();
          current = event.currentTarget;
          playing(true);
        }}
        onPause={(event) => event.currentTarget.error || playing(false)} // un error no es pausar
        onCanPlay={() => {
          retried.current = false; // hay datos otra vez: el episodio de error se cerró
        }}
        onLoadedMetadata={(event) => {
          const node = event.currentTarget;
          setDuration(node.duration);
          if (resume.current !== null) node.currentTime = resume.current;
          resume.current = null;
        }}
        onDurationChange={(event) => setDuration(event.currentTarget.duration)}
        onTimeUpdate={(event) => {
          if (resume.current === null) setTime(event.currentTarget.currentTime); // no el 0 al recargar
        }}
        onError={broken}
        onSeeking={(event) => renew(event.currentTarget, true)}
        onWaiting={(event) => renew(event.currentTarget, false)}
      />
    </div>
  );
}
