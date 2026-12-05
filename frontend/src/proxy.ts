import { type NextRequest, NextResponse } from "next/server";

import { buildCsp, newNonce, storageOrigin } from "@/lib/csp";

// CSP con un nonce por petición (F2-07). Next lee la cabecera de la petición y pone el nonce en
// sus scripts y estilos; por eso todas las páginas se renderizan en cada petición (layout raíz).
// MEDIA-01: el origen del almacén se lee en cada petición (no al construir la imagen).
export function proxy(request: NextRequest): NextResponse {
  const images = storageOrigin(process.env.STORAGE_PUBLIC_ENDPOINT_URL);
  const csp = buildCsp(newNonce(), process.env.NODE_ENV === "development", images);
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", csp); // sustituye cualquier valor enviado por el cliente
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = {
  // Todo lo que responde Next, también sus 404 (que son HTML). Solo quedan fuera la API y los
  // WebSockets, que sirve Django. No se excluyen los estáticos: una exclusión por prefijo deja
  // sin CSP el 404 de rutas como /favicon.ico o /_next/staticx.
  matcher: ["/((?!api/|ws/).*)"],
};
