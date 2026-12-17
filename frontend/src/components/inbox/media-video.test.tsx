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
const clip = (changes: Partial<MessageAttachment> = {}) =>
  ({
    ...{ id: `m${++ids}`, kind: "VIDEO", status: "DONE", mime_type: "video/mp4", inline: true },
    ...{ size_bytes: 2_097_152, scan_status: "CLEAN", available: true, ...changes },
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
const settle = () => act(() => new Promise((done) => setTimeout(done, 0)));
const fetched = () => fetchMock.mock.calls.map(([url]) => String(url));
let now: number;
const advance = (ms: number) => {
  now += ms;
  vi.spyOn(performance, "now").mockReturnValue(now);
  vi.spyOn(Date, "now").mockReturnValue(now);
};

beforeEach(() => {
  replies = [];
  now = 1_000_000;
  advance(0);
  fetchMock = vi.fn(async () => (replies.shift() ?? reply(500, { code: "X" }))());
  vi.stubGlobal("fetch", fetchMock);
  codecs = () => "maybe";
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockImplementation((type) => codecs(type));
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
const element = (container: HTMLElement) => {
  const node = container.querySelector("video")!;
  Object.defineProperty(node, "currentTime", { value: 0, writable: true });
  Object.defineProperty(node, "buffered", { value: { length: 0 }, configurable: true });
  return node;
};
const play = () => fireEvent.click(screen.getByRole("button", { name: "Reproducir el video" }));
const failedText = "No se pudo reproducir. Descárgalo.";

describe("MediaVideo (MEDIA-09)", () => {
  it("nada se pide hasta pulsar; luego una URL inline del almacén, solo en el elemento", async () => {
    const one = clip();
    urls(1);
    const { container, client } = show([one]);
    const node = element(container);
    expect(node).not.toBeVisible();
    expect(node).not.toHaveAttribute("src");
    expect(node).not.toHaveAttribute("autoplay");
    for (const name of ["controls", "playsinline", "disableremoteplayback"])
      expect(node).toHaveAttribute(name);
    expect(node).toHaveAttribute("preload", "none");
    fireEvent.error(node); // sin URL todavía: no es una firma caducada
    fireEvent.seeking(node);
    await settle();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(HTMLMediaElement.prototype.canPlayType).toHaveBeenCalledWith(
      'video/mp4; codecs="avc1.42E01E, mp4a.40.2"',
    );
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    expect(node).toBeVisible();
    expect(screen.queryByRole("button", { name: "Reproducir el video" })).toBeNull();
    expect(fetched()).toEqual([route(one)]);
    expect(playMock).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: /Descargar el archivo \(MP4/ })).toBeVisible();
    expect(container.textContent).not.toContain("X-Amz");
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    const states = client
      .getMutationCache()
      .getAll()
      .map((m) => m.state);
    expect(JSON.stringify(states)).not.toContain("X-Amz");
  });

  it.each([
    ["sin `inline` en la API (MEDIA_INLINE_VIDEO apagado)", STORE, { inline: false }],
    ["un 3GP", STORE, { mime_type: "video/3gpp" }],
    ["sin el origen del almacén en la CSP", null, {}],
    ["sin `available`", STORE, { available: false }],
  ] as const)("%s: ningún reproductor ni petición", async (_case, origin, changes) => {
    const { container } = show([clip(changes)], origin);
    expect(container.querySelector("video")).toBeNull();
    expect(screen.queryByRole("button", { name: "Reproducir el video" })).toBeNull();
    await settle();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("un navegador sin H.264/AAC: solo «Descargar», con su explicación y sin pedir nada", async () => {
    codecs = () => "";
    const { container } = show([clip()]);
    expect(container.querySelector("video")).toBeNull();
    expect(screen.getByText("Tu navegador no reproduce este video. Descárgalo.")).toBeVisible();
    expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
    await settle();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["de otro origen", "https://evil.example/x"],
    ["javascript:", "javascript:alert(1)"],
  ])("una URL %s nunca llega al elemento: «Descargar»", async (_case, url) => {
    replies.push(reply(200, { url, expires_at: "x" }));
    const one = clip();
    const { container } = show([one]);
    play();
    expect(await screen.findByRole("alert")).toHaveTextContent(failedText);
    expect(container.querySelector("video")).toBeNull();
    expect(screen.getByRole("button", { name: /Descargar el archivo/ })).not.toHaveFocus();
    cleanup(); // ese adjunto ya no se pide en línea en esta vista de la página
    show([one]);
    expect(screen.getByText(failedText)).toBeVisible();
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("un error de la API: «Descargar», sin reproducir", async () => {
    replies.push(reply(404, { code: "NOT_FOUND" }));
    show([clip()]);
    play();
    expect(await screen.findByRole("alert")).toHaveTextContent(failedText);
    expect(playMock).not.toHaveBeenCalled();
  });

  it("caduca al avanzar: otra URL, la misma posición, sigue si se veía; un reintento por episodio", async () => {
    urls(1, 2, 3);
    const { container } = show([clip()]);
    const node = element(container);
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    fireEvent.loadedMetadata(node);
    fireEvent.canPlay(node);
    node.currentTime = 70;
    Object.defineProperty(node, "error", { value: { code: 2 }, configurable: true });
    fireEvent.pause(node); // un error no es pausar
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    node.currentTime = 0;
    fireEvent.loadedMetadata(node);
    expect(node.currentTime).toBe(70);
    expect(playMock).toHaveBeenCalledTimes(2);
    screen.getByRole("button", { name: /Descargar el archivo/ }).focus(); // el foco, dentro
    fireEvent.error(node); // otra vez, sin datos entre medias: se rinde
    expect(await screen.findByRole("alert")).toHaveTextContent(failedText);
    expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toHaveFocus();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("en pausa, la URL nueva no lo arranca; sin permiso del navegador (NotAllowedError), tampoco", async () => {
    urls(1, 2);
    const { container } = show([clip()]);
    const node = element(container);
    playMock.mockImplementationOnce(() => Promise.reject(new DOMException("x", "NotAllowedError")));
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    await settle();
    fireEvent.canPlay(node);
    fireEvent.error(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    expect(playMock).toHaveBeenCalledOnce();
  });

  it("una URL vieja: avanzar fuera de lo cargado pide otra antes (WebKit no avisa con `error`)", async () => {
    urls(1, 2);
    const { container } = show([clip()]);
    const node = element(container);
    Object.defineProperty(node, "buffered", {
      value: { length: 1, start: () => 0, end: () => 30 },
    });
    play();
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(1)));
    fireEvent.canPlay(node);
    node.currentTime = 70;
    fireEvent.seeking(node); // fresca: nada
    advance(51_000);
    node.currentTime = 20;
    fireEvent.seeking(node); // vieja, pero ya cargado: nada
    await settle();
    expect(fetchMock).toHaveBeenCalledOnce();
    node.currentTime = 70;
    fireEvent.seeking(node);
    await waitFor(() => expect(node).toHaveAttribute("src", signedFor(2)));
    node.currentTime = 0;
    fireEvent.loadedMetadata(node);
    expect(node.currentTime).toBe(70);
  });

  it("renovaciones seguidas: como mucho 5 URLs por minuto, luego «Descargar»", async () => {
    for (let n = 1; n <= 6; n += 1)
      // ya caducadas al llegar: valen 5 s (el mínimo)
      replies.push(reply(200, { url: signedFor(n), expires_at: new Date(now).toISOString() }));
    const { container } = show([clip()]);
    const node = element(container);
    play();
    for (let n = 1; n <= 5; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      advance(6_000);
      fireEvent.waiting(node);
    }
    expect(await screen.findByRole("alert")).toHaveTextContent(failedText);
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("un almacén que falla cada poco tras reproducir: 3 reintentos con URL joven y nunca más", async () => {
    urls(1, 2, 3, 4, 5);
    const { container } = show([clip()]);
    const node = element(container);
    play();
    for (let n = 1; n <= 4; n += 1) {
      await waitFor(() => expect(node).toHaveAttribute("src", signedFor(n)));
      fireEvent.canPlay(node); // un momento con datos cierra el episodio
      advance(15_000);
      fireEvent.error(node);
    }
    expect(await screen.findByRole("alert")).toHaveTextContent(failedText);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });
});
