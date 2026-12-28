import { type RefObject, useEffect, useState, useSyncExternalStore } from "react";
import { flushSync } from "react-dom";

// Se mira al pulsar, no al montar: un iPad con teclado físico puede declarar `pointer: fine`.
export const coarse = () =>
  typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;
const never = () => () => {};
// Para lo que se pinta (ayuda, `enterKeyHint`): se relee en cada render; en el servidor, escritorio.
export const useCoarse = () => useSyncExternalStore(never, coarse, () => false);
// Por debajo de 640 px (`max-sm`), y al cruzarlo (girar el teléfono) se vuelve a pintar.
const COMPACT = "(max-width: 639px)";
const matches = (media: string) => typeof matchMedia === "function" && matchMedia(media).matches;
const narrow = () => matches(COMPACT);
const listen = (media: string) => (change: () => void) => {
  const query = typeof matchMedia === "function" ? matchMedia(media) : undefined;
  query?.addEventListener?.("change", change);
  return () => query?.removeEventListener?.("change", change);
};
const resized = listen(COMPACT);
export const useCompact = () => useSyncExternalStore(resized, narrow, () => false);
// UX-INBOX-07: desde 1536 px (`2xl`) el panel del cliente cabe junto al chat sin aplastarlo.
const SIDE = "(min-width: 1536px)";
const widened = listen(SIDE);
export const useSide = () =>
  useSyncExternalStore(
    widened,
    () => matches(SIDE),
    () => false,
  );
// Táctil y estrecho: donde hay vista compacta (una tableta táctil, ≥640 px, no la tiene).
export const phone = () => coarse() && narrow();

// `?c=<id>`: solo un UUID llega a la API (el cliente no codifica la ruta: `../` no entra en ella).
export const validId = (id: string) =>
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(id);

// `history` nativo: Next.js lo integra en su router (`useSearchParams`) sin pedir la página.
export function setUrlConversation(id: string | null, push: boolean) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("c", id);
  else url.searchParams.delete("c");
  history[push ? "pushState" : "replaceState"](null, "", url);
}

const CLOSED = 150; // px: más que la barra de direcciones (56), menos que cualquier teclado
// iOS no encoge el viewport con el teclado (Android sí): mientras se escribe, `--keyboard-vh`.
export function useKeyboardHeight(
  panel: RefObject<HTMLElement | null>,
  scroller: typeof panel,
  shut: (closed: boolean) => void, // de `useComposing`: estable
) {
  useEffect(() => {
    const [root, box, viewport] = [panel.current, scroller.current, window.visualViewport];
    if (!root || !box || !viewport) return;
    let [pinned, seen] = [true, box.clientHeight]; // se leía lo último: sigue a la vista al encoger
    const mark = () =>
      box.clientHeight === seen &&
      (pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 8);
    const follow = () => ((seen = box.clientHeight), pinned && (box.scrollTop = box.scrollHeight));
    const keep = window.ResizeObserver ? new ResizeObserver(follow) : null; // jsdom no lo trae
    // Android cierra el teclado sin quitar el foco y no avisa. Lo visible (en píxeles de pantalla:
    // ampliar con los dedos no cuenta), con el mismo ancho (girar no cuenta): si crece más que una
    // barra de direcciones desde lo menor visto y vuelve cerca de lo mayor, no hay teclado que tape;
    // si queda más abajo de lo mayor, sí (salir de la búsqueda de emojis o GIF no lo cierra). Un
    // teclado flotante, uno físico o la pantalla dividida que crece dan lo mismo que cerrarlo, y
    // ninguna señal los distingue (`navigator.virtualKeyboard`, solo en Chromium, mide lo que el
    // teclado tapa, y uno flotante no tapa): por eso no se quita el foco, solo vuelve la cabecera
    // completa, y lo compacto vuelve cuando lo visible encoge otra vez (UX-INBOX-03d).
    // Lo mayor no se reinicia al enfocar: el foco puede llegar con el teclado abierto (una respuesta
    // rápida, «Insertar», «Cancelar»). Se mide sin ningún campo enfocado (sin teclado): así sigue a
    // la ventana dividida que cambia entre focos (UX-INBOX-03e).
    let [low, high, wide] = [0, 0, 0];
    const measure = () => Math.round(viewport.height * viewport.scale);
    const rest = () => {
      if (document.activeElement?.matches("input, textarea, [contenteditable]")) return; // ¿teclado?
      [high, wide] = [measure(), viewport.width];
    };
    const fit = () => {
      const seen = measure();
      root.style.setProperty("--keyboard-vh", `${seen}px`);
      if (viewport.width !== wide) [low, high, wide] = [seen, seen, viewport.width];
      [low, high] = [Math.min(low, seen), Math.max(high, seen)];
      if (!coarse()) return;
      if (high - seen > CLOSED) shut(false);
      else if (seen - low > CLOSED) shut(true);
    };
    const start = ({ target }: FocusEvent) =>
      target instanceof HTMLTextAreaElement &&
      ((low = Infinity), fit(), viewport.addEventListener("resize", fit));
    const stop = () => {
      viewport.removeEventListener("resize", fit);
      root.style.removeProperty("--keyboard-vh");
    };
    const off = new AbortController();
    rest();
    viewport.addEventListener("resize", rest, { signal: off.signal });
    box.addEventListener("scroll", mark, { signal: off.signal });
    root.addEventListener("focusin", start, { signal: off.signal });
    root.addEventListener("focusout", stop, { signal: off.signal });
    keep?.observe(box);
    return () => {
      off.abort();
      keep?.disconnect();
      stop();
    };
  }, [panel, scroller, shut]);
}

