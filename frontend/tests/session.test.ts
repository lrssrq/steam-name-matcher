import { describe, expect, it } from "vitest";

import {
  SESSION_COOKIE_NAME,
  issueSessionCookie,
  validateSessionCookie,
} from "@/lib/session";

const SECRET = "session-secret-0123456789abcdefghijklmnopqrstuvwxyz";
const NOW = 1_800_000_000_000;

describe("signed Turnstile session cookie", () => {
  it("issues an httpOnly strict cookie with HMAC-signed expiry and nonce", async () => {
    const first = await issueSessionCookie(SECRET, 30, NOW);
    const second = await issueSessionCookie(SECRET, 30, NOW);

    expect(first.name).toBe(SESSION_COOKIE_NAME);
    expect(first.options).toMatchObject({
      httpOnly: true,
      sameSite: "strict",
      maxAge: 30,
      path: "/",
    });
    expect(first.value).toMatch(/^v1\.\d+\.[a-z0-9]+\.[0-9a-f]{64}$/i);
    expect(first.value).not.toBe(second.value);
  });

  it("accepts a fresh cookie for this secret and rejects expiry, tampering and oversized TTLs", async () => {
    const session = await issueSessionCookie(SECRET, 30, NOW);

    await expect(
      validateSessionCookie(session.value, SECRET, 30, NOW + 29_999),
    ).resolves.toBe(true);
    await expect(
      validateSessionCookie(session.value, SECRET, 30, NOW + 30_000),
    ).resolves.toBe(false);
    await expect(
      validateSessionCookie(session.value, `${SECRET}-other`, 30, NOW + 1000),
    ).resolves.toBe(false);

    const tampered = `${session.value.slice(0, -1)}${
      session.value.endsWith("0") ? "1" : "0"
    }`;
    await expect(
      validateSessionCookie(tampered, SECRET, 30, NOW + 1000),
    ).resolves.toBe(false);

    const oversized = await issueSessionCookie(SECRET, 301, NOW);
    await expect(
      validateSessionCookie(oversized.value, SECRET, 30, NOW + 1000),
    ).resolves.toBe(false);
  });

  it.each([
    undefined,
    "",
    "v1",
    "v1.abc.nonce.signature",
    "v2.1800000000000.nonce.signature",
    "v1.1800000000000..signature",
    "v1.999999999999999999999999.nonce.signature",
  ])("rejects malformed cookie %j", async (value) => {
    await expect(
      validateSessionCookie(value, SECRET, 30, NOW),
    ).resolves.toBe(false);
  });
});
