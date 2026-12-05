import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import type { ReactNode } from "react";

import { TenantGate } from "@/components/app-shell/tenant-gate";
import { MediaOriginProvider } from "@/components/inbox/media-origin";
import { storageOrigin } from "@/lib/csp";

const ORG_SLUG = /^[-a-zA-Z0-9_]{1,63}$/;

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations();
  return { title: `${t("shell.workspace")} · ${t("app.name")}` }; // el shell pone la organización
}

// Rutas de tenant (D3): el slug solo selecciona; la API autoriza (`TenantGate`).
export default async function TenantLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ orgSlug: string }>;
}) {
  const { orgSlug } = await params;
  if (!ORG_SLUG.test(orgSlug)) notFound(); // mismo patrón que el backend (TenantResolutionMiddleware)
  // MEDIA-01: el mismo origen que `src/proxy.ts` pone en la CSP, leído al responder.
  const images = storageOrigin(process.env.STORAGE_PUBLIC_ENDPOINT_URL);
  return (
    <MediaOriginProvider origin={images}>
      <TenantGate orgSlug={orgSlug}>{children}</TenantGate>
    </MediaOriginProvider>
  );
}
