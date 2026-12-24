"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
} from "react";

import type {
  ApiErrorShape,
  CatalogPicsProgress,
  LineItem,
  LineState,
  ManualSelections,
  PublicServerConfig,
  SearchOutcome,
} from "@/types/game";
import { SEARCH_CONCURRENCY } from "@/lib/constants";
import {
  ApiError,
  fetchCatalogStatus,
  fetchSession,
  searchBatch,
  verifyTurnstile,
} from "@/lib/api";
import {
  conditionKey,
  extractOutcome,
  normalizeQueryText,
} from "@/lib/batch";
import {
  computeBbcodeForLines,
  getLineDisplay,
  reconcileLineIds,
  summarizeSelections,
  validateLineInputs,
} from "@/lib/matcher-state";
import { parseLines, processWithConcurrency } from "@/lib/utils";
import GameResultCard from "./game-result-card";
import BbcodeOutput from "./bbcode-output";
import TurnstileWidget from "./turnstile-widget";

interface SearchJob {
  key: string;
  requestId: string;
  query: string;
  stripPrices: boolean;
  lineIds: string[];
}

export default function GameMatcher() {
  const [rawText, setRawText] = useState("");
  const [lines, setLines] = useState<LineItem[]>([]);
  const [lineStates, setLineStates] = useState<Map<string, LineState>>(
    () => new Map(),
  );
  const [manualSelections, setManualSelections] = useState<ManualSelections>(
    () => new Map(),
  );
  const [stripPrices, setStripPrices] = useState(false);
  const [runtimeConfig, setRuntimeConfig] =
    useState<PublicServerConfig | null>(null);
  const [isVerified, setIsVerified] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [searchPending, setSearchPending] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [picsProgress, setPicsProgress] =
    useState<CatalogPicsProgress | null>(null);

  // Mutable working copies are updated synchronously with their React state so
  // late responses and rapid text edits never depend on a stale render closure.
  const linesRef = useRef<LineItem[]>([]);
  const statesRef = useRef<Map<string, LineState>>(new Map());
  const manualRef = useRef<ManualSelections>(new Map());
  const stripRef = useRef(false);
  const runtimeRef = useRef<PublicServerConfig | null>(null);
  const verifiedRef = useRef(false);
  const queryCacheRef = useRef<Map<string, SearchOutcome>>(new Map());
  const abortRef = useRef<AbortController | null>(null);
  const epochRef = useRef(0);
  const pendingTargetRef = useRef<Set<string> | null>(null);
  const lineCounterRef = useRef(0);

  const makeLineId = useCallback(() => {
    lineCounterRef.current += 1;
    return `line-${lineCounterRef.current.toString(36)}-${Math.random()
      .toString(36)
      .slice(2, 8)}`;
  }, []);

  const updateVerified = useCallback((value: boolean) => {
    verifiedRef.current = value;
    setIsVerified(value);
  }, []);

  const replaceStates = useCallback((next: Map<string, LineState>) => {
    statesRef.current = next;
    setLineStates(next);
  }, []);

  const replaceManual = useCallback((next: ManualSelections) => {
    manualRef.current = next;
    setManualSelections(next);
  }, []);

  const invalidateInFlight = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    epochRef.current += 1;
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetchSession(controller.signal)
      .then((config) => {
        if (controller.signal.aborted) return;
        runtimeRef.current = config;
        setRuntimeConfig(config);
        updateVerified(config.verified);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof DOMException && error.name === "AbortError") return;
        setGlobalError("无法检查搜索服务状态，请刷新页面后重试。");
      });
    return () => controller.abort();
  }, [updateVerified]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const loadStatus = async () => {
      try {
        const status = await fetchCatalogStatus();
        if (cancelled) return;
        setPicsProgress(status);
        if (!status.enrichmentComplete) {
          timer = setTimeout(() => {
            void loadStatus();
          }, 30_000);
        }
      } catch {
        if (cancelled) return;
        timer = setTimeout(() => {
          void loadStatus();
        }, 60_000);
      }
    };
    void loadStatus();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      epochRef.current += 1;
    };
  }, []);

  const startSearch = useCallback(
    (targetIds?: Set<string> | null) => {
      const config = runtimeRef.current;
      if (!config || !config.configured) {
        setGlobalError("搜索服务配置不完整，暂时不可用。");
        return;
      }
      const activeLines = linesRef.current;
      if (activeLines.length === 0) return;
      const invalid = validateLineInputs(activeLines, config.limits);
      if (invalid) {
        setGlobalError(invalid);
        return;
      }

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const epoch = epochRef.current + 1;
      epochRef.current = epoch;
      setGlobalError(null);
      setSearchPending(false);

      const nextStates = new Map(statesRef.current);
      const keyToIds = new Map<string, string[]>();
      const jobsByKey = new Map<
        string,
        { query: string; stripPrices: boolean }
      >();
      const targets = targetIds ?? null;

      for (const line of activeLines) {
        if (targets && !targets.has(line.id)) {
          // A targeted retry aborts any earlier batch.  Non-target rows that
          // were still loading in that batch must not be left spinning with
          // no request left to finish them.
          const existing = nextStates.get(line.id);
          if (!existing || existing.status === "loading") {
            nextStates.set(line.id, { status: "idle" });
          }
          continue;
        }
        const query = normalizeQueryText(line.text);
        const strip = stripRef.current;
        const key = conditionKey(query, strip);
        const cached = queryCacheRef.current.get(key);
        if (cached) {
          nextStates.set(line.id, { status: "done", outcome: cached });
          continue;
        }
        nextStates.set(line.id, { status: "loading" });
        const ids = keyToIds.get(key);
        if (ids) {
          ids.push(line.id);
        } else {
          keyToIds.set(key, [line.id]);
          jobsByKey.set(key, { query, stripPrices: strip });
        }
      }

      const pruned = new Map<string, LineState>();
      for (const line of activeLines) {
        const state = nextStates.get(line.id);
        if (state) pruned.set(line.id, state);
      }
      replaceStates(pruned);

      if (keyToIds.size === 0) return;

      const jobs: SearchJob[] = Array.from(jobsByKey.entries()).map(
        ([key, job], index) => ({
          key,
          requestId: `job-${index}`,
          query: job.query,
          stripPrices: job.stripPrices,
          lineIds: keyToIds.get(key) ?? [],
        }),
      );
      const effectiveBatchSize = Math.max(
        1,
        Math.min(config.limits.batchSize, config.rateLimit.queries),
      );
      const chunks: SearchJob[][] = [];
      for (let i = 0; i < jobs.length; i += effectiveBatchSize) {
        chunks.push(jobs.slice(i, i + effectiveBatchSize));
      }

      const applyStateToIds = (ids: string[], state: LineState) => {
        if (epochRef.current !== epoch) return;
        const activeIds = new Set(linesRef.current.map((line) => line.id));
        const next = new Map(statesRef.current);
        let changed = false;
        for (const id of ids) {
          if (!activeIds.has(id)) continue;
          next.set(id, state);
          changed = true;
        }
        if (changed) replaceStates(next);
      };

      const failOutstanding = (error: ApiErrorShape) => {
        if (epochRef.current !== epoch) return;
        const next = new Map(statesRef.current);
        let changed = false;
        for (const [id, state] of next) {
          if (state.status === "loading") {
            next.set(id, { status: "error", error });
            changed = true;
          }
        }
        if (changed) replaceStates(next);
      };

      const run = async () => {
        await processWithConcurrency(
          chunks,
          SEARCH_CONCURRENCY,
          async (chunk) => {
            if (controller.signal.aborted || epochRef.current !== epoch) return;
            let response;
            try {
              response = await searchBatch(
                chunk.map((job) => ({
                  id: job.requestId,
                  query: job.query,
                  stripPrices: job.stripPrices,
                })),
                controller.signal,
              );
            } catch (error: unknown) {
              if (controller.signal.aborted || epochRef.current !== epoch) {
                return;
              }
              if (error instanceof DOMException && error.name === "AbortError") {
                return;
              }
              const apiError =
                error instanceof ApiError
                  ? error
                  : new ApiError(0, {
                      code: "network_error",
                      message: "无法连接搜索服务，请稍后重试。",
                      retryable: true,
                    });

              const seconds =
                apiError.retryAfterSeconds ?? config.rateLimit.windowSeconds;
              if (
                apiError.status === 403 ||
                apiError.code === "verification_required"
              ) {
                updateVerified(false);
                setSearchPending(true);
                pendingTargetRef.current = null;
                failOutstanding({
                  code: "verification_required",
                  message: "验证已过期，请完成验证后重试该条目。",
                  retryable: true,
                });
                setGlobalError(
                  "验证已过期，请完成验证；已完成和已手选的结果已保留。",
                );
                controller.abort();
                return;
              }
              if (apiError.status === 429) {
                failOutstanding({
                  code: "rate_limited",
                  message: `查询次数已达上限，请 ${seconds} 秒后重试。`,
                  retryable: true,
                });
                setGlobalError(
                  `查询次数已达上限，请 ${seconds} 秒后重试；已完成和已手选的结果已保留。`,
                );
                controller.abort();
                return;
              }
              failOutstanding({
                code: apiError.code,
                message: apiError.message,
                retryable: apiError.retryable,
              });
              setGlobalError(
                `${apiError.message} 已完成和已手选的结果已保留，可稍后重试失败的条目。`,
              );
              controller.abort();
              return;
            }

            if (controller.signal.aborted || epochRef.current !== epoch) return;
            const resultById = new Map(
              response.results.map((result) => [result.id, result]),
            );
            for (const job of chunk) {
              if (epochRef.current !== epoch) return;
              const result = resultById.get(job.requestId);
              if (!result) {
                applyStateToIds(job.lineIds, {
                  status: "error",
                  error: {
                    code: "missing_result",
                    message: "搜索服务没有返回该条目的结果，请重试。",
                    retryable: true,
                  },
                });
                continue;
              }
              if (!result.ok) {
                applyStateToIds(job.lineIds, {
                  status: "error",
                  error: result.error ?? {
                    code: "item_error",
                    message: "该条目搜索失败，请重试。",
                    retryable: true,
                  },
                });
                continue;
              }
              const outcome = extractOutcome(result);
              if (!outcome) {
                applyStateToIds(job.lineIds, {
                  status: "error",
                  error: {
                    code: "invalid_outcome",
                    message: "搜索服务返回了不完整的结果，请重试。",
                    retryable: true,
                  },
                });
                continue;
              }
              queryCacheRef.current.set(job.key, outcome);
              applyStateToIds(job.lineIds, { status: "done", outcome });
            }
          },
          controller.signal,
        );
      };

      void run().catch(() => {
        if (controller.signal.aborted || epochRef.current !== epoch) return;
        failOutstanding({
          code: "client_error",
          message: "搜索时发生错误，请重试未完成的条目。",
          retryable: true,
        });
        setGlobalError("搜索时发生错误，请重试未完成的条目。已完成结果不受影响。");
      });
    },
    [replaceStates, updateVerified],
  );

  const handleTextChange = useCallback(
    (event: ChangeEvent<HTMLTextAreaElement>) => {
      const nextRaw = event.target.value;
      invalidateInFlight();
      pendingTargetRef.current = null;
      setRawText(nextRaw);

      const nextLines = reconcileLineIds(
        linesRef.current,
        parseLines(nextRaw),
        makeLineId,
      );
      linesRef.current = nextLines;
      setLines(nextLines);
      const activeIds = new Set(nextLines.map((line) => line.id));

      const nextStates = new Map<string, LineState>();
      for (const line of nextLines) {
        const state = statesRef.current.get(line.id);
        if (!state) continue;
        nextStates.set(
          line.id,
          state.status === "loading" ? { status: "idle" } : state,
        );
      }
      replaceStates(nextStates);

      const nextManual: ManualSelections = new Map();
      for (const [id, appId] of manualRef.current) {
        if (activeIds.has(id)) nextManual.set(id, appId);
      }
      replaceManual(nextManual);
      setGlobalError(null);
    },
    [invalidateInFlight, makeLineId, replaceManual, replaceStates],
  );

  const handleToggleStripPrices = useCallback(
    (checked: boolean) => {
      invalidateInFlight();
      pendingTargetRef.current = null;
      stripRef.current = checked;
      setStripPrices(checked);
      replaceStates(new Map());
      setSearchPending(false);
      setGlobalError(null);
    },
    [invalidateInFlight, replaceStates],
  );

  const handleSelect = useCallback(
    (lineId: string, appId: number) => {
      const state = statesRef.current.get(lineId);
      if (
        !state ||
        state.status !== "done" ||
        !state.outcome.candidates.some(
          (candidate) => candidate.app_id === appId,
        )
      ) {
        return;
      }
      const next = new Map(manualRef.current);
      next.set(lineId, appId);
      replaceManual(next);
    },
    [replaceManual],
  );

  const handleConfirm = useCallback(
    (lineId: string) => {
      const state = statesRef.current.get(lineId);
      const display = getLineDisplay(lineId, state, manualRef.current);
      if (!display.candidate) return;
      const next = new Map(manualRef.current);
      next.set(lineId, display.candidate.app_id);
      replaceManual(next);
    },
    [replaceManual],
  );

  const handleResetSelection = useCallback(
    (lineId: string) => {
      if (!manualRef.current.has(lineId)) return;
      const next = new Map(manualRef.current);
      next.delete(lineId);
      replaceManual(next);
    },
    [replaceManual],
  );

  const handleRetry = useCallback(
    (lineId: string) => {
      const config = runtimeRef.current;
      if (!config || !config.configured) {
        setGlobalError("搜索服务配置不完整，暂时不可用。");
        return;
      }
      const state = statesRef.current.get(lineId);
      if (!state || state.status === "loading") return;
      if (!verifiedRef.current) {
        pendingTargetRef.current = new Set([lineId]);
        setSearchPending(true);
        return;
      }
      startSearch(new Set([lineId]));
    },
    [startSearch],
  );

  const handleSearch = useCallback(() => {
    const config = runtimeRef.current;
    if (!config) {
      setGlobalError("正在检查搜索服务配置，请稍后再试。");
      return;
    }
    if (!config.configured) {
      setGlobalError("搜索服务配置不完整，暂时不可用。");
      return;
    }
    const invalid = validateLineInputs(linesRef.current, config.limits);
    if (invalid) {
      setGlobalError(invalid);
      return;
    }
    if (linesRef.current.length === 0) return;
    if (!verifiedRef.current) {
      pendingTargetRef.current = null;
      setSearchPending(true);
      return;
    }
    pendingTargetRef.current = null;
    startSearch();
  }, [startSearch]);

  const handleVerify = useCallback(
    async (token: string) => {
      setVerifying(true);
      try {
        await verifyTurnstile(token);
        updateVerified(true);
        setSearchPending(false);
        setGlobalError(null);
        const targets = pendingTargetRef.current;
        pendingTargetRef.current = null;
        startSearch(targets ?? undefined);
      } catch (error: unknown) {
        updateVerified(false);
        setSearchPending(false);
        const message =
          error instanceof ApiError
            ? error.message
            : "人机验证失败，请重新点击搜索并再次验证。";
        setGlobalError(message);
      } finally {
        setVerifying(false);
      }
    },
    [startSearch, updateVerified],
  );

  const validationError = useMemo(
    () =>
      runtimeConfig ? validateLineInputs(lines, runtimeConfig.limits) : null,
    [lines, runtimeConfig],
  );
  const isSearching = useMemo(
    () =>
      Array.from(lineStates.values()).some((state) => state.status === "loading"),
    [lineStates],
  );
  const hasResults = useMemo(
    () =>
      lines.some((line) => {
        const state = lineStates.get(line.id);
        return Boolean(state && state.status !== "idle");
      }),
    [lines, lineStates],
  );
  const bbcode = useMemo(
    () => computeBbcodeForLines(lines, lineStates, manualSelections),
    [lines, lineStates, manualSelections],
  );
  const summary = useMemo(
    () => summarizeSelections(lines, lineStates, manualSelections),
    [lines, lineStates, manualSelections],
  );
  const configUnavailable =
    runtimeConfig !== null && !runtimeConfig.configured;

  return (
    <div
      data-testid="matcher-layout"
      className="mx-auto flex h-full min-h-0 w-full max-w-[1500px] flex-col gap-2.5 px-3 py-2.5 sm:px-4"
    >
      <header className="flex shrink-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5">
        <h1 className="text-xl font-bold text-steam-text tracking-tight">
          Steam Name Matcher
        </h1>
        <p className="text-xs text-steam-text-muted">
          每行粘贴一个游戏名；支持去价格、批量搜索、逐行手选，并生成 Steam
          BBCode 链接。
        </p>
      </header>

      <div
        data-testid="matcher-columns"
        className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-y-auto lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.25fr)] lg:overflow-hidden"
      >
        <section
          aria-label="输入与搜索"
          className="flex min-h-[15rem] flex-col gap-2 overflow-y-auto rounded-lg border border-white/5 bg-steam-surface/25 p-3 lg:min-h-0"
        >
          <textarea
            aria-label="游戏名称，每行一个"
            value={rawText}
            onChange={handleTextChange}
            placeholder={"Counter-Strike 2\nPortal 2\nPortal 2 15r\n..."}
            rows={7}
            spellCheck={false}
            className="min-h-[8rem] w-full flex-1 resize-none overflow-y-auto bg-steam-surface
                       border border-white/10 rounded-lg p-3
                       text-steam-text placeholder:text-steam-text-muted/50
                       focus:outline-none focus:ring-2 focus:ring-steam-accent/50 focus:border-steam-accent/30
                       text-sm leading-relaxed transition-shadow"
          />
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-xs text-steam-text-muted">
                {lines.length > 0
                  ? `检测到 ${lines.length} 行`
                  : "请在上方输入游戏名称"}
              </span>
              <label className="flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={stripPrices}
                  onChange={(event) =>
                    handleToggleStripPrices(event.target.checked)
                  }
                  className="w-3.5 h-3.5 rounded border-steam-text-muted/40
                             bg-steam-bg accent-steam-accent cursor-pointer"
                />
                <span className="text-xs text-steam-text-muted hover:text-steam-text transition-colors">
                  去价格
                </span>
              </label>
              {runtimeConfig && (
                <span className="text-[11px] text-steam-text-muted/80">
                  最多 {runtimeConfig.limits.maxLines} 行 · 每行最多{" "}
                  {runtimeConfig.limits.maxLineLength} 字符
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={handleSearch}
              disabled={
                !runtimeConfig?.configured ||
                lines.length === 0 ||
                isSearching ||
                Boolean(validationError)
              }
              className="px-4 py-1.5 text-sm rounded-md transition-colors
                         bg-steam-accent/15 text-steam-accent border border-steam-accent/30
                         hover:bg-steam-accent/25 hover:border-steam-accent/50
                         disabled:opacity-30 disabled:cursor-not-allowed
                         active:scale-[0.97]"
            >
              {isSearching ? "搜索中…" : "搜索"}
            </button>
          </div>

          {configUnavailable && (
            <div
              role="alert"
              className="shrink-0 rounded-md border border-steam-error/30 bg-steam-error/10 px-3 py-2 text-xs text-steam-error"
            >
              搜索服务配置不完整，暂时不可用。请联系站点管理员检查人机验证、会话和内部
              API 配置。
            </div>
          )}

          {picsProgress?.available &&
            !picsProgress.enrichmentComplete &&
            picsProgress.pending > 0 && (
              <div
                role="status"
                data-testid="pics-progress-hint"
                className="shrink-0 rounded-md border border-steam-accent/30 bg-steam-accent/10 px-3 py-2 text-xs text-steam-text-muted"
              >
                <span className="font-medium text-steam-text">
                  正在准备本地化名字。
                </span>{" "}
                当前可以先搜索英文名或商店默认名称，本地化别名会在后台逐步补齐。
                <span className="mt-0.5 block text-[11px] text-steam-text-muted/80">
                  已处理{" "}
                  {picsProgress.complete + picsProgress.unavailable} /{" "}
                  {picsProgress.total} 个应用
                </span>
              </div>
            )}

          {globalError && (
            <div
              role="alert"
              className="shrink-0 rounded-md border border-steam-error/30 bg-steam-error/10 px-3 py-2 text-xs text-steam-error"
            >
              {globalError}
            </div>
          )}

          {validationError && (
            <div
              role="alert"
              className="shrink-0 rounded-md border border-steam-warning/30 bg-steam-warning/10 px-3 py-2 text-xs text-steam-warning"
            >
              {validationError}
            </div>
          )}

          {searchPending && !isVerified && runtimeConfig?.configured && (
            <div className="shrink-0 rounded-md border border-steam-warning/20 bg-steam-surface/50 p-3">
              <p className="text-xs text-steam-text mb-2">
                {verifying ? "正在验证…" : "请完成人机验证以启用搜索"}
              </p>
              {runtimeConfig.siteKey && (
                <TurnstileWidget
                  siteKey={runtimeConfig.siteKey}
                  onVerify={handleVerify}
                  onError={(message) => setGlobalError(message)}
                />
              )}
            </div>
          )}
        </section>

        <section
          aria-labelledby="results-heading"
          className="flex min-h-[15rem] max-h-[55dvh] flex-col gap-1.5 overflow-hidden rounded-lg border border-white/5 bg-steam-bg/20 p-2 lg:min-h-0 lg:max-h-none"
        >
          <div className="flex shrink-0 flex-wrap items-baseline justify-between gap-2 px-1">
            <h2
              id="results-heading"
              className="text-sm font-medium text-steam-text-muted uppercase tracking-wider"
            >
              结果
            </h2>
            {hasResults && (
              <span className="text-[11px] text-steam-text-muted/80">
                共 {lines.length} 行 · 列表在窗口内滚动
              </span>
            )}
          </div>

          {hasResults ? (
            <>
              <div
                role="region"
                aria-label="匹配结果列表"
                aria-describedby="result-state-help"
                tabIndex={0}
                data-testid="results-window"
                className="min-h-0 flex-1 space-y-1 overflow-y-auto overscroll-contain rounded-lg border border-white/5 bg-steam-bg/35 p-1 pr-2 focus:outline-none focus:ring-2 focus:ring-steam-accent/40"
              >
                {lines.map((line) => {
                  const state = lineStates.get(line.id);
                  return (
                    <GameResultCard
                      key={line.id}
                      line={line}
                      state={state}
                      display={getLineDisplay(
                        line.id,
                        state,
                        manualSelections,
                      )}
                      onSelect={(appId) => handleSelect(line.id, appId)}
                      onConfirm={() => handleConfirm(line.id)}
                      onReset={() => handleResetSelection(line.id)}
                      onRetry={() => handleRetry(line.id)}
                    />
                  );
                })}
              </div>
              <p
                id="result-state-help"
                className="shrink-0 px-1 text-[11px] leading-4 text-steam-text-muted"
              >
                <span className="text-steam-success">精确</span>
                ：原名或本地化名唯一命中。
                <span className="text-steam-warning">待复查</span>
                ：同名不同 AppID 会列出多个精确候选；没有精确命中时，短词或拼写变体
                （例如输入 <code>Port</code>）会尝试模糊候选，可展开选择或确认当前。
                <span className="text-steam-error">未匹配</span>
                ：没有任何通过阈值的候选，通常是名称完全无关或输入过短。
              </p>
            </>
          ) : (
            <div className="flex min-h-[8rem] flex-1 flex-col items-center justify-center rounded-lg border border-dashed border-white/10 px-4 text-center text-sm text-steam-text-muted">
              <span>搜索结果会按输入顺序显示在这里。</span>
              <span className="mt-1 text-xs">
                待搜索、未匹配和请求失败的行不会生成 BBCode 链接。
              </span>
            </div>
          )}
        </section>
      </div>

      {hasResults && (
        <div className="shrink-0" data-testid="bbcode-panel">
          <BbcodeOutput value={bbcode} summary={summary} />
        </div>
      )}
    </div>
  );
}
