import type {
  RuntimeLimits,
  SearchBatchRequestItem,
  SearchBatchResult,
  SearchOutcome,
} from "@/types/game";

export function normalizeQueryText(query: string): string {
  return query.trim().replace(/\s+/g, " ");
}

export function conditionKey(query: string, stripPrices: boolean): string {
  return `${stripPrices ? "1" : "0"}\u0000${normalizeQueryText(query)}`;
}

export type BatchValidationResult =
  | { ok: true; items: SearchBatchRequestItem[] }
  | { ok: false; error: string };

export function validateAndNormalizeBatch(
  rawItems: unknown,
  limits: Pick<RuntimeLimits, "maxLines" | "maxLineLength">,
): BatchValidationResult {
  if (!Array.isArray(rawItems)) {
    return { ok: false, error: "items 必须是数组。" };
  }
  if (rawItems.length < 1 || rawItems.length > limits.maxLines) {
    return {
      ok: false,
      error: `items 数量必须在 1 到 ${limits.maxLines} 之间。`,
    };
  }
  const items: SearchBatchRequestItem[] = [];
  const seenIds = new Set<string>();
  for (let index = 0; index < rawItems.length; index += 1) {
    const raw = rawItems[index];
    if (!raw || typeof raw !== "object") {
      return { ok: false, error: `items[${index}] 必须是对象。` };
    }
    const candidate = raw as Record<string, unknown>;
    const id = candidate.id;
    if (typeof id !== "string" || !id.trim() || id.length > 128) {
      return {
        ok: false,
        error: `items[${index}].id 必须是 1–128 个字符的字符串。`,
      };
    }
    if (seenIds.has(id)) {
      return { ok: false, error: `items[${index}].id 重复。` };
    }
    seenIds.add(id);
    if (typeof candidate.query !== "string") {
      return { ok: false, error: `items[${index}].query 必须是字符串。` };
    }
    const query = normalizeQueryText(candidate.query);
    if (!query) {
      return { ok: false, error: `items[${index}].query 不能为空。` };
    }
    if (query.length > limits.maxLineLength) {
      return {
        ok: false,
        error: `items[${index}].query 超过 ${limits.maxLineLength} 个字符。`,
      };
    }
    if (typeof candidate.stripPrices !== "boolean") {
      return {
        ok: false,
        error: `items[${index}].stripPrices 必须是布尔值。`,
      };
    }
    items.push({ id, query, stripPrices: candidate.stripPrices });
  }
  return { ok: true, items };
}

export interface DedupedBatch {
  jobs: SearchBatchRequestItem[];
  /** original item id -> representative job id */
  itemToJob: Map<string, string>;
  /** representative job id -> all original item ids */
  jobToItems: Map<string, string[]>;
}

/**
 * Collapse identical query+stripPrices conditions before counting rate-limit
 * cost or calling the Python API.  The representative job keeps the first
 * original item id, and fan-out restores every original line id afterwards.
 */
export function dedupeBatchItems(items: SearchBatchRequestItem[]): DedupedBatch {
  const byCondition = new Map<string, string>();
  const jobs: SearchBatchRequestItem[] = [];
  const itemToJob = new Map<string, string>();
  const jobToItems = new Map<string, string[]>();
  for (const item of items) {
    const key = conditionKey(item.query, item.stripPrices);
    let representative = byCondition.get(key);
    if (!representative) {
      representative = item.id;
      byCondition.set(key, representative);
      jobs.push({ ...item });
      jobToItems.set(representative, []);
    }
    itemToJob.set(item.id, representative);
    jobToItems.get(representative)?.push(item.id);
  }
  return { jobs, itemToJob, jobToItems };
}

export function isSearchOutcome(value: unknown): value is SearchOutcome {
  if (!value || typeof value !== "object") return false;
  const outcome = value as Record<string, unknown>;
  return (
    typeof outcome.original_query === "string" &&
    typeof outcome.query_used === "string" &&
    (outcome.price === null || typeof outcome.price === "string") &&
    typeof outcome.strip_prices === "boolean" &&
    ["exact", "exact_ambiguous", "fuzzy", "none"].includes(
      String(outcome.match_type),
    ) &&
    typeof outcome.match_basis === "string" &&
    typeof outcome.review_required === "boolean" &&
    Array.isArray(outcome.candidates)
  );
}

export function extractOutcome(
  result: SearchBatchResult,
): SearchOutcome | null {
  const { id, ok, error, ...rest } = result;
  void id;
  void ok;
  void error;
  return isSearchOutcome(rest) ? rest : null;
}

/** Fan unique backend outcomes back out to every original line id. */
export function fanOutBatchResults(
  deduped: DedupedBatch,
  backendResults: SearchBatchResult[],
): SearchBatchResult[] {
  const outcomesById = new Map<string, SearchBatchResult>();
  for (const result of backendResults) {
    outcomesById.set(result.id, result);
  }
  const output: SearchBatchResult[] = [];
  for (const [jobId, originalIds] of deduped.jobToItems) {
    const result = outcomesById.get(jobId);
    for (const originalId of originalIds) {
      if (!result || result.ok !== true || !extractOutcome(result)) {
        output.push({
          id: originalId,
          ok: false,
          error:
            result?.error ?? {
              code: "backend_invalid_response",
              message: "搜索服务返回了不完整的结果，请重试。",
              retryable: true,
            },
        });
        continue;
      }
      output.push({ ...result, id: originalId });
    }
  }
  return output;
}
