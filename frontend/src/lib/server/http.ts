import { NextResponse } from "next/server";
import type { NextRequest as NextRequestType } from "next/server";

import { validateSessionCookie } from "@/lib/session";
import type { ApiErrorShape } from "@/types/game";
import type { ServerRuntimeConfig } from "./config";

export function errorResponse(
  status: number,
  code: string,
  message: string,
  extras: Partial<ApiErrorShape> = {},
  headers: Record<string, string> = {},
) {
  const response = NextResponse.json(
    { error: { code, message, ...extras } },
    { status, headers: { "Cache-Control": "no-store", ...headers } },
  );
  return response;
}

export function notConfiguredResponse(runtime: ServerRuntimeConfig) {
  const detail =
    process.env.NODE_ENV === "development" && runtime.errors.length > 0
      ? ` (${runtime.errors.join("; ")})`
      : "";
  return errorResponse(
    503,
    "not_configured",
    `搜索服务配置不完整，暂时不可用。${detail}`,
    { retryable: true },
  );
}

export async function getSessionState(
  request: NextRequestType,
  runtime: ServerRuntimeConfig,
): Promise<{ cookiePresent: boolean; verified: boolean }> {
  const value = request.cookies.get("sn-session")?.value;
  if (!value) return { cookiePresent: false, verified: false };
  const verified = await validateSessionCookie(
    value,
    runtime.sessionSecret,
    runtime.sessionTtlSeconds,
  );
  return { cookiePresent: true, verified };
}

export function sessionRequiredResponse(verified?: boolean) {
  void verified;
  return errorResponse(
    403,
    "verification_required",
    "请先完成人机验证，再搜索。",
    { retryable: true },
  );
}

export function getClientKey(
  request: NextRequestType,
  runtime: ServerRuntimeConfig,
): string {
  if (runtime.trustProxy) {
    const headerValue = request.headers.get(runtime.clientIpHeader);
    if (headerValue) {
      const first = headerValue.split(",")[0].trim();
      if (first) return first.slice(0, 128);
    }
  }
  return "unknown";
}

export function rateLimitedResponse(
  retryAfterSeconds: number,
  limit: number,
  resetAt: number,
  message?: string,
) {
  const safeSeconds = Math.max(1, retryAfterSeconds);
  return errorResponse(
    429,
    "rate_limited",
    message ?? `查询次数已达上限，请在 ${safeSeconds} 秒后重试。`,
    { retryable: true, retryAfterSeconds: safeSeconds },
    {
      "Retry-After": String(safeSeconds),
      "X-RateLimit-Limit": String(limit),
      "X-RateLimit-Reset": String(Math.ceil(resetAt / 1000)),
    },
  );
}

export function parseBooleanParam(
  value: string | null,
  fallback = false,
): boolean | null {
  if (value === null || value === "") return fallback;
  if (["1", "true", "yes", "on"].includes(value.toLowerCase())) return true;
  if (["0", "false", "no", "off"].includes(value.toLowerCase())) return false;
  return null;
}
