import { NextRequest, NextResponse } from "next/server";

import {
  dedupeBatchItems,
  fanOutBatchResults,
  validateAndNormalizeBatch,
} from "@/lib/batch";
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
  rateLimitedResponse,
  sessionRequiredResponse,
} from "@/lib/server/http";
import { getQueryRateLimiter } from "@/lib/rate-limit";
import type { SearchBatchResult } from "@/types/game";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest) {
  const runtime = readServerConfig();
  if (!runtime.configured) return notConfiguredResponse(runtime);

  const session = await getSessionState(request, runtime);
  if (!session.verified) return sessionRequiredResponse();

  let payload: unknown;
  try {
    payload = await request.json();
  } catch {
    return errorResponse(400, "invalid_request", "请求体必须是 JSON。");
  }
  if (!payload || typeof payload !== "object") {
    return errorResponse(400, "invalid_request", "请求体必须是对象。");
  }
  const rawItems = (payload as { items?: unknown }).items;
  const validated = validateAndNormalizeBatch(rawItems, runtime.limits);
  if (!validated.ok) {
    return errorResponse(400, "invalid_request", validated.error);
  }

  const deduped = dedupeBatchItems(validated.items);
  const limiter = getQueryRateLimiter(
    runtime.rateLimitQueries,
    runtime.rateLimitWindowSeconds,
  );
  const decision = limiter.consume(
    getClientKey(request, runtime),
    deduped.jobs.length,
  );
  if (!decision.allowed) {
    return rateLimitedResponse(
      decision.retryAfterSeconds,
      decision.limit,
      decision.resetAt,
    );
  }

  let backendRes: Response;
  try {
    backendRes = await callBackend(runtime, "/search/batch", {
      method: "POST",
      body: { items: deduped.jobs },
      signal: request.signal,
    });
  } catch (error) {
    return backendNetworkErrorResponse(error);
  }
  if (!backendRes.ok) return backendErrorResponse(backendRes);

  let backendData: { results?: unknown };
  try {
    backendData = (await backendRes.json()) as { results?: unknown };
  } catch {
    return errorResponse(
      502,
      "backend_error",
      "搜索服务返回了无效的响应，请稍后重试。",
      { retryable: true },
    );
  }
  if (!Array.isArray(backendData.results)) {
    return errorResponse(
      502,
      "backend_error",
      "搜索服务返回了无效的响应，请稍后重试。",
      { retryable: true },
    );
  }

  const results = fanOutBatchResults(
    deduped,
    backendData.results as SearchBatchResult[],
  );
  return NextResponse.json(
    {
      results,
      meta: {
        requestedLines: validated.items.length,
        uniqueQueries: deduped.jobs.length,
        rateLimit: {
          limit: decision.limit,
          remaining: decision.remaining,
          resetAt: new Date(decision.resetAt).toISOString(),
        },
      },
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
