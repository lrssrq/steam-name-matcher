import { NextResponse } from "next/server";

import type { ApiErrorShape } from "@/types/game";
import type { ServerRuntimeConfig } from "./config";
import { errorResponse } from "./http";

const BACKEND_TIMEOUT_MS = 12_000;

interface BackendCallOptions {
  method?: "GET" | "POST";
  body?: unknown;
  signal?: AbortSignal;
}

export async function callBackend(
  runtime: ServerRuntimeConfig,
  path: string,
  options: BackendCallOptions = {},
): Promise<Response> {
  const signals: AbortSignal[] = [AbortSignal.timeout(BACKEND_TIMEOUT_MS)];
  if (options.signal) signals.push(options.signal);
  const headers: Record<string, string> = {
    Authorization: `Bearer ${runtime.internalApiToken}`,
    Accept: "application/json",
  };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  return fetch(`${runtime.backendUrl}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    cache: "no-store",
    signal: AbortSignal.any(signals),
  });
}

function readBackendError(payload: unknown): ApiErrorShape | null {
  if (!payload || typeof payload !== "object") return null;
  const error = (payload as { error?: unknown }).error;
  if (!error || typeof error !== "object") return null;
  const record = error as Record<string, unknown>;
  if (typeof record.code !== "string" || typeof record.message !== "string") {
    return null;
  }
  return {
    code: record.code,
    message: record.message,
    retryable: typeof record.retryable === "boolean" ? record.retryable : undefined,
    reason: typeof record.reason === "string" ? record.reason : undefined,
  };
}

/**
 * Translate an internal backend failure without exposing upstream details.
 * 401/403 means this Next server's service credentials are wrong, not that the
 * browser session expired, so it is presented as a temporary backend failure.
 */
export async function backendErrorResponse(
  backendRes: Response,
): Promise<NextResponse> {
  let payload: unknown = null;
  try {
    payload = await backendRes.json();
  } catch {
    payload = null;
  }
  const upstream = readBackendError(payload);
  const code = upstream?.code ?? "backend_error";
  if (backendRes.status === 503) {
    if (code === "not_ready") {
      return errorResponse(
        503,
        "not_ready",
        "搜索目录尚在初始化或暂时不可用，请稍后重试。",
        { retryable: true, reason: upstream?.reason },
      );
    }
    if (code === "database_error") {
      return errorResponse(
        503,
        "database_error",
        "目录数据库查询失败，请稍后重试；本次没有把故障当作未匹配。",
        { retryable: true },
      );
    }
    return errorResponse(
      503,
      "backend_unavailable",
      "搜索服务暂时不可用，请稍后重试。",
      { retryable: true },
    );
  }
  if (backendRes.status === 400) {
    return errorResponse(400, "invalid_request", "搜索请求格式无效。");
  }
  return errorResponse(
    502,
    "backend_error",
    "搜索服务暂时不可用，请稍后重试。",
    { retryable: true },
  );
}

export async function backendNetworkErrorResponse(error: unknown) {
  if (error instanceof DOMException && error.name === "AbortError") {
    return errorResponse(499, "request_aborted", "请求已取消。");
  }
  return errorResponse(
    502,
    "backend_unreachable",
    "无法连接搜索服务，请稍后重试。",
    { retryable: true },
  );
}
