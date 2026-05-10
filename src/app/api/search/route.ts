import { NextRequest, NextResponse } from "next/server";
import { validateSessionCookie } from "@/lib/session";

const BACKEND_URL =
  process.env.BACKEND_URL ||
  "https://steam-name-matcher-production.up.railway.app";
const TURNSTILE_SECRET = process.env.TURNSTILE_SECRET_KEY || "";

function isProduction(req: NextRequest) {
  const host = req.headers.get("host") || "";
  return host === "steam-name-matcher.vercel.app";
}

export async function GET(req: NextRequest) {
  if (isProduction(req)) {
    const session = req.cookies.get("sn-session");
    if (!session?.value) {
      return NextResponse.json(
        { error: "Verification required" },
        { status: 403 },
      );
    }

    const valid = await validateSessionCookie(session.value, TURNSTILE_SECRET);
    if (!valid) {
      return NextResponse.json(
        { error: "Verification required" },
        { status: 403 },
      );
    }
  }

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
