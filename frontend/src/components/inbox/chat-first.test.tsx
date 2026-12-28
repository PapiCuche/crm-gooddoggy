import { readFileSync } from "node:fs";

import { cleanup, configure, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { Conversation, Message, SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { Inbox } from "./inbox";

// UX-INBOX-07: el chat primero. jsdom no mide ni aplica Tailwind: aquí se fija la estructura (la
// rejilla, las regiones, el orden y lo que cada pieza dice); las medidas reales, en el navegador.
configure({ asyncUtilTimeout: 4000 });
vi.setConfig({ testTimeout: 15_000 });

const BASE = "/api/v1/o/acme/conversations";
const tenant: SelfContext = {
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  membership_id: "m1",
  mfa: { required: false, missing: false },
  roles: [],
  permissions: [
    ...["conversations.view", "contacts.view"].map((code) => ({ code, scopes: [] })),
    { code: "messages.send", scopes: ["ORGANIZATION" as const] },
  ],
};
const rosa = {
  ...{ id: "1", number: "CONV-00001", status: "OPEN", attention_mode: "HUMAN", version: 1 },
  ...{ assignee_kind: "UNASSIGNED", assigned_user_id: null, assigned_team_id: null },
  ...{ contact: { id: "c1", display_name: "Rosa María Díaz" }, assignment_version: 1 },
  channel: {
    ...{ id: "ch1", platform: "WHATSAPP", name: "Tienda Lima", text_max: 4096 },
    ...{ text_unit: "CHARACTERS", accepts_media: true },
  },
  ...{ last_message_at: "2026-11-05T12:00:00Z", last_inbound_at: "2026-11-05T12:00:00Z" },
  ...{ last_message_preview: "Hola", last_message_direction: "INBOUND" },
} as unknown as Conversation;
const message = (id: string, changes: Partial<Message> = {}) =>
  ({
    ...{ id, direction: "INBOUND", sender_type: "CONTACT", sender_user_id: null },
    ...{ message_type: "TEXT", body: `texto ${id}`, client_message_id: null },
    ...{ delivery_status: null, created_at: "2026-11-04T12:00:00Z", sent_at: null },
    ...{ delivered_at: null, read_at: null, failed_at: null, ...changes },
  }) as Message;
const ours = { direction: "OUTBOUND", sender_type: "USER", sender_user_id: "u1" } as const;
// Del más antiguo al más reciente: dos del cliente seguidos, dos nuestros, una nota y otro día.
const chat = [
  message("m1", { body: "Hola" }),
  message("m2", { body: "¿Tienen collares?", created_at: "2026-11-04T12:01:00Z" }),
  message("m3", { ...ours, body: "Sí, hay", delivery_status: "READ" }),
  message("m4", { ...ours, body: "¿Qué talla?", delivery_status: "DELIVERED" }),
  message("m5", { direction: "INTERNAL", message_type: "NOTE", sender_type: "USER" }),
  message("m6", { body: "M, gracias", created_at: "2026-11-05T12:00:00Z" }),
  message("m7", { body: "Ahora", created_at: new Date().toISOString() }),
].toReversed(); // la API los da del más nuevo al más antiguo
const serve = (messages: Message[] = chat) =>
  mockApi({
    [`GET ${BASE}/`]: { status: 200, body: { results: [rosa], next: null } },
    [`GET ${BASE}/1/`]: { status: 200, body: rosa },
    [`GET ${BASE}/1/messages/`]: { status: 200, body: { results: messages, next: null } },
  });
const show = () =>
  renderApp(
    <TenantProvider value={tenant}>
      <Inbox />
    </TenantProvider>,
  );
// `wide`: los anchos que «cumple» `matchMedia` (p. ej. 1536 para el cliente junto al chat).
const screenOf = (wide: number) =>
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: Number(/min-width: (\d+)px/.exec(query)?.[1] ?? Infinity) <= wide,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
const open = async () => {
  fireEvent.click(await screen.findByRole("button", { name: /Rosa María Díaz/ }));
  return screen.findByRole("heading", { level: 2, name: "Rosa María Díaz" });
};
const bubble = (text: string) =>
  within(screen.getByRole("list", { name: "Mensajes" }))
    .getByText(text)
    .closest("li")!;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("el chat primero (UX-INBOX-07)", () => {
  it("dos paneles a toda la altura bajo la barra, sin el bloque del título encima", async () => {
    serve();
    show();
    const name = await open();
    const list = screen.getByRole("region", { name: "Conversaciones" });
    const pane = screen.getByRole("region", { name: "Conversación" });
    const page = list.closest("section:not([aria-label])")!;
    expect(page).toHaveClass(
      "lg:grid",
      "lg:h-[calc(100dvh-var(--shell-bar)-2*var(--shell-pad))]",
      "lg:grid-cols-[minmax(17rem,20rem)_minmax(0,1fr)]",
      "lg:grid-rows-[auto_minmax(0,1fr)]",
    );
    // la lista se desplaza sola; el chat ocupa las dos filas de la derecha
    expect(list).toHaveClass("lg:row-start-2", "lg:min-h-0", "lg:overflow-y-auto");
    expect(pane).toHaveClass("lg:col-start-2", "lg:row-span-2", "lg:row-start-1");
    expect(list.parentElement).toHaveClass("lg:contents");
    // la barra compacta va sobre la lista (la columna de la izquierda), con el h1 para lectores
    const h1 = screen.getByRole("heading", { level: 1, name: "Inbox" });
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(h1).toHaveClass("sr-only");
    expect(h1.parentElement!.parentElement).toHaveClass("max-lg:contents");
    expect(h1.parentElement!.parentElement!.parentElement).toBe(page);
    expect(screen.getByText("Good Doggy / Inbox")).toHaveClass("lg:hidden");
    // el panel llena su columna: encabezado y cuadro fijos, los mensajes se desplazan
    const panel = name.closest("header")!.parentElement!;
    expect(panel).toHaveClass("lg:h-full");
    expect(panel.className).not.toMatch(/18rem/);
    expect(panel.parentElement).toHaveClass("lg:h-full");
  });

  it("sin conversación abierta, el título se ve y el panel derecho invita a elegir una", async () => {
    serve();
    show();
    await screen.findByRole("button", { name: /Rosa María Díaz/ });
    expect(screen.getByRole("heading", { level: 1, name: "Inbox" })).not.toHaveClass("sr-only");
    const choose = screen.getByText("Elige una conversación para ver sus mensajes.");
    expect(choose).toHaveClass("lg:h-full", "lg:items-center", "max-lg:hidden");
  });

  it("la cabecera: iniciales, nombre y acciones en una línea; número, red, estado y asignación debajo", async () => {
    serve();
    show();
    const name = await open();
    const header = within(name.closest("header")!);
    const row = name.parentElement!.parentElement!;
    const initials = row.querySelector("span[aria-hidden].rounded-full")!;
    expect(initials).toHaveTextContent(/^RM$/); // dos iniciales, sin el nombre otra vez
    expect(initials).toHaveClass("order-2", "max-sm:hidden"); // en 320 px no caben
    expect(initials.querySelector("[data-channel-dot]")).not.toBeNull(); // la red, por su punto
    expect(name).toHaveClass("line-clamp-1", "lg:line-clamp-2");
    const refresh = header.getByRole("button", { name: "Actualizar mensajes" });
    const card = header.getByRole("button", { name: "Cliente y oportunidades" });
    for (const one of [name.parentElement!, refresh, card]) {
      expect(one.parentElement).toBe(row); // la misma fila
      expect(one.className).toMatch(/(^| )(lg:)?order-2( |$)/); // la misma línea en escritorio
    }
    // la segunda línea, discreta: no se pierde nada de lo que había
    const meta = header.getByText("CONV-00001").parentElement!;
    expect(meta).toHaveClass("order-5", "text-xs", "lg:basis-auto");
    expect(meta).toHaveTextContent("CONV-00001WhatsApp·, Tienda LimaAbierta");
    expect(meta.previousElementSibling).toHaveClass("order-5", "basis-full", "lg:block", "h-0");
    const assignee = header.getByText("Sin asignar");
    const wrapper = [...row.children].find((child) => child.contains(assignee))!;
    expect(wrapper).toHaveClass("order-5", "lg:flex-1", "lg:basis-auto"); // tras el número, en su línea
    expect(meta.nextElementSibling).toBe(wrapper);
    expect(header.getAllByText("WhatsApp")).toHaveLength(1);
  });

  it("burbujas: a cada lado, agrupadas por remitente, con el día encima y la hora dentro", async () => {
    serve();
    show();
    await open();
    const log = await screen.findByRole("list", { name: "Mensajes" });
    // solo mensajes: el día no es una fila de la lista
    expect(within(log).getAllByRole("listitem")).toHaveLength(7);
    expect(log.querySelectorAll("li")).toHaveLength(7);
    expect(log).toHaveClass("relative");
    const [hola, collares, hay, talla] = [
      "Hola",
      "¿Tienen collares?",
      "Sí, hay",
      "¿Qué talla?",
    ].map(bubble) as [HTMLLIElement, HTMLLIElement, HTMLLIElement, HTMLLIElement];
    expect(hola).toHaveClass("self-start", "bg-surface", "rounded-tl-[3px]", "max-w-[85%]");
    expect(hola).toHaveClass("sm:max-w-[75%]", "xl:max-w-[65%]");
    expect(hay).toHaveClass("self-end", "bg-accent", "rounded-tr-[3px]");
    // el segundo seguido del mismo remitente va pegado, sin la esquina ni su nombre a la vista
    expect(collares).toHaveClass("mt-0.5");
    expect(collares).not.toHaveClass("rounded-tl-[3px]");
    expect(talla).toHaveClass("mt-0.5");
    expect(within(talla).getByText("Equipo")).toHaveClass("sr-only");
    expect(within(hay).getByText("Equipo")).not.toHaveClass("sr-only");
    expect(hay).toHaveClass("mt-3"); // otro remitente: separado
    // el día, sobre el primero de cada uno (lo pinta `chat-day`); «Hoy» para el de hoy
    expect(hola).toHaveClass("chat-day");
    expect(hola).toHaveAttribute("data-day", "4 de noviembre");
    expect(collares).not.toHaveAttribute("data-day");
    expect(bubble("M, gracias")).toHaveAttribute("data-day", "5 de noviembre");
    expect(bubble("Ahora")).toHaveAttribute("data-day", "Hoy");
    // la nota no se agrupa ni pierde su rótulo; ocupa el ancho
    const note = within(log)
      .getByText(/Nota interna/)
      .closest("li")!;
    expect(note).toHaveClass("max-w-full", "sm:max-w-full", "xl:max-w-full", "mt-3");
    // la hora y la entrega, dentro de la burbuja; el lector oye también el día
    const time = hay.querySelector("time")!;
    expect(time).toHaveAttribute("dateTime", "2026-11-04T12:00:00Z");
    expect(time.querySelector("[aria-hidden]")).toHaveTextContent(/^07:00\sa\.\sm\.$/); // hora de Lima
    expect(time.querySelector(".sr-only")).toHaveTextContent(/4 nov/);
    expect(hay).toHaveTextContent("Leído");
    expect(talla).toHaveTextContent("Entregado");
    // el fondo de los mensajes se distingue del de las burbujas del cliente
    expect(screen.getByRole("region", { name: "Mensajes de la conversación" })).toHaveClass(
      "bg-background",
    );
  });

  it("no agrupa remitentes distintos del mismo lado ni dos notas; «Ayer» para el día anterior", async () => {
    const yesterday = new Date(Date.now() - 86_400_000).toISOString();
    const note = { direction: "INTERNAL", message_type: "NOTE", sender_type: "USER" } as const;
    serve(
      [
        message("m1", { ...ours, body: "Desde el CRM" }),
        message("m2", {
          ...ours,
          sender_type: "BUSINESS_APP",
          origin: "PHONE_APP",
          body: "Desde el teléfono",
        }),
        message("m3", { ...note, body: "Nota uno" }),
        message("m4", { ...note, body: "Nota dos" }),
        message("m5", { body: "Ayer escribió", created_at: yesterday }),
      ].toReversed(),
    );
    show();
    await open();
    expect(await screen.findByText("Ayer escribió")).toBeInTheDocument();
    expect(bubble("Desde el teléfono")).toHaveClass("mt-3", "rounded-tr-[3px]");
    expect(within(bubble("Desde el teléfono")).getByText(/app del teléfono/)).not.toHaveClass(
      "sr-only",
    );
    expect(bubble("Nota dos")).toHaveClass("mt-3");
    expect(within(bubble("Nota dos")).getByText("Equipo")).not.toHaveClass("sr-only");
    expect(bubble("Ayer escribió")).toHaveAttribute("data-day", "Ayer");
  });

  it("el día lleva el año si no es el actual, y la regla que lo pinta no lo hace oír dos veces", async () => {
    serve([message("m1", { body: "Viejo", created_at: "2024-03-02T12:00:00Z" })]);
    show();
    await open();
    expect(await screen.findByText("Viejo")).toBeInTheDocument();
    expect(bubble("Viejo")).toHaveAttribute("data-day", "2 de marzo de 2024");
    const css = readFileSync("src/app/globals.css", "utf8"); // vitest corre en frontend/
    expect(css).toContain('content: attr(data-day) / "";'); // decorativo para el lector
    expect(css).toMatch(/@media \(width >= 64rem\) \{\s*--shell-bar: 70px;/); // la barra de escritorio
  });

  it("en 1536 px el cliente se abre junto al chat; el botón lo dice y lo cierra con el foco en él", async () => {
    screenOf(1536);
    serve();
    show();
    const name = await open();
    const card = screen.getByRole("button", { name: "Cliente y oportunidades" });
    expect(card).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(card);
    const panel = await screen.findByRole("region", { name: "Cliente de la conversación" });
    await waitFor(() => expect(within(panel).getByRole("heading")).toHaveFocus());
    const chat = name.closest("header")!.parentElement!.parentElement!;
    expect(chat).not.toHaveAttribute("hidden"); // el chat sigue a la vista
    expect(chat.parentElement).toHaveClass("grid", "grid-cols-[minmax(0,1fr)_22rem]");
    expect(card).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("textbox", { name: "Responder al cliente" })).toBeVisible();
    fireEvent.click(card);
    expect(screen.queryByRole("region", { name: "Cliente de la conversación" })).toBeNull();
    expect(card).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(card).toHaveFocus());
    expect(chat.parentElement).not.toHaveClass("grid");
  });

  it("por debajo de 1536 px el cliente sustituye al chat, como siempre", async () => {
    screenOf(1440);
    serve();
    show();
    const name = await open();
    const chat = name.closest("header")!.parentElement!.parentElement!;
    fireEvent.click(screen.getByRole("button", { name: "Cliente y oportunidades" }));
    await screen.findByRole("region", { name: "Cliente de la conversación" });
    expect(chat).toHaveAttribute("hidden");
    expect(chat.parentElement).not.toHaveClass("grid");
    expect(document.getElementById("customer-panel")).toHaveClass("lg:overflow-y-auto");
  });
});
