import { NextRequest, NextResponse } from "next/server";

import { isSearchOutcome } from "@/lib/batch";
import { readServerConfig } from "@/lib/server/config";
import {
  backendErrorResponse,
  backendNetworkErrorResponse,
  callBackend,
} from "@/lib/server/backend";
import {
  errorResponse,
  getClientKey,
  getSessionState,
  notConfiguredResponse,
  parseBooleanParam,
  rateLimitedResponse,
  sessionRequiredResponse,
} from "@/lib/server/http";
import { getQueryRateLimiter } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

/** Legacy single-line search path; batch search uses /api/search/batch. */
export async function GET(request: NextRequest) {
  const runtime = readServerConfig();
  if (!runtime.configured) return notConfiguredResponse(runtime);

  const session = await getSessionState(request, runtime);
  if (!session.verified) return sessionRequiredResponse();

  const url = new URL(request.url);
  const rawQuery = url.searchParams.get("q") ?? "";
  const query = rawQuery.trim().replace(/\s+/g, " ");
  if (!query || query.length > runtime.limits.maxLineLength) {
    return errorResponse(
      400,
      "invalid_request",
      `q 必须是 1–${runtime.limits.maxLineLength} 个字符的名称。`,
    );
  }

  const rawStrip =
    url.searchParams.get("strip_prices") ?? url.searchParams.get("stripPrices");
  const stripPrices = parseBooleanParam(rawStrip, false);
  if (stripPrices === null) {
    return errorResponse(400, "invalid_request", "strip_prices 必须是布尔值。");
  }

  const limitRaw =
    url.searchParams.get("limit") ?? String(runtime.limits.maxCandidates);
  const limit = Number(limitRaw);
  if (
    !Number.isInteger(limit) ||
    limit < 1 ||
    limit > runtime.limits.maxCandidates
  ) {
    return errorResponse(
      400,
      "invalid_request",
      `limit 必须是 1–${runtime.limits.maxCandidates} 的整数。`,
    );
  }

  const lang = url.searchParams.get("lang");
  if (lang && !/^[A-Za-z0-9_-]{1,32}$/.test(lang)) {
    return errorResponse(400, "invalid_request", "lang 格式无效。");
  }

  const limiter = getQueryRateLimiter(
    runtime.rateLimitQueries,
    runtime.rateLimitWindowSeconds,
  );
  const decision = limiter.consume(getClientKey(request, runtime), 1);
  if (!decision.allowed) {
    return rateLimitedResponse(
      decision.retryAfterSeconds,
      decision.limit,
      decision.resetAt,
    );
  }

  const backendParams = new URLSearchParams({
    q: query,
    strip_prices: stripPrices ? "true" : "false",
    limit: String(limit),
  });
  if (lang) backendParams.set("lang", lang);

  let backendRes: Response;
  try {
    backendRes = await callBackend(
      runtime,
      `/search?${backendParams.toString()}`,
      { signal: request.signal },
    );
  } catch (error) {
    return backendNetworkErrorResponse(error);
  }
  if (!backendRes.ok) return backendErrorResponse(backendRes);

  let data: unknown;
  try {
    data = await backendRes.json();
  } catch {
    return errorResponse(
      502,
      "backend_error",
      "搜索服务返回了无效的响应，请稍后重试。",
      { retryable: true },
    );
  }
  if (!isSearchOutcome(data)) {
    return errorResponse(
      502,
      "backend_error",
      "搜索服务返回了不完整的匹配信息，请稍后重试。",
      { retryable: true },
    );
  }
  const outcome = data;
  return NextResponse.json(
    {
      ...outcome,
      count: outcome.candidates.length,
      results: outcome.candidates,
    },
    {
      headers: {
        "Cache-Control": "no-store",
        "X-RateLimit-Limit": String(decision.limit),
        "X-RateLimit-Remaining": String(decision.remaining),
        "X-RateLimit-Reset": String(Math.ceil(decision.resetAt / 1000)),
      },
    },
  );
}
