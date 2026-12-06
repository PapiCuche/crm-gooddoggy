import { describe, expect, it } from "vitest";

import { loadSdk, readSignupMessage } from "./meta-signup";

const IDS = { waba_id: "208765432109", phone_number_id: "109876543210" };
const FINISH = { type: "WA_EMBEDDED_SIGNUP", event: "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" };
const OK = { ...FINISH, data: { ...IDS, business_id: "1" } };
const META = "https://www.facebook.com";
const read = (origin: string, data: unknown) => readSignupMessage({ origin, data });

describe("Mensajes de Embedded Signup (F7-13e)", () => {
  it("acepta el fin del alta solo de los orígenes exactos de Meta, en texto o en objeto", () => {
    expect(read(META, JSON.stringify(OK))).toEqual({ kind: "finish", ...IDS });
    expect(read("https://web.facebook.com", OK)).toEqual({ kind: "finish", ...IDS });
    const others = ["https://evilfacebook.com", "https://facebook.com", "http://www.facebook.com",
      "https://www.facebook.com.evil.test", "https://business.facebook.com",
      "https://www.facebook.com:8443", "http://localhost:3000", "null", ""]; // prettier-ignore
    for (const origin of others) expect(read(origin, OK), origin).toBeNull();
  });

  it("ignora otro tipo, un JSON roto, ids que no son cifras y eventos desconocidos", () => {
    const bad = [{ ...OK, type: "OTHER" }, { ...OK, event: "SOMETHING" }, { ...OK, event: "toString" },
      { ...FINISH, data: { ...IDS, waba_id: "2087<img>" } }, { ...FINISH, data: { ...IDS, waba_id: 2087654321 } },
      { ...FINISH, data: { ...IDS, phone_number_id: "1" } }, { ...FINISH, data: null },
      { ...FINISH, data: { ...IDS, waba_id: "x208765432109" } }, // con ancla al principio
      { ...FINISH, data: { ...IDS, phone_number_id: "109876543210x" } }, // y al final
      "{no es json", null, 42]; // prettier-ignore
    for (const data of bad) expect(read(META, data), JSON.stringify(data)).toBeNull();
  });

  it("CANCEL, ERROR y FINISH (Cloud API) se reducen a su tipo, sin el texto de Meta", () => {
    const data = { error_message: "<b>texto de Meta</b>", error_code: "1", current_step: "x" };
    for (const [event, kind] of [
      ["ERROR", "error"],
      ["CANCEL", "cancel"],
      ["FINISH", "cloud"],
    ]) {
      expect(read(META, { type: "WA_EMBEDDED_SIGNUP", event, data })).toEqual({ kind });
    }
  });

  it("una versión de la Graph API que no es vNN.N no llega al SDK ni lo pide", async () => {
    for (const version of ["23.0", "v23", "v23.0;x", " v23.0", "v23.0\n", "v1234.0"]) {
      await expect(loadSdk("1000001", version), version).rejects.toThrow("SDK");
    }
    expect(document.head.querySelector("script")).toBeNull();
  });
});
