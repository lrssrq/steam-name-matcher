"use client";

import { useState } from "react";
import type { LineItem, LineState } from "@/types/game";
import type { DisplayTone, LineDisplay } from "@/lib/matcher-state";
import { describeMatchBasis } from "@/lib/matcher-state";
import { STEAM_STORE_URL } from "@/lib/constants";

function storeUrl(appId: number) {
  return `${STEAM_STORE_URL}/${appId}`;
}

const TONE_BADGE: Record<DisplayTone, string> = {
  idle: "text-steam-text-muted bg-white/5 border-white/10",
  loading: "text-steam-accent bg-steam-accent/10 border-steam-accent/20",
  exact: "text-steam-success bg-steam-success/10 border-steam-success/30",
  manual: "text-steam-success bg-steam-success/10 border-steam-success/30",
  review: "text-steam-warning bg-steam-warning/10 border-steam-warning/30",
  "not-found": "text-steam-error bg-steam-error/10 border-steam-error/30",
  error: "text-steam-error bg-steam-error/10 border-steam-error/30",
};

interface Props {
  line: LineItem;
  state: LineState | undefined;
  display: LineDisplay;
  onSelect: (appId: number) => void;
  onConfirm: () => void;
  onReset: () => void;
  onRetry: () => void;
}

export default function GameResultCard({
  line,
  state,
  display,
  onSelect,
  onConfirm,
  onReset,
  onRetry,
}: Props) {
  const [expanded, setExpanded] = useState(false);
  const outcome = state?.status === "done" ? state.outcome : null;
  const candidates = outcome?.candidates ?? [];
  const selected = display.candidate;
  const error = state?.status === "error" ? state.error : null;

  return (
    <div
      data-testid="result-card"
      className="bg-steam-surface/55 rounded-md border border-white/5 overflow-hidden"
    >
      <div className="flex flex-wrap items-start gap-3 px-3 py-2.5 min-h-[44px]">
        <div className="mt-0.5 shrink-0">
          <StatusIcon tone={display.tone} />
        </div>

        <div className="min-w-[180px] flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="break-words text-steam-text text-sm font-medium">
              {line.text}
            </span>
            <span
              data-testid={`status-${line.id}`}
              data-tone={display.tone}
              className={`rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4 ${TONE_BADGE[display.tone]}`}
            >
              {display.label}
            </span>
          </div>

          {outcome && (
            <p className="mt-1 break-words text-[11px] leading-5 text-steam-text-muted">
              实际查询：{outcome.query_used}
              {outcome.price ? ` · 识别价格：${outcome.price}` : ""}
              {" · "}依据：
              {describeMatchBasis(
                selected?.match_basis ?? outcome.match_basis,
                outcome.match_type,
              )}
              {outcome.match_type === "exact_ambiguous"
                ? ` · ${outcome.exact_match_count} 个同名精确结果`
                : ""}
            </p>
          )}

          {error && (
            <p className="mt-1 text-xs text-steam-error" role="status">
              {error.message}
            </p>
          )}

          {state?.status === "loading" && (
            <p className="mt-1 text-[11px] text-steam-text-muted">正在查询目录…</p>
          )}
          {display.tone === "idle" && (
            <p className="mt-1 text-[11px] text-steam-text-muted">
              新增或修改的行尚未搜索；已完成的其它行不受影响。
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 shrink-0">
          {state?.status === "error" && (
            <button
              type="button"
              onClick={onRetry}
              className="rounded border border-steam-error/30 bg-steam-error/10 px-2 py-1 text-xs text-steam-error transition-colors hover:bg-steam-error/20"
            >
              重试
            </button>
          )}

          {selected && (
            <a
              href={storeUrl(selected.app_id)}
              target="_blank"
              rel="noopener noreferrer"
              title={selected.name}
              className="max-w-[240px] truncate text-xs font-medium text-steam-accent hover:underline"
            >
              {selected.name}
              <span className="ml-1 font-mono text-steam-text-muted">
                ({selected.app_id})
              </span>
            </a>
          )}

          {candidates.length > 0 && (
            <>
              {display.tone === "review" && (
                <button
                  type="button"
                  onClick={onConfirm}
                  className="rounded border border-steam-warning/30 bg-steam-warning/10 px-2 py-1 text-xs text-steam-warning transition-colors hover:bg-steam-warning/20"
                >
                  确认当前
                </button>
              )}
              {display.tone === "manual" && (
                <button
                  type="button"
                  onClick={onReset}
                  className="rounded border border-white/10 px-2 py-1 text-xs text-steam-text-muted transition-colors hover:bg-steam-surface-hover hover:text-steam-text"
                >
                  恢复自动
                </button>
              )}
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setExpanded((value) => !value)}
                className="inline-flex items-center gap-1 rounded border border-white/10 px-2 py-1 text-xs text-steam-text-muted transition-colors hover:bg-steam-surface-hover hover:text-steam-text"
              >
                {candidates.length} 个候选
                <svg
                  aria-hidden="true"
                  className={`h-3.5 w-3.5 transition-transform ${expanded ? "rotate-180" : ""}`}
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M19 9l-7 7-7-7"
                  />
                </svg>
              </button>
            </>
          )}
        </div>
      </div>

      {expanded && candidates.length > 0 && (
        <div className="border-t border-white/5 px-3 py-2">
          <div
            role="radiogroup"
            aria-label={`为 ${line.text} 选择匹配游戏`}
            className="space-y-1"
          >
            {candidates.map((candidate) => {
              const isSelected = selected?.app_id === candidate.app_id;
              return (
                <div
                  key={candidate.app_id}
                  className={`flex items-center gap-2 rounded pr-2 transition-colors ${
                    isSelected
                      ? "bg-steam-accent/15 text-steam-accent"
                      : "text-steam-text hover:bg-steam-surface-hover"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    onClick={() => onSelect(candidate.app_id)}
                    className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-sm"
                  >
                    <span
                      aria-hidden="true"
                      className={`flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border-2 ${
                        isSelected
                          ? "border-steam-accent"
                          : "border-steam-text-muted/40"
                      }`}
                    >
                      {isSelected && (
                        <span className="h-1.5 w-1.5 rounded-full bg-steam-accent" />
                      )}
                    </span>
                    <span className="truncate">{candidate.name}</span>
                    <span className="shrink-0 font-mono text-xs text-steam-text-muted">
                      {candidate.app_id}
                    </span>
                  </button>
                  <a
                    href={storeUrl(candidate.app_id)}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label={`在 Steam 查看 ${candidate.name}`}
                    className="shrink-0 text-xs text-steam-accent hover:underline"
                  >
                    Steam ↗
                  </a>
                </div>
              );
            })}
          </div>
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-steam-text-muted">
            <span>
              匹配依据：
              {describeMatchBasis(
                selected?.match_basis ?? outcome?.match_basis ?? "none",
              )}
              {selected?.matched_language
                ? ` · 语言 ${selected.matched_language}`
                : ""}
              {selected ? ` · 排序分 ${selected.score}` : ""}
            </span>
            <span>
              黄色结果同样进入 BBCode；改选或“确认当前”后本行标为“已手选”并从待复查数量中扣除。
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

function StatusIcon({ tone }: { tone: DisplayTone }) {
  switch (tone) {
    case "idle":
      return <span className="block h-4 w-4 rounded-full border border-steam-text-muted/30" />;
    case "loading":
      return (
        <span className="block h-4 w-4 animate-spin rounded-full border-2 border-steam-accent/30 border-t-steam-accent" />
      );
    case "exact":
    case "manual":
      return (
        <svg
          aria-hidden="true"
          className="h-4 w-4 text-steam-success"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2.5}
            d="M5 13l4 4L19 7"
          />
        </svg>
      );
    case "review":
      return (
        <svg
          aria-hidden="true"
          className="h-4 w-4 text-steam-warning"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M12 9v4m0 4h.01M10.3 4.3L2.7 17.7A2 2 0 004.4 20h15.2a2 2 0 001.7-2.3L13.7 4.3a2 2 0 00-3.4 0z"
          />
        </svg>
      );
    case "not-found":
      return (
        <svg
          aria-hidden="true"
          className="h-4 w-4 text-steam-error"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M6 18L18 6M6 6l12 12"
          />
        </svg>
      );
    case "error":
      return (
        <svg
          aria-hidden="true"
          className="h-4 w-4 text-steam-error"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M12 8v4m0 4h.01M12 3l9 16H3L12 3z"
          />
        </svg>
      );
  }
}
