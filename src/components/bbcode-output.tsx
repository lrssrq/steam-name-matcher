"use client";

import { useRef, useState } from "react";

interface Props {
  value: string;
}

export default function BbcodeOutput({ value }: Props) {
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

  const lineCount = value ? value.split("\n").length : 0;

  return (
    <div className="bg-steam-surface rounded-lg p-4 border border-white/5">
      <div className="flex items-center justify-between mb-2">
        <h2 className="text-sm font-medium text-steam-text-muted uppercase tracking-wider">
          BBCode Output
          {lineCount > 0 && (
            <span className="ml-2 text-steam-accent">{lineCount} lines</span>
          )}
        </h2>
        <button
          onClick={handleCopy}
          disabled={!value}
          className="px-4 py-1.5 text-sm rounded-md transition-colors
                     bg-steam-accent/15 text-steam-accent border border-steam-accent/30
                     hover:bg-steam-accent/25 hover:border-steam-accent/50
                     disabled:opacity-30 disabled:cursor-not-allowed
                     active:scale-[0.97]"
        >
          {copied ? "Copied!" : "Copy"}
        </button>
      </div>
      <textarea
        ref={textareaRef}
        readOnly
        value={value}
        placeholder="Search results will appear here..."
        className="w-full h-48 bg-steam-bg text-steam-text rounded-md p-3
                   font-mono text-sm leading-relaxed resize-y
                   border border-white/5 focus:outline-none
                   placeholder:text-steam-text-muted/50"
      />
      {fallback && (
        <p className="mt-2 text-xs text-steam-warning">
          Clipboard access denied — text selected above, press Ctrl+C to copy
        </p>
      )}
    </div>
  );
}
