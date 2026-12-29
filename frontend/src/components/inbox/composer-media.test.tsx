import { cleanup, configure, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { Conversation, Message, SelfContext } from "@/lib/api/model";
import { hangPosts, mockApi, renderApp } from "@/test-utils";

import { Inbox } from "./inbox";

// F7-09b3: adjuntar una imagen o un PDF desde el cuadro de redacción (`POST …/media/`, F7-09b2).
const BASE = "/api/v1/o/acme/conversations";
const MEDIA = `POST ${BASE}/1/media/`;
const tenant: SelfContext = {
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  membership_id: "m1",
  mfa: { required: false, missing: false },
  roles: [],
  permissions: ["conversations.view", "messages.send"].map((code) => ({
    code,
    scopes: ["ORGANIZATION" as const],
  })),
};
const rosa = {
  ...{ id: "1", number: "CONV-00001", status: "OPEN", attention_mode: "HUMAN" },
  ...{ assignee_kind: "UNASSIGNED", assigned_user_id: null, assigned_team_id: null },
  ...{ contact: { id: "c1", display_name: "Rosa Díaz" } },
  ...{
    channel: {
      id: "ch1",
      platform: "SANDBOX",
      name: "Sandbox",
      text_max: 4096,
      text_unit: "CHARACTERS",
      accepts_media: true,
    },
  },
  ...{ last_message_at: "2026-11-04T15:30:00Z", last_inbound_at: null, version: 1 },
  ...{ last_message_preview: null, last_message_direction: null },
} as unknown as Conversation;
const outbound = (id: string, type: string, body: string, changes: Partial<Message> = {}) =>
  ({
    ...{ id, direction: "OUTBOUND", sender_type: "USER", sender_user_id: "u1" },
    ...{ message_type: type, body, client_message_id: `cm-${id}`, delivery_status: "QUEUED" },
    ...{ created_at: "2026-11-04T16:00:00Z", sent_at: null, delivered_at: null },
    ...{ read_at: null, failed_at: null, provider_error_code: null, attachment: null },
    ...changes,
  }) as Message;

type Reply = { status: number; body?: unknown };
function server(media: () => Reply, stored: Message[] = [], chat: Conversation = rosa) {
  const api = mockApi({
    [`GET ${BASE}/`]: { status: 200, body: { results: [chat], next: null } },
    [`GET ${BASE}/1/`]: { status: 200, body: chat },
    [`GET ${BASE}/1/messages/`]: () => ({
      status: 200,
      body: { results: [...stored].reverse(), next: null },
    }),
    [MEDIA]: () => {
      const reply = media();
      if (reply.status === 202) stored.push(reply.body as Message); // 200: el ya guardado
      return reply;
    },
  });
  // Lo que salió en cada subida: el formulario tal cual lo arma el cliente generado.
  const forms = () =>
    api.mock.calls
      .filter(([url, init]) => String(url).endsWith("/1/media/") && init?.method === "POST")
      .map(([, init]) => init!.body as FormData);
  return { api, forms };
}
const show = () =>
  renderApp(
    <TenantProvider value={tenant}>
      <Inbox />
    </TenantProvider>,
  );
const openChat = async () => {
  fireEvent.click(await screen.findByRole("button", { name: /Rosa Díaz/ }));
  await screen.findByRole("heading", { level: 2 });
};
const pdf = (name = "cotizacion.pdf", size = 1_258_291) => {
  const file = new File(["%PDF-1.7"], name, { type: "application/pdf" });
  Object.defineProperty(file, "size", { value: size });
  return file;
};
const attach = async (file: File) => {
  await screen.findByRole("button", { name: "Adjuntar imagen o PDF" });
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  fireEvent.change(input, { target: { files: [file] } });
};
const caption = () => screen.findByRole("textbox", { name: "Pie de foto (opcional)" });
const send = (name = "Enviar") => fireEvent.click(screen.getByRole("button", { name }));
const pause = () => new Promise((resolve) => setTimeout(resolve, 550)); // pasado `SETTLE`

configure({ asyncUtilTimeout: 4000 });
vi.setConfig({ testTimeout: 15_000 });
beforeEach(() => {
  document.cookie = "csrftoken=token-de-prueba";
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("adjuntar desde el cuadro de redacción (F7-09b3)", () => {
  it("un PDF sin pie de foto sale sin el campo `caption` y queda como documento en cola", async () => {
    const s = server(() => ({ status: 202, body: outbound("s1", "DOCUMENT", "Documento") }));
    show();
    await openChat();
    await attach(pdf());
    // El adjunto se ve con su nombre y tamaño; el texto pasa a ser el pie de foto (opcional).
    const box = await caption();
    expect(screen.getByText("cotizacion.pdf")).toBeVisible();
    expect(box).toHaveAccessibleDescription(/Adjunto: cotizacion\.pdf, 1[.,]2 MB/);
    expect(screen.getByText(/de 1024 caracteres/)).toBeInTheDocument();
    send();
    await waitFor(() => expect(s.forms()).toHaveLength(1));
    const form = s.forms()[0]!;
    expect(form.has("caption")).toBe(false); // la ruta responde 400 a `caption=""`
    expect((form.get("file") as File).name).toBe("cotizacion.pdf");
    expect(form.get("client_message_id")).toMatch(/^[0-9a-f-]{36}$/);
    const log = await screen.findByRole("list", { name: "Mensajes" });
    const bubble = (await within(log).findByText("En cola")).closest("li")!;
    expect(bubble).toHaveTextContent(/^Documento/);
    expect(bubble.textContent?.match(/Documento/g)).toHaveLength(1); // la etiqueta no se repite
    await screen.findByRole("textbox", { name: "Responder al cliente" }); // el adjunto se quitó
    expect(screen.queryByText("cotizacion.pdf")).toBeNull();
  });

  it("un pie de solo espacios no viaja", async () => {
    const s = server(() => ({ status: 202, body: outbound("s1", "DOCUMENT", "Documento") }));
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "   " } });
    send();
    await waitFor(() => expect(s.forms()).toHaveLength(1));
    expect(s.forms()[0]!.has("caption")).toBe(false);
  });

  it("el pie cuenta cada salto de línea como dos (CRLF) y los emojis como dos unidades", async () => {
    server(() => ({ status: 500 }));
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "🐶".repeat(512) } }); // 1024 unidades
    expect(screen.getByRole("button", { name: "Enviar" })).toBeEnabled();
    fireEvent.change(await caption(), { target: { value: "🐶".repeat(513) } });
    expect(screen.getByRole("button", { name: "Enviar" })).toBeDisabled();
    fireEvent.change(await caption(), { target: { value: `${"a".repeat(1023)}\n` } }); // 1025 con el CRLF
    expect(screen.getByRole("button", { name: "Enviar" })).toBeDisabled();
  });

  it("los topes exactos se adjuntan (5 MB una imagen, 10 MB un PDF)", async () => {
    server(() => ({ status: 500 }));
    show();
    await openChat();
    await attach(pdf("limite.pdf", 10 << 20));
    expect(await caption()).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Quitar el archivo" }));
    const png = new File(["x"], "limite.png", { type: "image/png" });
    Object.defineProperty(png, "size", { value: 5 << 20 });
    await attach(png);
    expect(await caption()).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("otro archivo con el mismo pie es otro intento: otro id", async () => {
    let reply: Reply = { status: 500, body: { code: "INTERNAL_ERROR" } };
    const s = server(() => reply);
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Quitar el archivo" }));
    await attach(pdf("otra.pdf"));
    reply = { status: 202, body: outbound("s1", "DOCUMENT", "Su cotización") };
    send(); // quitar el archivo deja de ser un reintento
    await waitFor(() => expect(s.forms()).toHaveLength(2));
    const [first, second] = s.forms();
    expect(second!.get("caption")).toBe("Su cotización");
    expect(second!.get("client_message_id")).not.toBe(first!.get("client_message_id"));
  });

  it("sin respuesta en 120 s se libera y reintenta con el id; al volver, el pie pide confirmación (UX-INBOX-04c)", async () => {
    const s = server(() => ({ status: 500, body: { code: "INTERNAL_ERROR" } }));
    const posts = () => s.api.mock.calls.filter(([, init]) => init?.method === "POST");
    const net = hangPosts(s.api);
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await waitFor(() => expect(net.waits).toEqual([120_000]));
    net.expire(); // la subida no respondió: el archivo y el id se quedan
    await screen.findByRole("alert");
    send("Reintentar");
    await waitFor(() => expect(s.forms()).toHaveLength(2));
    const [first, again] = s.forms().map((form) => form.get("client_message_id"));
    expect(again).toBe(first);
    fireEvent.click(screen.getByRole("button", { name: "Volver a las conversaciones" }));
    await waitFor(() => expect(screen.queryByRole("heading", { level: 2 })).toBeNull());
    await openChat();
    const box = await screen.findByRole("textbox", { name: /Responder/ });
    expect(box).toHaveValue("Su cotización"); // el archivo no se guarda: queda el pie
    send("Enviando…");
    fireEvent.keyDown(box, { key: "Enter" });
    expect(posts()).toHaveLength(2); // con la subida en curso no sale otro
    net.expire();
    await waitFor(() => expect(box).not.toHaveAttribute("readonly"));
    send(); // el archivo pudo llegar: el primer toque solo avisa
    expect(await screen.findByText(/se enviará solo el texto, sin archivo/)).toBeVisible();
    expect(posts()).toHaveLength(2);
    await pause();
    send();
    await waitFor(() => expect(posts()).toHaveLength(3));
    expect(JSON.parse(String(posts()[2]![1]!.body)).client_message_id).not.toBe(first);
  });

  it("un reintento idéntico que el servidor ya guardó deja una sola burbuja (UX-INBOX-04c)", async () => {
    const stored: Message[] = [];
    const id = () => String(s.forms()[0]!.get("client_message_id"));
    const mine = () => outbound("s1", "DOCUMENT", "Su cotización", { client_message_id: id() });
    const s = server(() => ({ status: 200, body: mine() }), stored);
    const net = hangPosts(s.api);
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await waitFor(() => expect(net.waits).toEqual([120_000]));
    stored.push(mine()); // el servidor lo guardó; la respuesta no llegó
    net.expire();
    expect(await screen.findByText(/Puede que el archivo ya se haya enviado/)).toBeVisible();
    net.answer();
    send("Reintentar"); // el mismo archivo y el mismo id: sin confirmar
    await waitFor(() => expect(s.forms()).toHaveLength(2));
    expect(s.forms()[1]!.get("client_message_id")).toBe(id());
    const box = await screen.findByRole("textbox", { name: /Responder/ });
    await waitFor(() => expect(box).toHaveValue(""));
    const log = await screen.findByRole("list", { name: "Mensajes" });
    expect(within(log).getAllByText("Su cotización")).toHaveLength(1);
    expect(screen.queryByText(/Puede que el archivo/)).toBeNull();
  });

  it("tras un archivo vencido, otro texto, otro archivo o volver piden confirmar otra vez (UX-INBOX-04c)", async () => {
    const s = server(() => ({ status: 500 }));
    const posts = () => s.api.mock.calls.filter(([, init]) => init?.method === "POST");
    const net = hangPosts(s.api);
    const hint = /Si pulsas «Enviar» otra vez/;
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await waitFor(() => expect(net.waits).toEqual([120_000]));
    net.expire();
    const warning = await screen.findByText(/Puede que el archivo ya se haya enviado/);
    expect(warning).toHaveAttribute("role", "status"); // se anuncia sin interrumpir
    fireEvent.click(screen.getByRole("button", { name: "Quitar el archivo" }));
    send(); // solo avisa
    expect(await screen.findByText(/se enviará solo el texto, sin archivo/)).toBeVisible();
    const box = await screen.findByRole("textbox", { name: /Responder/ });
    fireEvent.change(box, { target: { value: "Su cotización." } });
    expect(screen.queryByText(hint)).toBeNull(); // otro texto: otra confirmación
    await pause();
    send();
    await screen.findByText(hint);
    await attach(pdf("otra.pdf"));
    expect(screen.queryByText(hint)).toBeNull(); // otro archivo, también
    await pause();
    send();
    expect(await screen.findByText(/se enviará como mensaje nuevo/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Quitar el archivo" }));
    await pause();
    send();
    await screen.findByText(/se enviará solo el texto/); // lo mismo que habrá al volver
    fireEvent.click(screen.getByRole("button", { name: "Volver a las conversaciones" }));
    await waitFor(() => expect(screen.queryByRole("heading", { level: 2 })).toBeNull());
    await openChat();
    expect(await screen.findByText(/Puede que el archivo ya se haya enviado/)).toBeVisible();
    expect(screen.queryByText(hint)).toBeNull(); // al volver, también
    send();
    await screen.findByText(hint);
    expect(posts()).toHaveLength(1); // nada salió sin confirmar
    await pause();
    send();
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(JSON.parse(String(posts()[1]![1]!.body)).body).toBe("Su cotización.");
  });

  it("tras un archivo vencido, un pie más largo con el mismo archivo y un doble toque piden confirmar (UX-INBOX-04c)", async () => {
    let reply: Reply = { status: 409, body: { code: "CLIENT_MESSAGE_ID_TAKEN" } };
    const s = server(() => reply);
    const net = hangPosts(s.api);
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await waitFor(() => expect(net.waits).toEqual([120_000]));
    net.expire();
    await screen.findByText(/Puede que el archivo ya se haya enviado/);
    net.answer();
    send("Reintentar"); // idéntico: el mismo id; si choca, sigue dudoso
    await waitFor(() => expect(s.forms()).toHaveLength(2));
    const first = s.forms()[0]!.get("client_message_id");
    expect(await screen.findByRole("alert")).toHaveTextContent(/primera parte ya se haya enviado/);
    expect(screen.getByText(/Puede que el archivo ya se haya enviado/)).toBeVisible();
    fireEvent.change(await caption(), { target: { value: "Su cotización, con delivery" } });
    send();
    send(); // doble toque: el segundo no confirma
    expect(await screen.findByText(/se enviará como mensaje nuevo/)).toBeVisible();
    await pause();
    expect(s.forms().map((form) => form.get("client_message_id"))).toEqual([first, first]);
    reply = { status: 202, body: outbound("s2", "DOCUMENT", "Su cotización, con delivery") };
    send(); // ahora sí: otro id, con su archivo
    await waitFor(() => expect(s.forms()).toHaveLength(3));
    expect(s.forms()[2]!.get("client_message_id")).not.toBe(first);
  });

  it.each([502, 504, 520, 524])(
    "un %i del proxy sin `code` es dudoso: el idéntico lleva su id; otro pie pide confirmar (UX-INBOX-04d)",
    async (status) => {
      let reply: Reply = { status };
      const s = server(() => reply);
      show();
      await openChat();
      await attach(pdf());
      fireEvent.change(await caption(), { target: { value: "Su cotización" } });
      send();
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "El servidor no confirmó si se envió.",
      );
      expect(screen.getByText(/Puede que el archivo ya se haya enviado/)).toBeVisible();
      send("Reintentar"); // idéntico: sin confirmar, con el mismo id
      await waitFor(() => expect(s.forms()).toHaveLength(2));
      const [first, again] = s.forms().map((form) => form.get("client_message_id"));
      expect(again).toBe(first);
      await screen.findByRole("alert");
      fireEvent.change(await caption(), { target: { value: "Su cotización, con delivery" } });
      send();
      expect(await screen.findByText(/se enviará como mensaje nuevo/)).toBeVisible();
      expect(s.forms()).toHaveLength(2);
      reply = { status: 202, body: outbound("s1", "DOCUMENT", "Su cotización, con delivery") };
      await pause();
      send();
      await waitFor(() => expect(s.forms()).toHaveLength(3));
      expect(s.forms()[2]!.get("client_message_id")).not.toBe(first);
    },
  );

  it.each([
    [503, { code: "MEDIA_SCAN_UNAVAILABLE" }, "No se pudo revisar el archivo con el antivirus"],
    [502, { code: "INTERNAL_ERROR" }, "Algo salió mal de nuestro lado"],
    [503, undefined, "Algo salió mal de nuestro lado"],
  ])(
    "un %i con %j no es dudoso: otro pie sale sin confirmar (UX-INBOX-04d)",
    async (status, body, said) => {
      let reply: Reply = { status, body };
      const s = server(() => reply);
      show();
      await openChat();
      await attach(pdf());
      fireEvent.change(await caption(), { target: { value: "Su cotización" } });
      send();
      expect(await screen.findByRole("alert")).toHaveTextContent(said);
      expect(screen.queryByText(/Puede que el archivo/)).toBeNull();
      fireEvent.change(await caption(), { target: { value: "Otra cotización" } });
      reply = { status: 202, body: outbound("s1", "DOCUMENT", "Otra cotización") };
      send();
      await waitFor(() => expect(s.forms()).toHaveLength(2));
      const [first, second] = s.forms().map((form) => form.get("client_message_id"));
      expect(second).not.toBe(first);
    },
  );

  it("un archivo dudoso que vuelve rechazado se quita, pero el pie que queda pide confirmar (UX-INBOX-04d)", async () => {
    let reply: Reply = { status: 504 };
    const s = server(() => reply);
    const posts = () => s.api.mock.calls.filter(([, init]) => init?.method === "POST");
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    await screen.findByText(/Puede que el archivo ya se haya enviado/);
    reply = { status: 422, body: { code: "MEDIA_INFECTED" } };
    send("Reintentar");
    await waitFor(() => expect(screen.queryByText("cotizacion.pdf")).toBeNull()); // se quitó
    expect(screen.getByText(/Puede que el archivo ya se haya enviado/)).toBeVisible(); // sigue dudoso
    send();
    expect(await screen.findByText(/se enviará solo el texto, sin archivo/)).toBeVisible();
    expect(posts()).toHaveLength(2);
    await pause();
    send();
    await waitFor(() => expect(posts()).toHaveLength(3));
    expect(JSON.parse(String(posts()[2]![1]!.body)).client_message_id).not.toBe(
      s.forms()[0]!.get("client_message_id"),
    );
  });

  it("una imagen con pie de foto lo envía tal cual; solo espacios no cuenta como pie", async () => {
    const s = server(() => ({ status: 202, body: outbound("s1", "IMAGE", "Collar rojo") }));
    show();
    await openChat();
    const photo = new File(["\xff\xd8\xff"], "collar.jpg", { type: "image/jpeg" });
    await attach(photo);
    fireEvent.change(await caption(), { target: { value: "   " } });
    expect(screen.getByRole("button", { name: "Enviar" })).toBeEnabled(); // el archivo basta
    fireEvent.change(await caption(), { target: { value: "Collar rojo" } });
    send();
    await waitFor(() => expect(s.forms()).toHaveLength(1));
    expect(s.forms()[0]!.get("caption")).toBe("Collar rojo");
    const log = await screen.findByRole("list", { name: "Mensajes" });
    const text = await within(log).findByText("Collar rojo");
    expect(text.closest("p")).not.toHaveClass("italic"); // el pie es texto de quien envía
    expect(text.closest("li")).toHaveTextContent(/^Imagen/);
  });

  it.each([
    ["un GIF", new File(["GIF89a"], "perro.gif", { type: "image/gif" }), "Solo se pueden enviar"],
    [
      "una imagen de más de 5 MB",
      (() => {
        const big = new File(["x"], "foto.png", { type: "image/png" });
        Object.defineProperty(big, "size", { value: (5 << 20) + 1 });
        return big;
      })(),
      "El archivo es demasiado grande",
    ],
    ["un PDF de más de 10 MB", pdf("grande.pdf", (10 << 20) + 1), "El archivo es demasiado grande"],
  ])("%s no se adjunta y se explica sin subir nada", async (_name, file, text) => {
    const s = server(() => ({ status: 500 }));
    show();
    await openChat();
    await attach(file);
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.queryByRole("textbox", { name: "Pie de foto (opcional)" })).toBeNull();
    expect(screen.getByRole("button", { name: "Enviar" })).toBeDisabled();
    expect(s.forms()).toHaveLength(0);
  });

  it.each([
    [413, { code: "MEDIA_TOO_LARGE" }, "demasiado grande"],
    [413, undefined, "demasiado grande"], // el tope del proxy responde sin el `code` de la API
    [415, { code: "MEDIA_TYPE_NOT_ALLOWED" }, "Solo se pueden enviar"],
    [415, undefined, "Solo se pueden enviar"],
    [422, { code: "MEDIA_INFECTED" }, "El antivirus encontró un virus en este archivo"],
    [422, { code: "MEDIA_TOO_COMPLEX" }, "demasiado complejo para que el antivirus lo revise"],
    // F7b-16: el canal dejó de admitir adjuntos después de abrir el chat
    [409, { code: "MEDIA_NOT_SUPPORTED_BY_CHANNEL" }, "Este canal todavía no admite adjuntos"],
    [400, { code: "CAPTION_NOT_SUPPORTED_BY_CHANNEL" }, "no admite pie de foto"], // MEDIA-07
  ])("un %i quita el archivo y se explica, sin «Reintentar»", async (status, body, text) => {
    const s = server(() => ({ status, body }));
    show();
    await openChat();
    await attach(pdf());
    fireEvent.change(await caption(), { target: { value: "Su cotización" } });
    send();
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.queryByText("cotizacion.pdf")).toBeNull();
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    // El texto queda como respuesta: enviarlo ya no es un medio.
    expect(await screen.findByRole("textbox", { name: "Responder al cliente" })).toHaveValue(
      "Su cotización",
    );
    expect(s.forms()).toHaveLength(1);
  });

  it.each([
    [411, { code: "LENGTH_REQUIRED" }, "no llegó completo"],
    [411, undefined, "no llegó completo"],
    [409, { code: "WINDOW_CLOSED" }, "Ya pasó la ventana de atención"],
    [429, { code: "RATE_LIMITED" }, "Demasiados intentos"],
    [503, { code: "MEDIA_SCAN_UNAVAILABLE" }, "No se pudo revisar el archivo con el antivirus"],
  ])(
    "un %i se explica por su código y «Reintentar» reutiliza el id",
    async (status, body, text) => {
      let reply: Reply = { status, body };
      const s = server(() => reply);
      show();
      await openChat();
      await attach(pdf());
      send();
      expect(await screen.findByRole("alert")).toHaveTextContent(text);
      expect(screen.queryByText("En cola")).toBeNull(); // el pendiente se quitó
      expect(screen.getByText("cotizacion.pdf")).toBeVisible(); // el adjunto se conserva
      reply = { status: 202, body: outbound("s1", "DOCUMENT", "Documento") };
      send("Reintentar");
      await waitFor(() => expect(s.forms()).toHaveLength(2));
      const [first, second] = s.forms();
      expect(second!.get("client_message_id")).toBe(first!.get("client_message_id"));
    },
  );

  it("el clip siempre abre el selector: ya no hay un envío sin antivirus que lo apague", async () => {
    server(() => ({ status: 202, body: outbound("s1", "DOCUMENT", "Documento") }));
    show();
    await openChat();
    const clip = screen.getByRole("button", { name: "Adjuntar imagen o PDF" });
    expect(clip).not.toHaveAttribute("aria-disabled", "true");
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    const opened = vi.spyOn(input, "click");
    fireEvent.click(clip);
    expect(opened).toHaveBeenCalledOnce();
  });

  it("la burbuja de un medio saliente muestra su clase y su estado de entrega", async () => {
    server(
      () => ({ status: 500 }),
      [
        outbound("m1", "DOCUMENT", "Documento", { delivery_status: "DELIVERED" }),
        outbound("m2", "IMAGE", "Foto del pedido", { delivery_status: "READ" }),
        outbound("m3", "IMAGE", "Imagen", {
          ...{ delivery_status: "FAILED", provider_error_code: "MEDIA_NOT_SCANNED" },
        }),
      ],
    );
    show();
    await openChat();
    const log = await screen.findByRole("list", { name: "Mensajes" });
    const [document_, image, failed] = await within(log).findAllByRole("listitem");
    expect(document_).toHaveTextContent(/^Documento.*Entregado$/);
    expect(document_).not.toHaveTextContent("todavía no se puede mostrar");
    expect(document_).toHaveClass("bg-accent");
    expect(image).toHaveTextContent(/^ImagenFoto del pedido.*Leído$/);
    expect(failed).toHaveTextContent("No se pudo enviar");
    expect(failed).toHaveTextContent("El archivo no se envió: aún no pasó el antivirus.");
    expect(log.querySelector("img, a, iframe, object, embed")).toBeNull();
  });
});

