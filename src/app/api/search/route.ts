import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL =
  process.env.BACKEND_URL ||
  "https://steam-name-matcher-production.up.railway.app";
const TURNSTILE_SECRET = process.env.TURNSTILE_SECRET_KEY || "";

export async function GET(req: NextRequest) {
  const token = req.headers.get("X-Turnstile-Token");

  if (!token || !TURNSTILE_SECRET) {
    return NextResponse.json(
      { error: "Verification required" },
      { status: 403 },
    );
  }

  // Verify with Cloudflare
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
  } catch {
    return NextResponse.json(
      { error: "Verification service unreachable" },
      { status: 502 },
    );
  }

  // Forward to backend
  const url = new URL(req.url);
  const searchParams = url.searchParams;
  const backendUrl = `${BACKEND_URL}/search?${searchParams.toString()}`;

  try {
    const backendRes = await fetch(backendUrl);
    if (!backendRes.ok) {
      return NextResponse.json(
        { error: "Backend error" },
        { status: backendRes.status },
      );
    }
    const data = await backendRes.json();
    return NextResponse.json(data);
  } catch {
    return NextResponse.json(
      { error: "Backend unreachable" },
      { status: 502 },
    );
  }
}
