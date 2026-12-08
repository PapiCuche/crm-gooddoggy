import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { MessageAttachment, SelfContext } from "@/lib/api/model";
import { renderApp } from "@/test-utils";

import { MediaFile } from "./media-file";
import { MediaOriginProvider } from "./media-origin";

const tenant = { user: { id: "u1" }, organization: { id: "o1", slug: "acme" } } as SelfContext;
const STORE = "http://localhost:3900";
const signedFor = (n: number) => `${STORE}/crm-local/org/o1/message-media/x?X-Amz-Signature=s${n}`;
// Cada caso usa su propio adjunto: uno que cae a «Descargar» ya no se pide en esta vista.
let ids = 0;
const voice = (changes: Partial<MessageAttachment> = {}) =>
  ({
    ...{ id: `v${++ids}`, kind: "AUDIO", status: "DONE", mime_type: "audio/ogg" },
    ...{ size_bytes: 20_480, scan_status: "CLEAN", available: true, ...changes },
  }) as MessageAttachment;
const route = (attachment: MessageAttachment) =>
  `/api/v1/o/acme/conversations/c9/attachments/${attachment.id}/url/?disposition=inline`;

let replies: Array<() => Promise<Response>>;
let fetchMock: ReturnType<typeof vi.fn>;
let playMock: ReturnType<typeof vi.fn>;
let codecs: (type: string) => CanPlayTypeResult;
const reply = (status: number, body: unknown) => async () =>
  new Response(JSON.stringify(body), { status });
const json = (n: number) => ({ url: signedFor(n), expires_at: "x" });
const urls = (...n: number[]) => n.forEach((one) => replies.push(reply(200, json(one))));
// El reloj monótono y el de pared avanzan juntos, salvo que la prueba diga otra cosa (dormir, NTP).
let base: [number, number];
let elapsed: [number, number];
const advance = (ms: number, wall = ms) => {
  elapsed = [elapsed[0] + ms, elapsed[1] + wall];
  vi.spyOn(performance, "now").mockReturnValue(base[1] + elapsed[0]);
  vi.spyOn(Date, "now").mockReturnValue(base[0] + elapsed[1]);
};

