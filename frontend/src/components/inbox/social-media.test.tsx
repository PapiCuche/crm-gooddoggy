import { cleanup, configure, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { Conversation, Message, MessageAttachment, SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { Inbox } from "./inbox";
import { MediaOriginProvider } from "./media-origin";

// MEDIA-04b: la foto, el audio, el video y el PDF que manda el cliente por Instagram o Messenger
// se ven en la burbuja con los mismos componentes que en WhatsApp (`MediaFile`, `MediaImage`,
// `MediaAudio`): la URL firmada solo del origen del almacén, sin `Referer`, y solo lo `available`.
const LIST = "GET /api/v1/o/acme/conversations/";
const DETAIL = "GET /api/v1/o/acme/conversations/1/";
const MESSAGES = "GET /api/v1/o/acme/conversations/1/messages/";
const SIGN = (id: string) =>
  `GET /api/v1/o/acme/conversations/1/attachments/${id}/url/?disposition=inline`;
const STORE = "http://127.0.0.1:3900";
const SIGNED = (id: string) => `${STORE}/crm-local/org/o1/message-media/${id}?X-Amz-Signature=s`;
const tenant: SelfContext = {
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  membership_id: "m1",
  mfa: { required: false, missing: false },
  roles: [],
  permissions: [{ code: "conversations.view", scopes: [] }],
};
const convo = (platform: "INSTAGRAM" | "MESSENGER") =>
  ({
    ...{ id: "1", number: "CONV-00001", status: "OPEN", attention_mode: "HUMAN" },
    ...{ assignee_kind: "UNASSIGNED", assigned_user_id: null, assigned_team_id: null },
    ...{ contact: { id: "c1", display_name: "Cliente de Instagram" } },
    ...{ channel: { id: "ch1", platform, name: "Tienda", text_max: 1000, text_unit: "BYTES" } },
    ...{ last_message_at: "2026-11-04T15:30:00Z", last_inbound_at: "2026-11-04T15:30:00Z" },
    ...{ last_message_preview: "Imagen recibida", last_message_direction: "INBOUND", version: 1 },
  }) as unknown as Conversation;
const file = (id: string, kind: string, mime: string, changes: Partial<MessageAttachment> = {}) =>
  ({
    ...{ id, kind, status: "DONE", mime_type: mime, size_bytes: 2048, scan_status: "CLEAN" },
    ...{ available: true, failure_code: null, inline: kind !== "DOCUMENT", ...changes },
  }) as MessageAttachment;
const said = (id: string, type: string, body: string, attachment: MessageAttachment | null) =>
  ({
    ...{ id, direction: "INBOUND", sender_type: "CONTACT", sender_user_id: null },
    ...{ message_type: type, body, client_message_id: null, delivery_status: null },
    ...{ created_at: "2026-11-04T15:30:00Z", sent_at: null, delivered_at: null, read_at: null },
    ...{ failed_at: null, attachment },
  }) as Message;

configure({ asyncUtilTimeout: 4000 });
vi.setConfig({ testTimeout: 15_000 });

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const show = (platform: "INSTAGRAM" | "MESSENGER", messages: Message[], routes = {}) => {
  const api = mockApi({
    [LIST]: { status: 200, body: { results: [convo(platform)], next: null } },
    [DETAIL]: { status: 200, body: convo(platform) },
    [MESSAGES]: { status: 200, body: { results: messages, next: null } },
    ...routes,
  });
  renderApp(
    <TenantProvider value={tenant}>
      <MediaOriginProvider origin={STORE}>
        <Inbox />
      </MediaOriginProvider>
    </TenantProvider>,
  );
  return api;
};
const open = async () => {
  fireEvent.click(await screen.findByRole("button", { name: /Cliente de Instagram/ }));
  const heading = await screen.findByRole("heading", { level: 2 });
  await waitFor(() => expect(document.querySelector('li[data-id="m1"]')).not.toBeNull());
  return heading;
};
// La burbuja de un mensaje del chat (la vista previa de la lista dice la misma frase).
const bubble = (id: string) => document.querySelector<HTMLElement>(`li[data-id="${id}"]`)!;
const calls = (api: ReturnType<typeof mockApi>) => api.mock.calls.map(([url]) => String(url));

describe("Inbox, medios de Instagram y Messenger (MEDIA-04b)", () => {
  it.each([
    ["INSTAGRAM", "text-channel-instagram"],
    ["MESSENGER", "text-channel-messenger"],
  ] as const)(
    "en %s la foto se ve, el audio se escucha y el PDF se descarga",
    async (net, tone) => {
      const api = show(
        net,
        [
          said("m1", "IMAGE", "Imagen recibida", file("a1", "IMAGE", "image/jpeg")),
          said("m2", "AUDIO", "Audio recibido", file("a2", "AUDIO", "audio/mp4")),
          said("m3", "DOCUMENT", "Archivo recibido", file("a3", "DOCUMENT", "application/pdf")),
        ],
        { [SIGN("a1")]: { status: 200, body: { url: SIGNED("a1"), expires_at: "x" } } },
      );
      const heading = await open();
      // El color de la red solo en su icono, con su nombre en texto (UX-INBOX-01).
      expect(heading.parentElement!.parentElement!.querySelector(`svg.${tone}`)).not.toBeNull();
      const image = await within(bubble("m1")).findByRole("img");
      expect(image).toHaveAttribute("src", SIGNED("a1"));
      expect(image).toHaveAttribute("referrerpolicy", "no-referrer");
      expect(bubble("m1")).toHaveTextContent(/^Imagen/); // su rótulo de medio
      const audio = bubble("m2");
      expect(within(audio).getByRole("button", { name: /^Reproducir el audio/ })).toBeVisible();
      expect(audio.querySelector("audio")).not.toHaveAttribute("src"); // nada hasta pulsar
      const pdf = bubble("m3");
      expect(
        within(pdf).getByRole("button", { name: /^Descargar el archivo \(PDF/ }),
      ).toBeVisible();
      expect(pdf.querySelector("img, audio, video, iframe, object, embed")).toBeNull();
      expect(calls(api).filter((url) => url.includes("/attachments/"))).toEqual([
        SIGN("a1").slice(4),
      ]);
    },
  );

  it("una URL firmada de otro origen nunca va a un `src`: queda «Descargar»", async () => {
    show("INSTAGRAM", [said("m1", "IMAGE", "Imagen recibida", file("a9", "IMAGE", "image/png"))], {
      [SIGN("a9")]: { status: 200, body: { url: "https://evil.example/x.png", expires_at: "x" } },
    });
    await open();
    const li = bubble("m1");
    expect(await within(li).findByRole("button", { name: /^Descargar el archivo/ })).toBeVisible();
    expect(li.querySelector("img")).toBeNull();
  });

  it("lo infectado, sin revisar o que no se pudo bajar nunca se ofrece ni pide la URL", async () => {
    const api = show("MESSENGER", [
      said("m1", "DOCUMENT", "Archivo recibido", {
        ...file("a1", "DOCUMENT", "application/pdf"),
        ...{ scan_status: "INFECTED", available: false },
      }),
      said("m2", "IMAGE", "Imagen recibida", {
        ...file("a2", "IMAGE", "image/jpeg"),
        ...{ scan_status: "PENDING", available: false },
      }),
      said("m3", "AUDIO", "Audio recibido", {
        ...file("a3", "AUDIO", "audio/ogg"),
        ...{ status: "EXPIRED", mime_type: null, scan_status: null, available: false },
      }),
    ]);
    await open();
    expect(bubble("m1")).toHaveTextContent("Bloqueado por seguridad");
    expect(bubble("m2")).toHaveTextContent("primero tiene que pasar la revisión");
    expect(bubble("m3")).toHaveTextContent("caducó en el canal");
    const panel = bubble("m1").parentElement!;
    expect(panel.querySelector("img, audio, video, a")).toBeNull();
    expect(within(panel).queryByRole("button", { name: /Descargar|Reproducir/ })).toBeNull();
    expect(calls(api).join(" ")).not.toContain("/attachments/");
  });

  it("con texto, el texto manda y su foto se ve debajo; sin ver al cliente, nada", async () => {
    show(
      "INSTAGRAM",
      [
        said("m1", "TEXT", "mira este collar", file("a1", "IMAGE", "image/jpeg")),
        { ...said("m2", "TEXT", "x", file("a2", "IMAGE", "image/jpeg")), body: null },
        { ...said("m3", "TEXT", "y", file("a3", "IMAGE", "image/jpeg")), direction: "OUTBOUND" },
      ] as Message[],
      { [SIGN("a1")]: { status: 200, body: { url: SIGNED("a1"), expires_at: "x" } } },
    );
    await open();
    const li = bubble("m1");
    expect(li).not.toHaveClass("bg-surface-raised"); // un texto, no una frase fija
    expect(await within(li).findByRole("img")).toHaveAttribute("src", SIGNED("a1"));
    expect(bubble("m2")).toHaveTextContent("Sin permiso para ver el contenido de este mensaje.");
    expect(bubble("m2").querySelector("img, button")).toBeNull();
    expect(bubble("m3").querySelector("img, button")).toBeNull(); // saliente: no es un recibido
    await waitFor(() => expect(document.querySelectorAll("img")).toHaveLength(1));
  });
});
