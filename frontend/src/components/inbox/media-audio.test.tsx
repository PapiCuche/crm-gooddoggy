import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { MessageAttachment, SelfContext } from "@/lib/api/model";
import { renderApp } from "@/test-utils";

import { MediaFile } from "./media-file";
import { MediaOriginProvider } from "./media-origin";

const tenant: SelfContext = {
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  membership_id: "m1",
  mfa: { required: false, missing: false },
  roles: [],
  permissions: [{ code: "conversations.view", scopes: [] }],
};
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
const urls = (...n: number[]) =>
  n.forEach((one) => replies.push(reply(200, { url: signedFor(one), expires_at: "x" })));

beforeEach(() => {
  replies = [];
  fetchMock = vi.fn(async () => (replies.shift() ?? reply(500, { code: "X" }))());
  vi.stubGlobal("fetch", fetchMock);
  codecs = () => "probably";
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockImplementation((type) => codecs(type));
  playMock = vi.fn(function (this: HTMLMediaElement) {
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(playMock as never);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    this.dispatchEvent(new Event("pause"));
  });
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
const fetched = () => fetchMock.mock.calls.map(([url]) => String(url));

describe("MediaAudio (MEDIA-02)", () => {
  it("no pide la URL hasta pulsar reproducir; luego una inline, del almacén y en ningún otro sitio", async () => {
    const one = voice();
    urls(1);
    const { container, client } = show([one]);
    const node = media(container);
    expect(node).toHaveAttribute("preload", "none");
    expect(node).not.toHaveAttribute("src");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("slider", { name: "Posición del audio" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Descargar/ })).toBeNull(); // en el menú
    play();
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
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(playMock).toHaveBeenCalledTimes(2);
  });

  it("pulsar otra vez mientras se pide no pide otra URL; un error sin URL no pide nada", async () => {
    let answer!: () => void;
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((done) => {
          answer = () => done(new Response(JSON.stringify({ url: signedFor(1), expires_at: "x" })));
        }),
    );
    const { container } = show([voice()]);
    const node = media(container);
    fireEvent.error(node); // nada cargado todavía: no es una firma caducada
    expect(fetchMock).not.toHaveBeenCalled();
    play();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce()); // la petición, en curso
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    play();
    act(() => answer());
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(screen.queryByRole("alert")).toBeNull();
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
    for (const [label, rate] of [
      ["1.5×", 1.5],
      ["2×", 2],
      ["1×", 1],
    ] as const) {
      fireEvent.click(screen.getByRole("button", { name: /^Velocidad/ }));
      expect(screen.getByRole("button", { name: `Velocidad ${label}` })).toHaveTextContent(label);
      expect([node.playbackRate, node.defaultPlaybackRate]).toEqual([rate, rate]);
    }
  });

  it("una duración Infinity oculta el total y la barra", async () => {
    urls(1);
    const { container } = show([voice()]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src"));
    act(() => metadata(node, Infinity));
    expect(container).toHaveTextContent("0:00");
    expect(container.textContent).not.toContain("/");
    expect(screen.getByRole("slider")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Pausar el audio" })).toBeVisible();
  });

  it("«Descargar» queda en el menú de la burbuja", () => {
    show([voice()]);
    const more = screen.getByRole("button", { name: "Más opciones del audio" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /Descargar el archivo \(OGG/ })).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("caduca al avanzar después de 60 s: otra URL, la misma posición y sigue; dos veces", async () => {
    const one = voice();
    urls(1, 2, 3);
    const { container } = show([one]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    fireEvent.click(screen.getByRole("button", { name: /Velocidad/ })); // 1.5×
    for (const [at, n] of [
      [70, 2],
      [110, 3],
    ] as const) {
      node.currentTime = at; // el avance pide un Range con la firma caducada: 403
      fireEvent.error(node);
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      node.currentTime = 0; // la carga nueva empieza desde cero
      act(() => metadata(node, 120));
      expect(node.currentTime).toBe(at);
      fireEvent.canPlay(node);
    }
    expect(fetched()).toEqual([route(one), route(one), route(one)]);
    expect(playMock).toHaveBeenCalledTimes(3); // sigue sonando tras cada URL nueva
    expect(node.defaultPlaybackRate).toBe(1.5); // la velocidad sobrevive a la recarga
    expect(screen.getByRole("button", { name: "Pausar el audio" })).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("en pausa, el reintento restaura la posición sin ponerlo a sonar", async () => {
    urls(1, 2);
    const { container } = show([voice()]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src"));
    act(() => metadata(node, 120));
    fireEvent.canPlay(node);
    fireEvent.click(screen.getByRole("button", { name: "Pausar el audio" }));
    node.currentTime = 90;
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    act(() => metadata(node, 120));
    expect(node.currentTime).toBe(90);
    expect(playMock).toHaveBeenCalledOnce();
  });

  it("si la URL nueva vuelve a fallar: «No se pudo reproducir» con «Descargar», y nada más", async () => {
    const one = voice();
    urls(1, 2);
    const { container } = show([one]);
    const node = media(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src"));
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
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

  it("un almacén roto no repite peticiones: como mucho 5 URLs por montaje", async () => {
    urls(1, 2, 3, 4, 5, 6);
    const { container } = show([voice()]);
    const node = media(container);
    play();
    for (let n = 1; n <= 5; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      fireEvent.canPlay(node); // cada URL «funciona» un momento y vuelve a fallar
      fireEvent.error(node);
    }
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo reproducir.");
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it.each([
    ["un 404 de la API", () => replies.push(reply(404, { code: "NOT_FOUND" }))],
    [
      "otro origen",
      () => replies.push(reply(200, { url: "https://evil.example/x", expires_at: "x" })),
    ],
    [
      "un javascript:",
      () => replies.push(reply(200, { url: "javascript:alert(1)", expires_at: "x" })),
    ],
  ])("%s: cae a «Descargar» sin poner nada en el audio", async (_, given) => {
    given();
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

  it.each(["PENDING", "INFECTED", "ERROR"])(
    "antivirus %s: su texto, nunca un reproductor ni una URL",
    (scan) => {
      const { container } = show([voice({ scan_status: scan as never, available: false })]);
      expect(container.querySelector("audio")).toBeNull();
      expect(screen.queryByRole("button")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );
});
