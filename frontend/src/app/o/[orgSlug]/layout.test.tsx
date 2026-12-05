import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
  useRouter: () => ({ replace: vi.fn() }),
  usePathname: () => "/o/acme_01",
}));

import { TenantGate } from "@/components/app-shell/tenant-gate";
import { MediaOriginProvider } from "@/components/inbox/media-origin";

import TenantLayout from "./layout";

afterEach(() => vi.unstubAllEnvs());

describe("TenantLayout", () => {
  it.each(["caf%C3%A9", "..%2F..%2Fx", "a b", "", "x".repeat(64)])(
    "rechaza el slug %j",
    async (slug) => {
      await expect(
        TenantLayout({ children: null, params: Promise.resolve({ orgSlug: slug }) }),
      ).rejects.toThrow("NEXT_NOT_FOUND");
    },
  );

  it.each(["acme_01", "mi-tienda", "x".repeat(63)])(
    "pone la guardia con el slug %j",
    async (slug) => {
      const page = await TenantLayout({
        children: "pantalla",
        params: Promise.resolve({ orgSlug: slug }),
      });
      expect(page.type).toBe(MediaOriginProvider);
      expect(page.props.origin).toBeNull(); // sin almacén en la CSP, ninguna imagen en línea
      const gate = page.props.children as ReactElement<{ orgSlug: string }>;
      expect(gate.type).toBe(TenantGate);
      expect(gate.props).toEqual({ orgSlug: slug, children: "pantalla" });
    },
  );

  it.each([
    ["https://media.example.net/crm", "https://media.example.net"],
    ["javascript:alert(1)", null],
  ])("pasa a la burbuja el mismo origen que la CSP (MEDIA-01): %s", async (raw, origin) => {
    vi.stubEnv("STORAGE_PUBLIC_ENDPOINT_URL", raw);
    const page = await TenantLayout({ children: null, params: Promise.resolve({ orgSlug: "a" }) });
    expect(page.props.origin).toBe(origin);
  });
});
