import { NextRequest, NextResponse } from "next/server";
import { createSessionCookie } from "@/lib/session";

const TURNSTILE_SECRET = process.env.TURNSTILE_SECRET_KEY || "";

export async function POST(req: NextRequest) {
  let token = "";
  try {
    const body = await req.json();
    token = body.token;
  } catch {
    return NextResponse.json({ error: "Invalid body" }, { status: 400 });
  }

  if (!token || !TURNSTILE_SECRET) {
    return NextResponse.json({ error: "Missing token" }, { status: 400 });
  }

  const formData = new FormData();
  formData.append("secret", TURNSTILE_SECRET);
  formData.append("response", token);

  try {
    const verifyRes = await fetch(
      "https://challenges.cloudflare.com/turnstile/v0/siteverify",
      { method: "POST", body: formData },
    );
    const verifyData = await verifyRes.json();

    if (!verifyData.success) {
      return NextResponse.json(
        { error: "Verification failed" },
        { status: 403 },
      );
    }

    const session = await createSessionCookie(TURNSTILE_SECRET);
    const response = NextResponse.json({ ok: true });
    response.cookies.set(session.name, session.value, session.options);
    return response;
  } catch {
    return NextResponse.json(
      { error: "Verification service unreachable" },
      { status: 502 },
    );
  }
}
