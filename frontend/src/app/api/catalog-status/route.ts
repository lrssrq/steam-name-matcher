import { NextResponse } from "next/server";

import { callBackend } from "@/lib/server/backend";
import { readServerConfig } from "@/lib/server/config";

export const dynamic = "force-dynamic";

const UNAVAILABLE = {
  available: false,
  enrichmentComplete: false,
  pending: 0,
  complete: 0,
  unavailable: 0,
  retry: 0,
  total: 0,
};

function unavailableResponse() {
  return NextResponse.json(UNAVAILABLE, {
    headers: { "Cache-Control": "no-store" },
  });
}

export async function GET() {
  const runtime = readServerConfig();
  if (!runtime.configured) return unavailableResponse();
  try {
    const response = await callBackend(runtime, "/ready");
    if (!response.ok) return unavailableResponse();
    const payload = (await response.json()) as {
      pics?: Record<string, unknown>;
    };
    const pics = payload.pics;
    if (!pics) return unavailableResponse();
    const fields = [
      "pending",
      "complete",
      "unavailable",
      "retry",
      "total",
    ] as const;
    for (const field of fields) {
      const value = pics[field];
      if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
        return unavailableResponse();
      }
    }
    const pending = pics.pending as number;
    return NextResponse.json(
      {
        available: true,
        enrichmentComplete: pending === 0,
        pending,
        complete: pics.complete as number,
        unavailable: pics.unavailable as number,
        retry: pics.retry as number,
        total: pics.total as number,
      },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch {
    return unavailableResponse();
  }
}
