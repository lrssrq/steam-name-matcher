import { NextRequest, NextResponse } from "next/server";

import { issueSessionCookie } from "@/lib/session";
import { readServerConfig } from "@/lib/server/config";
import {
  errorResponse,
  getClientKey,
  notConfiguredResponse,
  rateLimitedResponse,
} from "@/lib/server/http";
import { getVerifyRateLimiter } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest) {
  const runtime = readServerConfig();
  if (!runtime.configured) return notConfiguredResponse(runtime);

  const limiter = getVerifyRateLimiter(
    runtime.rateLimitVerify,
    runtime.rateLimitWindowSeconds,
  );
  const decision = limiter.consume(getClientKey(request, runtime), 1);
  if (!decision.allowed) {
    return rateLimitedResponse(
      decision.retryAfterSeconds,
      decision.limit,
      decision.resetAt,
      `验证请求过于频繁，请在 ${decision.retryAfterSeconds} 秒后重试。`,
    );
  }

  let token = "";
  try {
    const body = (await request.json()) as { token?: unknown };
    token = typeof body.token === "string" ? body.token.trim() : "";
  } catch {
    return errorResponse(400, "invalid_request", "请求体必须是 JSON。");
  }
  if (!token || token.length > 2048) {
    return errorResponse(400, "invalid_request", "缺少有效的人机验证令牌。");
  }

  const formData = new FormData();
  formData.append("secret", runtime.turnstileSecretKey);
  formData.append("response", token);

  let verifyData: { success?: unknown; hostname?: unknown };
  try {
    const verifyRes = await fetch(
      "https://challenges.cloudflare.com/turnstile/v0/siteverify",
      {
        method: "POST",
        body: formData,
        cache: "no-store",
        signal: AbortSignal.timeout(8000),
      },
    );
    if (!verifyRes.ok) {
      return errorResponse(
        502,
        "verification_unavailable",
        "人机验证服务暂时不可用，请稍后重试。",
        { retryable: true },
      );
    }
    verifyData = (await verifyRes.json()) as {
      success?: unknown;
      hostname?: unknown;
    };
  } catch {
    return errorResponse(
      502,
      "verification_unavailable",
      "人机验证服务暂时不可用，请稍后重试。",
      { retryable: true },
    );
  }

  if (verifyData.success !== true) {
    return errorResponse(
      403,
      "verification_failed",
      "人机验证未通过，请重新验证。",
    );
  }
  const hostname =
    typeof verifyData.hostname === "string"
      ? verifyData.hostname.toLowerCase().replace(/\.$/, "")
      : "";
  if (!hostname || !runtime.expectedHostnames.has(hostname)) {
    return errorResponse(
      403,
      "verification_failed",
      "人机验证的域名与当前站点配置不匹配。",
    );
  }

  const session = await issueSessionCookie(
    runtime.sessionSecret,
    runtime.sessionTtlSeconds,
  );
  const response = NextResponse.json(
    { ok: true },
    { headers: { "Cache-Control": "no-store" } },
  );
  response.cookies.set(session.name, session.value, session.options);
  return response;
}
