const encoder = new TextEncoder();

export const SESSION_COOKIE_NAME = "sn-session";

async function hmacSign(payload: string, secret: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = await crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  return Array.from(new Uint8Array(sig))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function constantTimeEqual(a: string, b: string): boolean {
  let difference = a.length ^ b.length;
  const length = Math.max(a.length, b.length);
  for (let i = 0; i < length; i += 1) {
    difference |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return difference === 0;
}

function randomNonce(): string {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return Array.from(bytes)
    .map((b) => b.toString(36).padStart(2, "0"))
    .join("");
}

/**
 * Create an HMAC-signed, expiring session cookie value.
 * Payload: v1.<expires-at-ms>.<nonce>.<hmac>
 */
export async function issueSessionCookie(
  secret: string,
  ttlSeconds = 30,
  now = Date.now(),
) {
  const expiresAt = now + ttlSeconds * 1000;
  const payload = `v1.${expiresAt}.${randomNonce()}`;
  const signature = await hmacSign(payload, secret);
  return {
    name: SESSION_COOKIE_NAME,
    value: `${payload}.${signature}`,
    options: {
      httpOnly: true,
      secure: process.env.NODE_ENV === "production",
      sameSite: "strict" as const,
      maxAge: ttlSeconds,
      expires: new Date(expiresAt),
      path: "/",
    },
  };
}

export async function validateSessionCookie(
  cookieValue: string | undefined,
  secret: string,
  maxTtlSeconds = 300,
  now = Date.now(),
): Promise<boolean> {
  if (!cookieValue) return false;
  const parts = cookieValue.split(".");
  if (parts.length !== 4) return false;
  const [version, expiresRaw, nonce, signature] = parts;
  if (version !== "v1" || !/^\d+$/.test(expiresRaw) || !/^[a-z0-9]+$/i.test(nonce)) {
    return false;
  }
  const expiresAt = Number(expiresRaw);
  if (!Number.isSafeInteger(expiresAt)) return false;
  if (expiresAt <= now) return false;
  // Expiry is signed, but bounding it here rejects an accidentally oversized
  // TTL after configuration changes.
  if (expiresAt - now > maxTtlSeconds * 1000 + 2000) return false;
  const payload = `${version}.${expiresRaw}.${nonce}`;
  const expected = await hmacSign(payload, secret);
  return constantTimeEqual(signature, expected);
}