beforeEach(() => {
  replies = [];
  base = [Date.now(), Math.floor(performance.now())]; // enteros: los bordes (30 s, 50 s) son exactos
  elapsed = [0, 0];
  fetchMock = vi.fn(async () => (replies.shift() ?? reply(500, { code: "X" }))());
  vi.stubGlobal("fetch", fetchMock);
  codecs = () => "probably";
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockImplementation((type) => codecs(type));
  // jsdom no reproduce: `play()` y `pause()` solo avisan con su evento.
  const emit = (type: string) =>
    function (this: HTMLMediaElement) {
      this.dispatchEvent(new Event(type));
      return Promise.resolve();
    };
  playMock = vi.fn(emit("play"));
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(playMock as never);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(emit("pause") as never);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const show = (attachments: MessageAttachment[], origin: string | null = STORE) =>
  renderApp(
    <TenantProvider value={tenant}>
      <MediaOriginProvider origin={origin}>
        {attachments.map((one) => (
          <MediaFile key={one.id} conversationId="c9" attachment={one} />
        ))}
      </MediaOriginProvider>
    </TenantProvider>,
  );
// jsdom no reproduce: la duración y la posición se fijan en el elemento.
const media = (container: HTMLElement, index = 0) => {
  const node = container.querySelectorAll("audio")[index]!;
  if (!Object.hasOwn(node, "currentTime"))
    Object.defineProperty(node, "currentTime", { value: 0, writable: true });
  return node;
};
const metadata = (node: HTMLAudioElement, duration: number) => {
  Object.defineProperty(node, "duration", { value: duration, configurable: true });
  fireEvent.loadedMetadata(node);
};
const play = (index = 0) =>
  fireEvent.click(screen.getAllByRole("button", { name: /^Reproducir el audio/ })[index]!);
const buffered = (node: HTMLAudioElement, end: number) =>
  Object.defineProperty(node, "buffered", { value: { length: 1, start: () => 0, end: () => end } });
// La respuesta de la API cuando lo diga la prueba (una petición en curso).
const later = (n: number) => {
  let answer!: () => void;
  fetchMock.mockImplementationOnce(
    () => new Promise<Response>((done) => (answer = () => done(reply(200, json(n))()))),
  );
  return () => act(() => answer());
};
// Una petición pendiente sale en una microtarea: se espera antes de afirmar que no hubo ninguna.
const settle = () => act(() => new Promise((done) => setTimeout(done, 0)));
const fetched = () => fetchMock.mock.calls.map(([url]) => String(url));

describe("MediaAudio (MEDIA-02)", () => {
  it("no pide la URL hasta pulsar reproducir; luego una inline, del almacén y en ningún otro sitio", async () => {
    const one = voice();
    urls(1);
    const { container, client } = show([one]);
    const node = media(container);
    expect(node).toHaveAttribute("preload", "none");
    expect(node).not.toHaveAttribute("src");
    fireEvent.error(node); // nada cargado todavía: no es una firma caducada
    await settle();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("slider", { name: "Posición del audio" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Descargar/ })).toBeNull(); // en el menú
    play();
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    play(); // mientras se pide: ninguna otra
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    expect(fetched()).toEqual([route(one)]);
    expect(playMock).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Pausar el audio" })).toBeVisible();
    expect(container.textContent).not.toContain("X-Amz");
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    const states = client
      .getMutationCache()
      .getAll()
      .map((m) => m.state);
    expect(JSON.stringify(states)).not.toContain("X-Amz");
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    play(); // ya tiene URL: no la vuelve a pedir
    await settle();
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(playMock).toHaveBeenCalledTimes(2);
    const more = screen.getByRole("button", { name: "Más opciones del audio" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    const save = screen.getByRole("button", { name: /Descargar el archivo \(OGG/ });
    expect(save).toBeVisible();
    expect(save).toHaveFocus(); // el foco entra al menú
    expect(document.getElementById(more.getAttribute("aria-controls")!)).toContainElement(save);
    fireEvent.click(more);
    expect(screen.queryByRole("button", { name: /Descargar/ })).toBeNull();
  });

  it("controles: duración en el nombre, barra con teclado ±5 s y velocidad 1× → 1.5× → 2× → 1×", async () => {
    urls(1);
    const { container } = show([voice()]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src"));
    act(() => metadata(node, 42));
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    expect(screen.getByRole("button", { name: "Reproducir el audio, 0:42" })).toBeVisible();
    const bar = screen.getByRole("slider", { name: "Posición del audio" });
    expect(bar).toBeEnabled();
    expect(container).toHaveTextContent("0:00 / 0:42");
    fireEvent.keyDown(bar, { key: "ArrowRight" });
    expect(node.currentTime).toBe(5);
    expect(bar).toHaveAttribute("aria-valuetext", "0:05 de 0:42");
    fireEvent.keyDown(bar, { key: "ArrowLeft" });
    fireEvent.keyDown(bar, { key: "ArrowDown" });
    expect(node.currentTime).toBe(0); // nunca antes del inicio
    fireEvent.change(bar, { target: { value: "41" } });
    fireEvent.keyDown(bar, { key: "ArrowUp" });
    expect(node.currentTime).toBe(42); // ni después del final
    for (const label of ["1.5×", "2×", "1×"]) {
      const rate = Number.parseFloat(label);
      fireEvent.click(screen.getByRole("button", { name: /^Velocidad/ }));
      expect(screen.getByRole("button", { name: `Velocidad ${label}` })).toHaveTextContent(label);
      expect([node.playbackRate, node.defaultPlaybackRate]).toEqual([rate, rate]);
    }
    act(() => metadata(node, Infinity)); // sin total, pero ±5 s con teclado y sin tope
    expect(container.textContent).not.toContain("/");
    expect(bar).toBeEnabled();
    fireEvent.keyDown(bar, { key: "ArrowRight" });
    fireEvent.keyDown(bar, { key: "ArrowRight" });
    expect(node.currentTime).toBe(52);
    expect(bar).toHaveValue("52");
    expect(bar).toHaveAttribute("aria-valuetext", "0:52");
  });

  it("caduca al avanzar después de 60 s: otra URL, la misma posición y sigue; dos veces", async () => {
    const one = voice();
    urls(1, 2, 3, 4);
    const { container } = show([one]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    fireEvent.click(screen.getByRole("button", { name: /Velocidad/ })); // 1.5×
    for (const [n, at] of [70, 110].entries()) {
      node.currentTime = at; // el avance pide un Range con la firma caducada: 403
      fireEvent.error(node);
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n + 2)));
      node.currentTime = 0; // la carga nueva empieza desde cero
      act(() => metadata(node, 120));
      expect(node.currentTime).toBe(at);
      fireEvent.canPlay(node);
    }
    expect(fetched()).toEqual(Array(3).fill(route(one)));
    expect(playMock).toHaveBeenCalledTimes(3); // sigue sonando tras cada URL nueva
    expect(node.defaultPlaybackRate).toBe(1.5); // la velocidad sobrevive a la recarga
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    node.currentTime = 90; // en pausa: ninguna petición hasta volver a reproducir
    fireEvent.error(node);
    advance(51_000);
    fireEvent.seeking(node);
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(3);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(4)));
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(90);
    expect(playMock).toHaveBeenCalledTimes(4);
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    play(); // la pendiente ya se pidió: no otra
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("desmontado con la URL en camino: no la usa ni pide otra", async () => {
    const answer = later(1);
    show([voice()]);
    play();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    cleanup();
    answer();
    await settle();
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(playMock).not.toHaveBeenCalled();
  });

  it("un error no cuenta como pausa: la URL nueva sigue sonando", async () => {
    urls(1, 2);
    const { container } = show([voice()]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    Object.defineProperty(node, "error", { value: { code: 2 }, configurable: true });
    fireEvent.pause(node); // el navegador pausa por el error de red
    expect(screen.getByRole("button", { name: "Pausar el audio" })).toBeVisible();
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    expect(playMock).toHaveBeenCalledTimes(2);
  });

  it("avanzar mientras llega la URL nueva, aún sin metadatos: vale la última posición pedida", async () => {
    urls(1, 2);
    const { container } = show([voice()]);
    const node = media(container);
    Object.defineProperty(node, "buffered", { value: { length: 0 } });
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    node.currentTime = 40;
    fireEvent.timeUpdate(node);
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    node.currentTime = 0; // la carga nueva empieza en 0, aún sin metadatos (readyState 0)
    const answer = later(3);
    advance(51_000);
    fireEvent.waiting(node); // vieja otra vez: pide la tercera con la posición 0 del elemento
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowRight" });
    answer();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(3)));
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(45);
  });

  it("sin permiso del navegador para sonar (NotAllowedError) queda en pausa, sin otra URL", async () => {
    urls(1);
    const { container } = show([voice()]);
    const node = media(container);
    playMock.mockImplementationOnce(() => Promise.reject(new DOMException("x", "NotAllowedError")));
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    expect(await screen.findByRole("button", { name: "Reproducir el audio" })).toBeVisible();
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("una URL vieja: avanzar fuera de lo cargado pide otra antes de que el almacén la rechace", async () => {
    urls(1, 2); // `expires_at` ilegible: vale 50 s
    const { container } = show([voice()]);
    const node = media(container);
    buffered(node, 30);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    node.currentTime = 70;
    fireEvent.seeking(node); // fresca: nada
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 51_000);
    node.currentTime = 20;
    fireEvent.seeking(node); // vieja, pero ya cargado: nada
    await settle();
    expect(fetchMock).toHaveBeenCalledOnce();
    node.currentTime = 70;
    fireEvent.seeking(node); // WebKit no avisaría con `error`
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    node.currentTime = 0;
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(70);
    expect(playMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("mientras llega la URL nueva: ni otra petición ni un reintento, y vale la última posición", async () => {
    urls(1);
    const { container } = show([voice()]);
    const node = media(container);
    Object.defineProperty(node, "buffered", { value: { length: 0 } });
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    Object.defineProperty(node, "readyState", { value: HTMLMediaElement.HAVE_METADATA });
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    const answer = later(2);
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 51_000);
    node.currentTime = 70;
    fireEvent.seeking(node);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    node.currentTime = 40; // sigue avanzando con la URL vieja
    fireEvent.seeking(node);
    fireEvent.timeUpdate(node);
    fireEvent.error(node); // el 403 de la vieja: la nueva ya viene
    answer();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    node.currentTime = 0;
    fireEvent.timeUpdate(node); // la carga nueva empieza en 0: no cuenta
    expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", "0:40 de 2:00");
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(40); // la última, no la del momento de pedirla (70)
    expect(fetchMock).toHaveBeenCalledTimes(2);
    // El error ignorado no gastó el reintento: la URL nueva falla antes de `canplay` y pide otra.
    urls(3);
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(3)));
    node.currentTime = 0;
    fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowLeft" }); // antes de los metadatos
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(35);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    ["en hora", 20_000, 9_000, 10_500], // hasta 10 s antes de `expires_at`
    ["adelantado", -120_000, 4_000, 6_000], // nunca menos de 5 s
    ["atrasado", 600_000, 49_000, 51_000], // ni más de 50 s
  ])(
    "esperando datos con un reloj %s: otra URL solo si la vieja caduca",
    async (_, skew, before, after) => {
      const real = Date.now();
      replies.push(
        reply(200, { url: signedFor(1), expires_at: new Date(real + skew).toISOString() }),
      );
      urls(2);
      const { container } = show([voice()]);
      const node = media(container);
      play();
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
      vi.spyOn(Date, "now").mockReturnValue(real + before);
      fireEvent.waiting(node);
      await settle();
      expect(fetchMock).toHaveBeenCalledOnce();
      buffered(node, 30); // esperando dentro de lo cargado: también cuenta
      vi.spyOn(Date, "now").mockReturnValue(real + after);
      fireEvent.waiting(node);
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    },
  );

  it("si la URL nueva vuelve a fallar: «No se pudo reproducir» con «Descargar», y nada más", async () => {
    const one = voice();
    urls(1, 2);
    const { container } = show([one]);
    const node = media(container);
    // La firma caduca antes de los metadatos: play() se rechaza, pero la URL nueva vuelve a sonar.
    playMock.mockImplementationOnce(() =>
      Promise.reject(new DOMException("", "NotSupportedError")),
    );
    play();
    await waitFor(() => expect(node).toHaveAttribute("src"));
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    expect(playMock).toHaveBeenCalledTimes(2);
    fireEvent.error(node); // sin `canplay` en medio: el mismo episodio
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
    expect(container.querySelector("audio")).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    cleanup();
    show([one]); // en esta vista de la página ya no se intenta
    expect(screen.getByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("un almacén que suena un momento y falla cada 15 s: 3 reintentos y nunca más", async () => {
    const one = voice();
    urls(1, 2, 3, 4, 5, 6, 7, 8);
    const { container } = show([one]);
    const node = media(container);
    play();
    for (let n = 1; n <= 4; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      fireEvent.canPlay(node); // cada URL «funciona» un momento y vuelve a fallar
      advance(15_000);
      fireEvent.error(node);
    }
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    advance(600_000); // diez minutos después, ni otra petición ni un reproductor
    cleanup();
    show([one]);
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["el equipo durmió una hora (el monótono apenas avanza)", 12_000, 3_600_000, false],
    ["NTP atrasó el reloj de pared 5 h y la URL ya caducó", 50_000, -18_000_000, false],
    ["NTP atrasó el reloj de pared 5 h y la URL es joven", 15_000, -18_000_000, true],
    ["los dos relojes dicen justo 30 s", 30_000, 30_000, false], // ya no es joven
  ] as const)("%s: vieja si un reloj lo dice; joven solo si los dos", async (_, ms, wall, cap) => {
    advance(0);
    urls(1, 2, 3, 4, 5, 6);
    const { container } = show([voice()]);
    const node = media(container);
    Object.defineProperty(node, "buffered", { value: { length: 0 } });
    play();
    for (let n = 1; n <= 4; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      fireEvent.canPlay(node);
      advance(ms, wall);
      fireEvent.error(node); // vieja: caducó, no cuenta; joven: el almacén la rechaza
    }
    if (cap) {
      expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
      return expect(fetchMock).toHaveBeenCalledTimes(4); // un reloj atrasado no amplía el tope
    }
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(5)));
    fireEvent.canPlay(node);
    advance(ms, wall + 20_000); // 50 s (`freshFor`) en el monótono o en el de pared
    fireEvent.seeking(node); // vieja para un reloj: otra antes de que el almacén la rechace
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(6)));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("renovaciones seguidas (un reloj adelantado: valen 5 s): como mucho 5 URLs por minuto", async () => {
    const old = new Date(0).toISOString();
    for (let n = 1; n <= 6; n += 1)
      replies.push(reply(200, { url: signedFor(n), expires_at: old }));
    const { container } = show([voice()]);
    const node = media(container);
    Object.defineProperty(node, "buffered", { value: { length: 0 } });
    play();
    for (let n = 1; n <= 5; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      fireEvent.canPlay(node);
      advance(6_000);
      fireEvent.seeking(node);
    }
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("un audio largo usado 11 minutos: renueva cada 55 s, por error o al avanzar, sin rendirse", async () => {
    urls(...Array.from({ length: 14 }, (_, i) => i + 1));
    const { container } = show([voice()]);
    const node = media(container);
    Object.defineProperty(node, "buffered", { value: { length: 0 } });
    play();
    for (let n = 1; n <= 13; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      act(() => metadata(node, 900));
      fireEvent.canPlay(node);
      advance(55_000);
      node.currentTime = n * 50;
      if (n % 2)
        fireEvent.error(node); // el 403 de la URL caducada
      else fireEvent.seeking(node);
    }
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(14));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(playMock).toHaveBeenCalledTimes(14);
  });

  it.each([
    ["un 404 de la API", 404, { code: "NOT_FOUND" }],
    ["otro origen", 200, { url: "https://evil.example/x", expires_at: "x" }],
    ["un javascript:", 200, { url: "javascript:alert(1)", expires_at: "x" }],
  ])("%s: cae a «Descargar» sin poner nada en el audio", async (_, status, body) => {
    replies.push(reply(status, body));
    const { container } = show([voice()]);
    const node = media(container);
    play();
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(node).not.toHaveAttribute("src");
    expect(playMock).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("un solo audio suena a la vez", async () => {
    urls(1, 2);
    const { container } = show([voice(), voice()]);
    const [first, second] = [media(container, 0), media(container, 1)];
    play(0);
    await waitFor(() => expect(first).toHaveAttribute("src", signedFor(1)));
    play(0); // el segundo, el único que queda en «Reproducir»
    await waitFor(() => expect(second).toHaveAttribute("src", signedFor(2)));
    expect(HTMLMediaElement.prototype.pause).toHaveBeenCalledOnce();
    expect(vi.mocked(HTMLMediaElement.prototype.pause).mock.contexts[0]).toBe(first);
    expect(screen.getAllByRole("button", { name: "Pausar el audio" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: /^Reproducir el audio/ })).toHaveLength(1);
  });

  it("gana el último audio que la persona pulsó, no la última URL en llegar", async () => {
    const answer = later(1);
    urls(2);
    // Un audio que nunca sonó no avisa con `pause`: hay que olvidar que se quería oír.
    vi.mocked(HTMLMediaElement.prototype.pause).mockImplementation(() => {});
    const { container } = show([voice(), voice()]);
    const [first, second] = [media(container, 0), media(container, 1)];
    play(0);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    play(0); // el segundo (el primero aún espera su URL)
    await waitFor(() => expect(second).toHaveAttribute("src", signedFor(2)));
    answer();
    await waitFor(() => expect(first).toHaveAttribute("src", signedFor(1)));
    await settle();
    expect(vi.mocked(playMock).mock.contexts).toEqual([second]);
    expect(vi.mocked(HTMLMediaElement.prototype.pause).mock.contexts).not.toContain(second);
    expect(screen.getAllByRole("button", { name: "Pausar el audio" })).toHaveLength(1);
  });

  it("un `play` que la persona no pidió (teclas multimedia, o uno viejo) se pausa y no apaga al elegido", async () => {
    urls(1, 2);
    const { container } = show([voice(), voice()]);
    const [first, second] = [media(container, 0), media(container, 1)];
    const pause = vi.mocked(HTMLMediaElement.prototype.pause);
    fireEvent.play(first); // sin pulsar: ni URL ni «Pausar»
    expect(pause.mock.contexts).toEqual([first]);
    play(0);
    await waitFor(() => expect(first).toHaveAttribute("src", signedFor(1)));
    play(0); // el segundo
    await waitFor(() => expect(second).toHaveAttribute("src", signedFor(2)));
    pause.mockClear();
    fireEvent.play(first); // el `play` del primero llega tarde, después de pulsar el segundo
    expect(pause.mock.contexts).toEqual([first]);
    const [one, two] = screen.getAllByRole("button", { name: /^(Pausar|Reproducir) el audio/ });
    expect([one, two].map((b) => b!.getAttribute("aria-label"))).toEqual([
      "Reproducir el audio",
      "Pausar el audio",
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("un navegador sin Ogg/Opus: solo «Descargar», con su explicación y sin pedir nada", () => {
    codecs = (type) => (type === "audio/ogg; codecs=opus" ? "" : "maybe");
    const { container } = show([voice(), voice({ mime_type: "audio/mpeg" })]);
    expect(container).toHaveTextContent("Tu navegador no reproduce este audio.");
    expect(screen.getAllByRole("button", { name: /Descargar el archivo/ })).toHaveLength(1);
    expect(container.querySelectorAll("audio")).toHaveLength(1); // el MP3 sí se reproduce
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["AMR", STORE, { mime_type: "audio/amr" }],
    ["sin el origen del almacén", null, {}],
    ["un video", STORE, { kind: "VIDEO", mime_type: "video/mp4" }],
    ["un video aunque diga audio", STORE, { kind: "VIDEO", mime_type: "audio/mp4" }],
  ] as Array<[string, string | null, Partial<MessageAttachment>]>)(
    "%s: solo «Descargar», sin reproductor ni URL",
    (_, origin, changes) => {
      const { container } = show([voice(changes)], origin);
      expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
      expect(container.querySelector("audio")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it("antivirus PENDING, INFECTED o ERROR: su texto, nunca un reproductor ni una URL", () => {
    const scans = ["PENDING", "INFECTED", "ERROR"] as never[];
    const { container } = show(scans.map((scan) => voice({ scan_status: scan, available: false })));
    expect(container.querySelector("audio")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
