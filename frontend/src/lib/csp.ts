// Content Security Policy (F2-07, security-boundaries B1). Estricta por nonce: ningún script se
// ejecuta sin el nonce de la petición. Cómo añadir un origen: frontend/README.md.
const NONCE_BYTES = 16;

export function newNonce(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(NONCE_BYTES));
  return btoa(String.fromCharCode(...bytes));
}

// MEDIA-01: el origen del almacén desde el que el chat pinta una imagen recibida (MEDIA-02: y
// reproduce un audio)
// (`STORAGE_PUBLIC_ENDPOINT_URL`, el mismo con el que el backend firma). Solo `http(s)`, sin
// credenciales, y solo su origen: ni ruta, ni comodines, ni otra fuente. Si no, `null` y la CSP no
// cambia (la burbuja sigue con «Descargar»). `URL` deja pasar `*`, `,` y `;` en el host: un nombre
// DNS (letras, dígitos, guiones y puntos), una IPv4 o una IPv6 entre corchetes, y un puerto de
// dígitos; nada más llega a la CSP.
const HOST = /^(?:[a-z0-9-]+\.)*[a-z0-9-]+$|^\[[0-9a-f:.]+\]$/;

export function storageOrigin(raw: string | undefined): string | null {
  if (!raw) return null;
  try {
    const url = new URL(raw);
    const web = url.protocol === "https:" || url.protocol === "http:";
    const plain = HOST.test(url.hostname) && /^[0-9]*$/.test(url.port);
    return web && plain && !url.username && !url.password ? url.origin : null;
  } catch {
    return null;
  }
}

// F7-13e (ADR-032 §2, B1): la única ruta con excepción, el alta en coexistencia. Solo ahí la ventana
// de Meta y el SDK usan estos orígenes exactos (los de `postMessage`). `script-src` no cambia: el
// SDK lo inserta un script con nonce y 'strict-dynamic' lo admite (una lista de dominios, no).
export const SIGNUP_PATH = /^\/o\/[-a-zA-Z0-9_]{1,63}\/canales\/whatsapp-business\/?$/;
export const META_ORIGINS = ["https://www.facebook.com", "https://web.facebook.com"] as const;

export function buildCsp(
  nonce: string,
  dev = false,
  images: string | null = null,
  signup = false,
): string {
  const meta = signup ? META_ORIGINS : [];
  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    // 'strict-dynamic': los scripts con nonce cargan sus chunks. 'unsafe-eval' solo en desarrollo
    // (React lo usa para reconstruir trazas); nunca en el build de producción.
    "script-src": [
      "'self'",
      `'nonce-${nonce}'`,
      "'strict-dynamic'",
      ...(dev ? ["'unsafe-eval'"] : []),
    ],
    "style-src": ["'self'", dev ? "'unsafe-inline'" : `'nonce-${nonce}'`],
    // Excepción documentada: next/image y los estilos calculados (p. ej. la altura de una barra)
    // llegan como atributo `style` en el HTML del servidor. Un atributo no ejecuta código.
    "style-src-attr": ["'unsafe-inline'"],
    "img-src": ["'self'", "blob:", "data:", ...(images ? [images] : [])],
    // MEDIA-02: solo con el origen del almacén; sin él, `media-src` no aparece (`default-src`).
    ...(images ? { "media-src": ["'self'", images] } : {}),
    "font-src": ["'self'"],
    "connect-src": ["'self'", ...meta],
    "object-src": ["'none'"],
    "frame-src": signup ? [...meta] : ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };
  return Object.entries(directives)
    .map(([name, values]) => `${name} ${values.join(" ")}`)
    .join("; ");
}
