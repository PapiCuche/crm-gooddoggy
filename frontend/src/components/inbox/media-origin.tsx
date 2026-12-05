"use client";

import { createContext, type ReactNode, use } from "react";

// MEDIA-01: el origen del almacén que la CSP admite en `img-src` (lo lee el servidor en cada
// petición, como `src/proxy.ts`). `null`: la CSP no lo admite y el chat no pinta imágenes.
const MediaOriginContext = createContext<string | null>(null);

export function MediaOriginProvider({
  origin,
  children,
}: {
  origin: string | null;
  children: ReactNode;
}) {
  return <MediaOriginContext value={origin}>{children}</MediaOriginContext>;
}

export const useMediaOrigin = () => use(MediaOriginContext);
