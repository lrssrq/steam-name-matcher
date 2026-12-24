import type {
  ApiErrorShape,
  CatalogPicsProgress,
  PublicServerConfig,
  SearchBatchRequestItem,
  SearchBatchResponse,
  SearchOutcome,
} from "@/types/game";
import { FALLBACK_LIMITS, FALLBACK_RATE_LIMIT } from "./constants";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryAfterSeconds: number | undefined;
  readonly retryable: boolean | undefined;

  constructor(
    status: number,
    error: Partial<ApiErrorShape> & { code?: string; message?: string },
    retryAfterSeconds?: number,
  ) {
    super(error.message || "请求失败，请稍后重试。");
    this.name = "ApiError";
    this.status = status;
    this.code = error.code || "request_failed";
    this.retryAfterSeconds = retryAfterSeconds;
    this.retryable = error.retryable;
  }
}

async function responseError(res: Response): Promise<ApiError> {
  let payload: unknown = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  const shape =
    payload && typeof payload === "object"
      ? (payload as { error?: Partial<ApiErrorShape> }).error
      : undefined;
  const retryHeader = Number(res.headers.get("Retry-After"));
  const retryAfterSeconds =
    typeof shape?.retryAfterSeconds === "number"
      ? shape.retryAfterSeconds
      : Number.isFinite(retryHeader) && retryHeader > 0
        ? retryHeader
        : undefined;
  const fallbackMessage =
    res.status === 403
      ? "请先完成人机验证。"
      : res.status === 429
        ? "查询次数已达上限，请稍后重试；已选结果会保留。"
        : `搜索请求失败（HTTP ${res.status}）。`;
  return new ApiError(
    res.status,
    {
      code:
        shape?.code ||
        (res.status === 403
          ? "verification_required"
          : res.status === 429
            ? "rate_limited"
            : "request_failed"),
      message: shape?.message || fallbackMessage,
      retryable: shape?.retryable,
      retryAfterSeconds: shape?.retryAfterSeconds,
    },
    retryAfterSeconds,
  );
}

export async function fetchSession(
  signal?: AbortSignal,
): Promise<PublicServerConfig> {
  const res = await fetch("/api/session", { cache: "no-store", signal });
  if (!res.ok) throw await responseError(res);
  const data = (await res.json()) as Partial<PublicServerConfig>;
  if (typeof data.configured !== "boolean" || typeof data.verified !== "boolean") {
    throw new ApiError(502, {
      code: "invalid_session_response",
      message: "服务配置响应无效。",
    });
  }
  return {
    configured: data.configured,
    verified: data.verified,
    siteKey: typeof data.siteKey === "string" ? data.siteKey : null,
    limits: data.limits ?? FALLBACK_LIMITS,
    rateLimit: data.rateLimit ?? FALLBACK_RATE_LIMIT,
  };
}

export async function verifyTurnstile(token: string): Promise<void> {
  const res = await fetch("/api/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
    cache: "no-store",
  });
  if (!res.ok) throw await responseError(res);
}

export async function fetchCatalogStatus(
  signal?: AbortSignal,
): Promise<CatalogPicsProgress> {
  const res = await fetch("/api/catalog-status", { cache: "no-store", signal });
  if (!res.ok) {
    throw new ApiError(502, {
      code: "catalog_status_unavailable",
      message: "无法读取目录准备状态。",
    });
  }
  const data = (await res.json()) as Partial<CatalogPicsProgress>;
  const numericFields = [
    "pending",
    "complete",
    "unavailable",
    "retry",
    "total",
  ] as const;
  if (
    typeof data.available !== "boolean" ||
    typeof data.enrichmentComplete !== "boolean" ||
    numericFields.some(
      (field) => typeof data[field] !== "number" || data[field] < 0,
    )
  ) {
    throw new ApiError(502, {
      code: "invalid_catalog_status_response",
      message: "目录准备状态响应无效。",
    });
  }
  return {
    available: data.available,
    enrichmentComplete: data.enrichmentComplete,
    pending: data.pending as number,
    complete: data.complete as number,
    unavailable: data.unavailable as number,
    retry: data.retry as number,
    total: data.total as number,
  };
}

export async function searchBatch(
  items: SearchBatchRequestItem[],
  signal?: AbortSignal,
): Promise<SearchBatchResponse> {
  const res = await fetch("/api/search/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
    cache: "no-store",
    signal,
  });
  if (!res.ok) throw await responseError(res);
  const data = (await res.json()) as Partial<SearchBatchResponse>;
  if (!data || !Array.isArray(data.results)) {
    throw new ApiError(502, {
      code: "invalid_search_response",
      message: "搜索服务返回了无效的响应。",
    });
  }
  return data as SearchBatchResponse;
}

/** Single-line endpoint retained alongside the batch proxy. */
export async function searchGame(
  query: string,
  stripPrices = false,
  limit = 10,
  signal?: AbortSignal,
): Promise<SearchOutcome> {
  const params = new URLSearchParams({
    q: query,
    strip_prices: stripPrices ? "true" : "false",
    limit: String(limit),
  });
  const res = await fetch(`/api/search?${params.toString()}`, {
    cache: "no-store",
    signal,
  });
  if (!res.ok) throw await responseError(res);
  const data = (await res.json()) as Partial<SearchOutcome>;
  if (
    !data ||
    typeof data.original_query !== "string" ||
    typeof data.match_type !== "string" ||
    !Array.isArray(data.candidates)
  ) {
    throw new ApiError(502, {
      code: "invalid_search_response",
      message: "搜索服务返回了无效的响应。",
    });
  }
  return data as SearchOutcome;
}
