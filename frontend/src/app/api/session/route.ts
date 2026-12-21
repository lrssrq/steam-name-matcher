import { NextRequest, NextResponse } from "next/server";

import { readServerConfig, toPublicServerConfig } from "@/lib/server/config";
import { getSessionState } from "@/lib/server/http";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const runtime = readServerConfig();
  const verified = runtime.configured
    ? (await getSessionState(request, runtime)).verified
    : false;
  return NextResponse.json(toPublicServerConfig(runtime, verified), {
    headers: { "Cache-Control": "no-store" },
  });
}
