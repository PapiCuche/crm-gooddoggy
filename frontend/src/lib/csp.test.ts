import { describe, expect, it, vi } from "vitest";

import { buildCsp, newNonce, SIGNUP_PATH, storageOrigin } from "./csp";

function directives(csp: string): Record<string, string[]> {
  return Object.fromEntries(
    csp.split("; ").map((directive) => {
      const [name, ...values] = directive.split(" ");
      return [name, values];
    }),
  );
}

describe("buildCsp", () => {
  it("es exactamente la política documentada", () => {
    expect(buildCsp("abc")).toBe(
      "default-src 'self'; script-src 'self' 'nonce-abc' 'strict-dynamic'; " +
        "style-src 'self' 'nonce-abc'; style-src-attr 'unsafe-inline'; " +
        "img-src 'self' blob: data:; font-src 'self'; connect-src 'self'; object-src 'none'; " +
        "frame-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
    );
  });

  it("permite scripts solo con el nonce de la petición", () => {
    const policy = directives(buildCsp("abc"));
    expect(policy["script-src"]).toEqual(["'self'", "'nonce-abc'", "'strict-dynamic'"]);
    expect(policy["style-src"]).toEqual(["'self'", "'nonce-abc'"]);
    expect(policy["default-src"]).toEqual(["'self'"]);
    expect(policy["connect-src"]).toEqual(["'self'"]);
  });

  it("no relaja script-src en producción", () => {
    const csp = buildCsp("abc");
    expect((directives(csp)["script-src"] ?? []).join(" ")).not.toMatch(/unsafe|https?:|\*/);
    expect(csp).not.toContain("unsafe-eval");
  });

  it("cierra objetos, marcos, base y formularios", () => {
    const policy = directives(buildCsp("abc"));
    expect(policy["object-src"]).toEqual(["'none'"]);
    expect(policy["frame-src"]).toEqual(["'none'"]);
    expect(policy["frame-ancestors"]).toEqual(["'none'"]);
    expect(policy["base-uri"]).toEqual(["'self'"]);
    expect(policy["form-action"]).toEqual(["'self'"]);
  });

  it("solo en desarrollo añade unsafe-eval y estilos en línea", () => {
    const policy = directives(buildCsp("abc", true));
    expect(policy["script-src"]).toContain("'unsafe-eval'");
    expect(policy["script-src"]).toContain("'nonce-abc'");
    expect(policy["style-src"]).toEqual(["'self'", "'unsafe-inline'"]);
  });

  it("la única excepción en línea es el atributo style", () => {
    const inline = Object.entries(directives(buildCsp("abc")))
      .filter(([, values]) => values.includes("'unsafe-inline'"))
      .map(([name]) => name);
    expect(inline).toEqual(["style-src-attr"]);
  });
});

describe("storageOrigin (MEDIA-01)", () => {
  const TODAY =
    "default-src 'self'; script-src 'self' 'nonce-abc' 'strict-dynamic'; " +
    "style-src 'self' 'nonce-abc'; style-src-attr 'unsafe-inline'; " +
    "img-src 'self' blob: data:; font-src 'self'; connect-src 'self'; object-src 'none'; " +
    "frame-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'";

  it.each([
    ["https://media.example.net", "https://media.example.net"],
    ["https://media.example.net:8443/bucket/x?y=1#z", "https://media.example.net:8443"],
    ["http://127.0.0.1:3900", "http://127.0.0.1:3900"],
    ["HTTPS://Media.Example.NET/", "https://media.example.net"],
    ["https://[::1]:3900/x", "https://[::1]:3900"],
  ])("%s da solo su origen", (raw, origin) => {
    expect(storageOrigin(raw)).toBe(origin);
  });

  it.each([
    undefined,
    "",
    " ",
    "*",
    "media.example.net",
    "javascript:alert(1)",
    "data:image/png;base64,AA",
    "blob:https://media.example.net/x",
    "ftp://media.example.net",
    "https://user:pw@media.example.net",
    "https://media.example.net; script-src *",
    "https://media.example.net 'unsafe-inline'",
    "https://*",
    "https://*.example.net",
    "https://a,b",
    "https://x;sandbox",
  ])("%j no es un origen: nada", (raw) => {
    expect(storageOrigin(raw)).toBeNull();
  });

  it("vacío o inválido: la política es byte a byte la de hoy", () => {
    const bad = ["https://*", "https://*.example.net", "https://a,b", "https://x;sandbox"];
    for (const raw of [
      undefined,
      "",
      "*",
      "ftp://x",
      "https://a b",
      "https://x; img-src *",
      ...bad,
    ]) {
      expect(buildCsp("abc", false, storageOrigin(raw))).toBe(TODAY);
    }
    expect(buildCsp("abc")).toBe(TODAY);
  });

  it("con origen, solo img-src y media-src (MEDIA-02) ganan exactamente ese origen", () => {
    const origin = storageOrigin("https://media.example.net/crm");
    const policy = directives(buildCsp("abc", false, origin));
    expect(policy["img-src"]).toEqual(["'self'", "blob:", "data:", "https://media.example.net"]);
    expect(policy["media-src"]).toEqual(["'self'", "https://media.example.net"]); // ni blob:
    const changed = new Set(["img-src", "media-src"]);
    const others = Object.entries(policy).filter(([name]) => !changed.has(name));
    expect(others).toEqual(Object.entries(directives(TODAY)).filter(([n]) => !changed.has(n)));
    expect(directives(TODAY)["media-src"]).toBeUndefined(); // sin origen: hereda default-src
  });
});

describe("excepción del alta en coexistencia (F7-13e)", () => {
  it("solo frame-src y connect-src ganan los dos orígenes exactos de Meta; script-src no cambia", () => {
    const policy = directives(buildCsp("abc", false, null, true));
    const meta = ["https://www.facebook.com", "https://web.facebook.com"];
    expect(policy["frame-src"]).toEqual(meta);
    expect(policy["connect-src"]).toEqual(["'self'", ...meta]);
    const changed = new Set(["frame-src", "connect-src"]);
    const rest = (csp: string) => Object.entries(directives(csp)).filter(([n]) => !changed.has(n));
    expect(rest(buildCsp("abc", false, null, true))).toEqual(rest(buildCsp("abc")));
  });

  it("la ruta es exactamente la del alta de una organización", () => {
    expect(SIGNUP_PATH.test("/o/a_b-1/canales/whatsapp-business/")).toBe(true);
    const near = ["/o/acme/canales", "/o/acme/canales/whatsapp-businessx", "/o/a/b/canales/whatsapp-business",
      "/o/acme/canales/whatsapp-business/x", "/x/o/acme/canales/whatsapp-business", "/o//canales/whatsapp-business",
      "/o/acme/canales/WhatsApp-Business", "/o/acme/canales/whatsapp-business?x", "/demo/canales/whatsapp-business"]; // prettier-ignore
    for (const path of near) expect(SIGNUP_PATH.test(path), path).toBe(false);
  });
});

describe("newNonce", () => {
  it("sale del generador criptográfico", () => {
    const random = vi.spyOn(crypto, "getRandomValues");
    newNonce();
    expect(random).toHaveBeenCalledOnce();
    expect(random.mock.calls[0]?.[0]).toHaveLength(16);
    random.mockRestore();
  });

  it("genera 128 bits en base64, distintos en cada llamada", () => {
    const nonces = new Set(Array.from({ length: 50 }, newNonce));
    expect(nonces.size).toBe(50);
    for (const nonce of nonces) expect(nonce).toMatch(/^[A-Za-z0-9+/]{22}==$/);
  });
});
