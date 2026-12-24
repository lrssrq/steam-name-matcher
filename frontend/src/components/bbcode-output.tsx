"use client";

import { useRef, useState } from "react";
import type { SelectionSummary } from "@/lib/matcher-state";

interface Props {
  value: string;
  summary: SelectionSummary;
}

export default function BbcodeOutput({ value, summary }: Props) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [copied, setCopied] = useState(false);
  const [fallback, setFallback] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setFallback(false);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setFallback(true);
      const ta = textareaRef.current;
      if (ta) {
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
      }
    }
  };

  return (
    <div className="bg-steam-surface rounded-lg p-3 border border-white/5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
        <h2 className="text-sm font-medium text-steam-text-muted uppercase tracking-wider">
          BBCode 输出
          {summary.links > 0 && (
            <span className="ml-2 text-steam-accent normal-case">
              {summary.links} 条链接
            </span>
          )}
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-steam-text-muted">待复查</span>
          <span
            aria-label={`待复查 ${summary.review} 条`}
            className={`min-w-6 rounded-full px-2 py-0.5 text-center text-xs font-semibold ${
              summary.review > 0
                ? "bg-steam-warning/15 text-steam-warning"
                : "bg-white/5 text-steam-text-muted"
            }`}
          >
            {summary.review}
          </span>
          <span className="text-xs text-steam-text-muted">未匹配</span>
          <span
            aria-label={`未匹配 ${summary.unmatched} 条`}
            className={`min-w-6 rounded-full px-2 py-0.5 text-center text-xs font-semibold ${
              summary.unmatched > 0
                ? "bg-steam-error/15 text-steam-error"
                : "bg-white/5 text-steam-text-muted"
            }`}
          >
            {summary.unmatched}
          </span>
          {summary.manual > 0 && (
            <span
              aria-label={`已手选 ${summary.manual} 条`}
              className="rounded-full bg-steam-success/10 px-2 py-0.5 text-xs text-steam-success"
            >
              已手选 {summary.manual}
            </span>
          )}
          {summary.errors > 0 && (
            <span className="rounded-full bg-steam-error/10 px-2 py-0.5 text-xs text-steam-error">
              失败 {summary.errors}
            </span>
          )}
          <button
            type="button"
            onClick={handleCopy}
            disabled={!value}
            className="px-4 py-1.5 text-sm rounded-md transition-colors
                       bg-steam-accent/15 text-steam-accent border border-steam-accent/30
                       hover:bg-steam-accent/25 hover:border-steam-accent/50
                       disabled:opacity-30 disabled:cursor-not-allowed
                       active:scale-[0.97]"
          >
            {copied ? "已复制" : "复制 BBCode"}
          </button>
        </div>
      </div>
      <textarea
        ref={textareaRef}
        readOnly
        value={value}
        aria-label="BBCode 输出内容"
        placeholder="搜索结果会按输入顺序显示在这里；未匹配、待搜索和请求失败的行不会生成链接。"
        className="w-full h-20 bg-steam-bg text-steam-text rounded-md p-2
                   font-mono text-xs leading-relaxed resize-none
                   border border-white/5 focus:outline-none
                   placeholder:text-steam-text-muted/50"
      />
      {fallback && (
        <p className="mt-2 text-xs text-steam-warning">
          剪贴板访问被拒绝——已选中上方文本，请按 Ctrl+C 复制。
        </p>
      )}
    </div>
  );
}
