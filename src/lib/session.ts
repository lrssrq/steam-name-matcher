const encoder = new TextEncoder();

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

export async function createSessionCookie(secret: string) {
  const ts = Date.now().toString();
  const sig = await hmacSign(ts, secret);
  return {
    name: "sn-session" as const,
    value: `${ts}.${sig}`,
    options: {
      httpOnly: true,
      secure: true,
      sameSite: "strict" as const,
      maxAge: 30,
      path: "/",
    },
  };
}

export async function validateSessionCookie(
  cookieValue: string,
  secret: string,
): Promise<boolean> {
  const dot = cookieValue.indexOf(".");
  if (dot === -1) return false;
  const ts = cookieValue.slice(0, dot);
  const sig = cookieValue.slice(dot + 1);
  if (!/^\d+$/.test(ts)) return false;

  const expected = await hmacSign(ts, secret);
  if (sig !== expected) return false;

  return Date.now() - parseInt(ts, 10) <= 30_000;
}
