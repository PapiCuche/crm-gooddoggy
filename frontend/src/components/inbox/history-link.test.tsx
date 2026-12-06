import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TenantProvider } from "@/components/app-shell/tenant-context";
import type { Grant, SelfContext } from "@/lib/api/model";
import { mockApi, renderApp } from "@/test-utils";

import { Inbox } from "./inbox";

// F7-13j2: el chat vivo enlaza la conversación del historial solo si el detalle la trae (el
// servidor la da solo a quien también la ve).
const BASE = "/api/v1/o/acme/conversations";
const tenant: SelfContext = {
  user: { id: "u1", email: "ana@acme.pe", first_name: "Ana", last_name: "López" },
  organization: { id: "o1", slug: "acme", name: "Acme SAC" },
  ...{ membership_id: "m1", mfa: { required: false, missing: false }, roles: [] },
  permissions: [{ code: "conversations.view", scopes: ["OWN"] } as Grant],
};
const rosa = {
  ...{ id: "1", number: "CONV-00001", status: "OPEN", attention_mode: "HUMAN" },
  ...{ assignee_kind: "UNASSIGNED", assigned_user_id: null, assigned_team_id: null },
  ...{ contact: { id: "c1", display_name: "Rosa Díaz" }, assignment_version: 1 },
  ...{ ai_excluded_at: null, human_request: null, standby_since: null },
  ...{ last_message_at: "2026-11-04T15:30:00Z", last_inbound_at: null, version: 1 },
  ...{ last_message_preview: null, last_message_direction: null },
  channel: {
    ...{ id: "ch1", platform: "WHATSAPP", name: "Tienda Lima" },
    ...{ text_max: 4096, text_unit: "CHARACTERS", accepts_media: true },
  },
};
const page = (results: unknown[]) => ({ status: 200, body: { results, next: null } });

async function open(history: string | null) {
  mockApi({
    [`GET ${BASE}/`]: page([rosa]),
    [`GET ${BASE}/1/`]: { status: 200, body: { ...rosa, history_conversation_id: history } },
    [`GET ${BASE}/1/messages/`]: page([]),
  });
  renderApp(
    <TenantProvider value={tenant}>
      <Inbox />
    </TenantProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /Rosa Díaz/ }));
  await screen.findByText("Todavía no hay mensajes en esta conversación.");
}

describe("enlace al historial anterior a la conexión (F7-13j2)", () => {
  it("abre la conversación del historial en la misma bandeja", async () => {
    await open("h1");
    const link = await screen.findByRole("link", {
      name: "Ver el historial anterior a la conexión",
    });
    expect(link).toHaveAttribute("href", "/o/acme/inbox?c=h1");
  });

  it("sin ella (o sin alcance sobre ella), no hay enlace", async () => {
    await open(null);
    expect(screen.queryByRole("link", { name: /historial anterior/ })).toBeNull();
  });
});