// MEDIA-07: Instagram y Messenger envían imagen y PDF por la Attachment Upload API, sin pie de foto.
const social = (platform: string, changes: object = {}) =>
  ({
    ...rosa,
    channel: {
      ...{ id: "ch2", platform, name: "Cuenta", text_max: 1000, text_unit: "BYTES" },
      ...{ accepts_media: true, accepts_caption: false },
      ...changes,
    },
  }) as unknown as Conversation;

describe("Instagram y Messenger (MEDIA-07)", () => {
  it.each(["INSTAGRAM", "MESSENGER"])(
    "en %s el clip aparece y el archivo sale solo; lo escrito queda para después",
    async (platform) => {
      const reply = () => ({ status: 202, body: outbound("s1", "IMAGE", "Imagen") });
      const s = server(reply, [], social(platform));
      show();
      await openChat();
      fireEvent.change(await screen.findByRole("textbox", { name: "Responder al cliente" }), {
        target: { value: "Aquí va la foto" },
      });
      await attach(new File(["\xff\xd8\xff"], "foto.jpg", { type: "image/jpeg" }));
      expect(await screen.findByText(/no admite pie de foto: el archivo sale solo/)).toBeVisible();
      expect(screen.queryByRole("textbox")).toBeNull(); // sin pie de foto que escribir
      send();
      await waitFor(() => expect(s.forms()).toHaveLength(1));
      expect(s.forms()[0]!.has("caption")).toBe(false);
      expect((s.forms()[0]!.get("file") as File).name).toBe("foto.jpg");
      expect(await screen.findByRole("textbox", { name: "Responder al cliente" })).toHaveValue(
        "Aquí va la foto",
      );
      expect(screen.queryByText("foto.jpg")).toBeNull();
    },
  );

  it("con pie de foto (MEDIA-07b), el texto va con el archivo y sale como un segundo mensaje", async () => {
    const reply = () => ({ status: 202, body: outbound("s1", "IMAGE", "Imagen") });
    const s = server(reply, [], social("INSTAGRAM", { accepts_caption: true }));
    show();
    await openChat();
    fireEvent.change(await screen.findByRole("textbox", { name: "Responder al cliente" }), {
      target: { value: "Aquí va la foto" },
    });
    await attach(new File(["\xff\xd8\xff"], "foto.jpg", { type: "image/jpeg" }));
    expect(await screen.findByText(/sale como un segundo mensaje/)).toBeVisible();
    send();
    await waitFor(() => expect(s.forms()).toHaveLength(1));
    expect(s.forms()[0]!.get("caption")).toBe("Aquí va la foto");
  });

  it("sin medios en el canal no hay clip", async () => {
    server(() => ({ status: 500 }), [], social("MESSENGER", { accepts_media: false }));
    show();
    await openChat();
    await screen.findByRole("textbox", { name: "Responder al cliente" });
    expect(screen.queryByRole("button", { name: "Adjuntar imagen o PDF" })).toBeNull();
  });
});