const PRESSABLE = 'button, a[href], [role="button"]'; // lo que se pulsa dentro del panel
// UX-INBOX-03b, solo táctil: del foco en un cuadro del redactor (lo último del panel) a su salida,
// tras un turno: el foco puede pasar a un botón del redactor (Chrome enfoca el que se toca).
export function useComposing(panel: RefObject<HTMLElement | null>) {
  const [on, setOn] = useState(false);
  const [shut, setShut] = useState(false); // el teclado se fue con el foco en el cuadro
  const composing = on && !shut;
  useEffect(() => {
    const root = panel.current;
    if (!root) return;
    let wait = 0;
    const enter = ({ target }: FocusEvent) => {
      if (!(target instanceof Node && root.lastElementChild?.contains(target))) return; // el redactor
      clearTimeout(wait); // el foco sigue en el redactor
      if (!(target instanceof HTMLTextAreaElement && coarse())) return;
      setShut(false);
      setOn(true);
    };
    const leave = () => (clearTimeout(wait), (wait = window.setTimeout(() => setOn(false))));
    const off = new AbortController();
    root.addEventListener("focusin", enter, { signal: off.signal });
    root.addEventListener("focusout", leave, { signal: off.signal });
    return () => (clearTimeout(wait), off.abort());
  }, [panel]);
  // UX-INBOX-03c: escribiendo (táctil y por debajo de 640 px, como `max-sm`), pulsar un botón, un
  // enlace o un `role="button"` del panel no quita el foco al cuadro. Si lo quitara, la cabecera y
  // `--keyboard-vh` cambiarían entre `mousedown` y el clic (WebKit lo perdía). También sin teclado
  // que tape (`shut`): uno flotante se cerraría con «Enviar» (UX-INBOX-03e). En una tableta, o con
  // el foco fuera del cuadro (p. ej., en el buscador de respuestas rápidas), se mueve como siempre.
  useEffect(() => {
    const root = panel.current;
    if (!root || !on) return;
    const keep = (event: MouseEvent) => {
      const [typing, press] = [document.activeElement, event.target];
      if (!(press instanceof Element && press.closest(PRESSABLE))) return;
      if (!matchMedia("(max-width: 639px)").matches) return;
      if (typing instanceof HTMLTextAreaElement && root.lastElementChild?.contains(typing))
        event.preventDefault();
    };
    root.addEventListener("mousedown", keep);
    return () => root.removeEventListener("mousedown", keep);
  }, [panel, on]);
  return [composing, () => flushSync(() => setOn(false)), setShut] as const;
}
