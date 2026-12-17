import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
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
const ROUTE = "/api/v1/o/acme/conversations/c9/attachments/a1/url/";
const SIGNED = "http://localhost:3900/crm-local/org/o1/message-media/x?X-Amz-Signature=abc";
const file = (changes: Partial<MessageAttachment> = {}) =>
  ({
    ...{ id: "a1", kind: "IMAGE", status: "DONE", mime_type: "image/jpeg" },
    ...{ size_bytes: 1_258_291, scan_status: "CLEAN", available: true, ...changes },
  }) as MessageAttachment;

let replies: Array<() => Promise<Response>>;
let fetchMock: ReturnType<typeof vi.fn>;
let opened: HTMLAnchorElement[];
const reply = (status: number, body: unknown) => async () =>
  new Response(JSON.stringify(body), { status });

beforeEach(() => {
  replies = [];
  fetchMock = vi.fn(async () => (replies.shift() ?? reply(500, { code: "X" }))());
  vi.stubGlobal("fetch", fetchMock);
  opened = [];
  // jsdom no navega: se captura el enlace temporal en vez de seguirlo.
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    opened.push(this);
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const show = (attachment: MessageAttachment) =>
  renderApp(
    <TenantProvider value={tenant}>
      <ul>
        <MediaFile conversationId="c9" attachment={attachment} />
      </ul>
    </TenantProvider>,
  );
const none = "img, audio, video, a, iframe, object, embed, source, track";

describe("MediaFile (F7-09a3)", () => {
  it.each([
    ["PENDING", "Recibiendo el archivo del canal…"],
    ["DOWNLOADING", "Recibiendo el archivo del canal…"],
    ["DONE", "Todavía no se puede abrir: primero tiene que pasar la revisión de seguridad."],
    ["FAILED", "No se pudo recibir el archivo. Pide al cliente que lo vuelva a enviar."],
    ["EXPIRED", "caducó en el canal antes de recibirlo."],
    ["PURGED", "Archivo eliminado por antigüedad"], // MEDIA-10
    ["constructor", "Archivo no disponible."],
    ["RARO", "Archivo no disponible."],
  ])("%s sin `available` se explica y nunca pide la URL", (status, text) => {
    // `available` es lo único que habilita la descarga, también si el estado dijera otra cosa
    const { container } = show(file({ status: status as never, available: false }));
    expect(container).toHaveTextContent(text);
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(screen.queryByRole("button")).toBeNull();
    expect(container.querySelector(none)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["PENDING", "primero tiene que pasar la revisión de seguridad."],
    ["INFECTED", "Bloqueado por seguridad: el antivirus encontró un virus en este archivo."],
    ["ERROR", "Bloqueado por seguridad: no se pudo revisar este archivo con el antivirus"],
    [null, "primero tiene que pasar la revisión de seguridad."],
  ])(
    "DONE con antivirus %s sin `available` lo explica y nunca pide la URL (F7-15)",
    (scan, text) => {
      const { container } = show(file({ scan_status: scan as never, available: false }));
      expect(container).toHaveTextContent(text);
      expect(screen.queryByRole("button")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["ENCRYPTED", "Bloqueado por seguridad: es un PDF con contraseña"],
    [
      "TYPE_NOT_ALLOWED",
      "este tipo de archivo no está permitido. De los documentos, solo se reciben PDF.",
    ],
    ["TYPE_MISMATCH", "este tipo de archivo no está permitido."],
    ["TOO_LARGE", "pasa del tamaño permitido (un PDF, hasta 16 MB)"],
    [null, "No se pudo recibir el archivo."],
    ["constructor", "No se pudo recibir el archivo."],
  ])("un PDF FAILED por %s dice por qué y nunca pide la URL (MEDIA-03)", (code, text) => {
    const pdf = { kind: "DOCUMENT", mime_type: null, size_bytes: null, scan_status: null } as const;
    const { container } = show(
      file({ ...pdf, status: "FAILED", failure_code: code as never, available: false }),
    );
    expect(container).toHaveTextContent(text);
    expect(screen.queryByRole("button")).toBeNull();
    expect(container.querySelector(none)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["IMAGE", "TOO_LARGE"],
    ["STICKER", "TYPE_NOT_ALLOWED"],
    ["AUDIO", "TYPE_MISMATCH"],
    ["VIDEO", "ENCRYPTED"],
  ])("un %s FAILED por %s sigue con el texto de siempre, sin hablar de PDF", (kind, code) => {
    const { container } = show(
      file({
        kind: kind as never,
        status: "FAILED",
        failure_code: code as never,
        available: false,
      }),
    );
    expect(container).toHaveTextContent(
      /^No se pudo recibir el archivo\. Pide al cliente que lo vuelva a enviar\.$/,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("un motivo de fallo en un estado que no es FAILED no cambia el texto (MEDIA-03)", () => {
    const { container } = show(
      file({ status: "DONE", scan_status: "PENDING", failure_code: "ENCRYPTED", available: false }),
    );
    expect(container).toHaveTextContent("primero tiene que pasar la revisión de seguridad.");
  });

  it("un PDF disponible: solo «Descargar» con su tipo y tamaño, nunca en línea (MEDIA-03)", async () => {
    replies.push(reply(200, { url: SIGNED, expires_at: "2026-11-13T10:00:00Z" }));
    const pdf = file({ kind: "DOCUMENT", mime_type: "application/pdf", size_bytes: 2_097_152 });
    const { container } = renderApp(
      <TenantProvider value={tenant}>
        <MediaOriginProvider origin="http://localhost:3900">
          <MediaFile conversationId="c9" attachment={pdf} />
        </MediaOriginProvider>
      </TenantProvider>,
    );
    expect(container.querySelector(none)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled(); // nada se pide antes de pulsar
    fireEvent.click(screen.getByRole("button", { name: "Descargar el archivo (PDF · 2 MB)" }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(String(fetchMock.mock.calls[0]![0])).toMatch(new RegExp(`${ROUTE}$`)); // sin `inline`
    expect(opened[0]!.rel).toBe("noopener noreferrer");
  });

  it("un veredicto en un estado que no es DONE no cambia el texto del estado", () => {
    const { container } = show(
      file({ status: "FAILED", scan_status: "INFECTED", available: false }),
    );
    expect(container).toHaveTextContent("No se pudo recibir el archivo.");
  });

  it("disponible: un GET al pulsar, un enlace temporal sin Referer y la URL en ningún sitio", async () => {
    replies.push(reply(200, { url: SIGNED, expires_at: "2026-11-13T10:00:00Z" }));
    const { container, client } = show(file());
    const button = screen.getByRole("button", { name: "Descargar el archivo (JPEG · 1.2 MB)" });
    expect(container).toHaveTextContent("JPEG · 1.2 MB");
    expect(fetchMock).not.toHaveBeenCalled(); // nada antes de pulsar
    fireEvent.click(button);
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [[url, init]] = fetchMock.mock.calls as [[string, RequestInit]];
    expect(String(url)).toBe(ROUTE);
    expect(init).toMatchObject({ method: "GET" });
    const link = opened[0]!;
    expect(link.href).toBe(SIGNED);
    expect(link.target).toBe("_blank"); // un error del almacén no reemplaza el CRM
    expect(link.rel).toBe("noopener noreferrer");
    expect(link.referrerPolicy).toBe("no-referrer");
    expect(link.isConnected).toBe(false);
    expect(container.querySelector(none)).toBeNull();
    const attributes = [...container.querySelectorAll("*")].flatMap((el) => [...el.attributes]);
    expect(attributes.map((attribute) => attribute.value).join(" ")).not.toContain("X-Amz");
    expect(container.textContent).not.toContain("X-Amz");
    await waitFor(() => expect(button).toHaveTextContent("Descargar"));
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    for (const mutation of client.getMutationCache().getAll()) {
      expect(mutation.state.data).toBeUndefined();
    }
    expect(
      JSON.stringify(
        client
          .getMutationCache()
          .getAll()
          .map((m) => m.state),
      ),
    ).not.toContain("X-Amz");
  });

  it("dos pulsaciones mientras se pide son una sola petición", async () => {
    let release: (value: Response) => void = () => {};
    replies.push(() => new Promise((resolve) => (release = resolve)));
    show(file());
    const button = screen.getByRole("button", { name: /Descargar el archivo/ });
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent("Abriendo…"));
    expect(button).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(button);
    fireEvent.click(button);
    release(new Response(JSON.stringify({ url: SIGNED, expires_at: "x" }), { status: 200 }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("un 404 dice solo que no se puede abrir ahora; volver a pulsar vuelve a pedir", async () => {
    replies.push(reply(404, { code: "NOT_FOUND", detail: "a1" }));
    replies.push(reply(200, { url: SIGNED, expires_at: "x" }));
    show(file());
    fireEvent.click(screen.getByRole("button", { name: /Descargar el archivo/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      /^No se pudo abrir el archivo ahora\. Vuelve a intentarlo en unos segundos\.$/,
    );
    expect(opened).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Descargar el archivo/ }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("una URL que no es http(s) no se abre", async () => {
    replies.push(reply(200, { url: "javascript:alert(1)", expires_at: "x" }));
    show(file());
    fireEvent.click(screen.getByRole("button", { name: /Descargar el archivo/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No se pudo abrir el archivo");
    expect(opened).toHaveLength(0);
  });

  it("un 401 lo resuelve la sesión: sin aviso aquí", async () => {
    replies.push(reply(401, { code: "NOT_AUTHENTICATED" }));
    show(file());
    const button = screen.getByRole("button", { name: /Descargar el archivo/ });
    fireEvent.click(button);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(button).toHaveTextContent("Descargar"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(opened).toHaveLength(0);
  });

  it("sin tipo ni tamaño: solo «Descargar»; un archivo pequeño en KB", () => {
    const { container } = show(file({ mime_type: null, size_bytes: null }));
    expect(screen.getByRole("button", { name: "Descargar" })).toBeVisible();
    expect(container.querySelector("span")).toBeNull();
    cleanup();
    show(file({ mime_type: "audio/ogg", size_bytes: 20_480 }));
    expect(
      screen.getByRole("button", { name: "Descargar el archivo (OGG · 20 kB)" }),
    ).toBeVisible();
  });
});

// MEDIA-01: la imagen en línea. Cada caso usa su propio adjunto: uno que cae a «Descargar» no se
// vuelve a pedir en línea en esta vista de la página (estado del módulo).
const STORE = "http://localhost:3900";
let watchers: Array<{ see: IntersectionObserverCallback; on: boolean }>;
const appear = (index = 0) =>
  act(() => {
    const watcher = watchers.filter((one) => one.on)[index]!;
    watcher.see([{ isIntersecting: true } as IntersectionObserverEntry], {} as never);
  });
let ids = 0;
const image = (changes: Partial<MessageAttachment> = {}) => file({ id: `i${++ids}`, ...changes });
const route = (attachment: MessageAttachment) =>
  `/api/v1/o/acme/conversations/c9/attachments/${attachment.id}/url/?disposition=inline`;
const signedFor = (n: number) => `${STORE}/crm-local/org/o1/message-media/x?X-Amz-Signature=s${n}`;
const inline = (...attachments: MessageAttachment[]) =>
  renderApp(
    <TenantProvider value={tenant}>
      <MediaOriginProvider origin={STORE}>
        {attachments.map((one) => (
          <MediaFile key={one.id} conversationId="c9" attachment={one} />
        ))}
      </MediaOriginProvider>
    </TenantProvider>,
  );

describe("MediaFile en línea (MEDIA-01)", () => {
  beforeEach(() => {
    watchers = [];
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        private watcher: { see: IntersectionObserverCallback; on: boolean };
        constructor(see: IntersectionObserverCallback) {
          this.watcher = { see, on: true };
          watchers.push(this.watcher);
        }
        observe() {}
        disconnect() {
          this.watcher.on = false;
        }
      },
    );
    // jsdom no trae los métodos de `<dialog>`: se refleja `open`.
    Object.assign(HTMLDialogElement.prototype, {
      showModal(this: HTMLDialogElement) {
        this.open = true;
      },
      close(this: HTMLDialogElement) {
        this.open = false;
        this.dispatchEvent(new Event("close"));
      },
    });
  });

  it("pide la URL inline solo al verse, una por imagen visible, y la usa sin Referer", async () => {
    const [first, second] = [image(), image({ kind: "STICKER", mime_type: "image/webp" })];
    replies.push(reply(200, { url: signedFor(1), expires_at: "x" }));
    const { container, client } = inline(first, second);
    expect(fetchMock).not.toHaveBeenCalled(); // nada antes de verse
    expect(container.querySelectorAll('[aria-busy="true"]')).toHaveLength(2);
    expect(screen.queryByRole("status")).toBeNull(); // ninguna región viva por imagen
    expect(screen.queryByRole("button", { name: /Descargar/ })).toBeNull();
    appear(0);
    const picture = await screen.findByRole("img", { name: "Imagen del cliente" });
    expect(fetchMock).toHaveBeenCalledOnce(); // la otra sigue sin verse
    expect(String(fetchMock.mock.calls[0]![0])).toBe(route(first));
    expect(picture).toHaveAttribute("src", signedFor(1));
    expect(picture).toHaveAttribute("referrerpolicy", "no-referrer");
    expect(picture).toHaveAttribute("decoding", "async");
    expect(container.textContent).not.toContain("X-Amz");
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    const states = client
      .getMutationCache()
      .getAll()
      .map((m) => m.state);
    expect(JSON.stringify(states)).not.toContain("X-Amz");
  });

  it.each([
    ["sin el origen del almacén", null, {}],
    ["un audio AMR", STORE, { kind: "AUDIO", mime_type: "audio/amr" }],
    ["un video aunque diga imagen", STORE, { kind: "VIDEO", mime_type: "image/jpeg" }],
    ["un GIF", STORE, { mime_type: "image/gif" }],
    ["un SVG", STORE, { mime_type: "image/svg+xml" }],
  ] as Array<[string, string | null, Partial<MessageAttachment>]>)(
    "%s: «Descargar», como siempre, sin pedir nada",
    (_, origin, changes) => {
      renderApp(
        <TenantProvider value={tenant}>
          <MediaOriginProvider origin={origin}>
            <MediaFile conversationId="c9" attachment={image(changes)} />
          </MediaOriginProvider>
        </TenantProvider>,
      );
      expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
      expect(watchers).toHaveLength(0);
      expect(screen.queryByRole("img")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it.each(["PENDING", "INFECTED", "ERROR"])(
    "antivirus %s: su texto, nunca una imagen ni una URL",
    (scan) => {
      const { container } = inline(image({ scan_status: scan as never, available: false }));
      expect(container.querySelector(none)).toBeNull();
      expect(container.textContent).not.toBe("");
      expect(watchers).toHaveLength(0);
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it("el visor: a pantalla completa con «Descargar» y «Cerrar»; el foco vuelve", async () => {
    replies.push(reply(200, { url: signedFor(1), expires_at: "x" }));
    inline(image());
    appear();
    const thumb = await screen.findByRole("button", {
      name: "Ver la imagen del cliente en grande",
    });
    fireEvent.click(thumb);
    const viewer = await screen.findByRole("dialog", { name: "Imagen del cliente" });
    expect(viewer).toHaveProperty("open", true);
    expect(within(viewer).getByRole("img", { name: "Imagen del cliente" })).toHaveAttribute(
      "src",
      signedFor(1),
    );
    expect(within(viewer).getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
    fireEvent.click(within(viewer).getByRole("button", { name: "Cerrar" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(thumb).toHaveFocus();
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("un error de carga pide otra URL una sola vez; otro, «Descargar» para toda la vista", async () => {
    const one = image();
    replies.push(reply(200, { url: signedFor(1), expires_at: "x" }));
    replies.push(reply(200, { url: signedFor(2), expires_at: "x" }));
    inline(one);
    appear();
    fireEvent.click(await screen.findByRole("button", { name: /en grande/ }));
    const twins = await screen.findAllByRole("img", { name: "Imagen del cliente" });
    expect(twins).toHaveLength(2);
    // miniatura y visor fallan en el mismo turno (antes de pintar): un solo pedido
    act(() => twins.forEach((twin) => twin.dispatchEvent(new Event("error"))));
    await waitFor(() => expect(screen.getAllByRole("img")[0]).toHaveAttribute("src", signedFor(2)));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fireEvent.error(screen.getAllByRole("img")[0]!);
    expect(await screen.findByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
    expect(screen.queryByRole("img")).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    cleanup();
    inline(one); // montarla otra vez no vuelve a pedir: un 403 no repite peticiones
    expect(screen.getByRole("button", { name: /Descargar el archivo/ })).toBeVisible();
    expect(watchers.filter((one) => one.on)).toHaveLength(0);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("si el visor se rinde, el foco pasa a «Descargar» (no al documento)", async () => {
    replies.push(reply(200, { url: signedFor(1), expires_at: "x" }));
    replies.push(reply(200, { url: signedFor(2), expires_at: "x" }));
    inline(image());
    appear();
    fireEvent.click(await screen.findByRole("button", { name: /en grande/ }));
    const viewer = await screen.findByRole("dialog", { name: "Imagen del cliente" });
    within(viewer).getByRole("button", { name: "Cerrar" }).focus();
    fireEvent.error(within(viewer).getByRole("img"));
    await waitFor(() =>
      expect(within(viewer).getByRole("img")).toHaveAttribute("src", signedFor(2)),
    );
    fireEvent.error(within(viewer).getByRole("img"));
    const download = await screen.findByRole("button", { name: /Descargar el archivo/ });
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(download).toHaveFocus());
  });

  it.each([
    ["un 404 de la API", reply(404, { code: "NOT_FOUND" })],
    ["una URL de otro origen", reply(200, { url: "https://evil.example/x.jpg", expires_at: "x" })],
    ["una URL javascript:", reply(200, { url: "javascript:alert(1)", expires_at: "x" })],
  ])("%s: «Descargar» sin imagen ni reintento", async (_, answer) => {
    replies.push(answer);
    inline(image());
    appear();
    const download = await screen.findByRole("button", { name: /Descargar el archivo/ });
    expect(download).toBeVisible();
    expect(download).not.toHaveFocus(); // el foco no estaba aquí: no se lo roba
    expect(screen.queryByRole("img")).toBeNull();
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});

// MEDIA-05: lo que envió el equipo. La ruta la elige `sent` (la dirección del mensaje): la del
// mensaje para un saliente, la de los adjuntos para un entrante; nunca la otra.
describe("MediaFile saliente (MEDIA-05)", () => {
  const SENT = "/api/v1/o/acme/conversations/c9/messages/";
  const out = (attachment: MessageAttachment, origin: string | null = STORE) =>
    renderApp(
      <TenantProvider value={tenant}>
        <MediaOriginProvider origin={origin}>
          <MediaFile conversationId="c9" attachment={attachment} sent />
        </MediaOriginProvider>
      </TenantProvider>,
    );
  const asked = () => fetchMock.mock.calls.map((call) => String(call[0]));

  beforeEach(() => {
    watchers = [];
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        private watcher = { see: (() => {}) as IntersectionObserverCallback, on: true };
        constructor(see: IntersectionObserverCallback) {
          this.watcher.see = see;
          watchers.push(this.watcher);
        }
        observe() {}
        disconnect() {
          this.watcher.on = false;
        }
      },
    );
  });

  it("lo enviado y eliminado por antigüedad se explica y nunca pide la URL (MEDIA-10)", () => {
    const { container } = out(image({ status: "PURGED", available: false }));
    expect(container).toHaveTextContent(/^Archivo eliminado por antigüedad$/);
    expect(screen.queryByRole("button")).toBeNull();
    expect(container.querySelector(none)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("la imagen enviada se pide en línea por la ruta del mensaje, sin Referer", async () => {
    const sent = image();
    replies.push(reply(200, { url: signedFor(7), expires_at: "x" }));
    const { client } = out(sent);
    appear();
    const picture = await screen.findByRole("img", { name: "Imagen enviada" });
    expect(asked()).toEqual([`${SENT}${sent.id}/file/url/?disposition=inline`]);
    expect(picture).toHaveAttribute("referrerpolicy", "no-referrer");
    expect(screen.getByRole("button", { name: "Ver en grande la imagen enviada" })).toBeVisible();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
  });

  it("el PDF enviado: «Abrir», nunca en línea, por la ruta del mensaje y sin Referer", async () => {
    replies.push(reply(200, { url: SIGNED, expires_at: "x" }));
    const pdf = image({ kind: "DOCUMENT", mime_type: "application/pdf", size_bytes: 2_097_152 });
    const { container } = out(pdf);
    expect(container.querySelector(none)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Abrir el archivo enviado (PDF · 2 MB)" }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(asked()).toEqual([`${SENT}${pdf.id}/file/url/`]);
    expect(opened[0]!.rel).toBe("noopener noreferrer");
    expect(opened[0]!.referrerPolicy).toBe("no-referrer");
    expect(screen.getByRole("button")).toHaveTextContent("Abrir");
  });

  it("sin el origen del almacén, la imagen enviada solo se abre (producción, hasta #1374)", async () => {
    replies.push(reply(200, { url: SIGNED, expires_at: "x" }));
    const sent = image();
    const { container } = out(sent, null);
    expect(container.querySelector(none)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Abrir el archivo enviado/ }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(asked()).toEqual([`${SENT}${sent.id}/file/url/`]);
  });

  it("un audio enviado (aún no existe, MEDIA-06b) nunca va al reproductor de lo recibido", () => {
    vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
    const { container } = out(image({ kind: "AUDIO", mime_type: "audio/ogg" }));
    expect(container.querySelector(none)).toBeNull();
    expect(screen.getAllByRole("button")).toHaveLength(1); // solo «Abrir», sin reproductor
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("un entrante nunca pide la ruta del mensaje", async () => {
    replies.push(reply(200, { url: signedFor(8), expires_at: "x" }));
    const received = image();
    inline(received);
    appear();
    await screen.findByRole("img", { name: "Imagen del cliente" });
    expect(asked()).toEqual([route(received)]);
    expect(asked().join(" ")).not.toContain("/messages/");
  });
});
