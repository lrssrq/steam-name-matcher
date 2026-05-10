"use client";

import { useState } from "react";
import type { GameResult, LineSearchStatus } from "@/types/game";
import { STEAM_STORE_URL } from "@/lib/constants";

function storeUrl(appId: number) {
  return `${STEAM_STORE_URL}/${appId}`;
}

interface Props {
  index: number;
  query: string;
  status: LineSearchStatus;
  selected: GameResult | undefined;
  onSelect: (game: GameResult) => void;
  onRetry: () => void;
}

export default function GameResultCard({
  index,
  query,
  status,
  selected,
  onSelect,
  onRetry,
}: Props) {
  const [expanded, setExpanded] = useState(false);

  const bg =
    index % 2 === 0 ? "bg-steam-surface/50" : "bg-steam-surface/60";

  return (
    <div className={`${bg} rounded-md border border-white/5 overflow-hidden`}>
      {/* Summary row - always visible */}
      <div className="flex items-center gap-3 px-3 py-2.5 min-h-[44px]">
        {/* Status icon */}
        <StatusIcon status={status} />

        {/* Query label */}
        <span className="text-steam-text text-sm font-medium truncate min-w-0 flex-1">
          {query}
        </span>

        {/* Result / actions */}
        <div className="flex items-center gap-2 shrink-0">
          {status.status === "loading" && (
            <span className="text-steam-text-muted text-xs">Searching...</span>
          )}

          {status.status === "not-found" && (
            <span className="text-steam-text-muted text-xs">No matches</span>
          )}

          {status.status === "error" && (
            <button
              onClick={(e) => {
                e.stopPropagation();
                onRetry();
              }}
              className="text-steam-error text-xs hover:text-red-400 transition-colors
                         px-2 py-1 rounded hover:bg-red-400/10"
            >
              {status.message} — Retry
            </button>
          )}

          {status.status === "found" && (
            <>
              {status.games.length > 1 && (
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    setExpanded((v) => !v);
                  }}
                  className="text-xs text-steam-warning bg-steam-warning/10
                             px-2 py-0.5 rounded-full hover:bg-steam-warning/20
                             transition-colors"
                >
                  {status.games.length} matches
                </button>
              )}

              {selected && (
                <a
                  href={storeUrl(selected.app_id)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-steam-success text-xs font-medium truncate max-w-[200px]
                             hover:text-steam-accent transition-colors hover:underline"
                >
                  {selected.name}
                  <span className="text-steam-text-muted ml-1">
                    ({selected.app_id})
                  </span>
                </a>
              )}

              {/* Expand toggle arrow */}
              {status.games.length > 1 && (
                <svg
                  className={`w-4 h-4 text-steam-text-muted transition-transform
                            ${expanded ? "rotate-180" : ""}`}
                  fill="none"
                  viewBox="0 0 24 24"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M19 9l-7 7-7-7"
                  />
                </svg>
              )}
            </>
          )}
        </div>
      </div>

      {/* Expandable multi-result selector */}
      {expanded && status.status === "found" && status.games.length > 1 && (
        <div className="border-t border-white/5 px-3 py-2">
          <div className="space-y-1">
            {status.games.map((game) => {
              const isSelected = selected?.app_id === game.app_id;
              return (
                <div
                  key={game.app_id}
                  onClick={() => {
                    onSelect(game);
                    setExpanded(false);
                  }}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      onSelect(game);
                      setExpanded(false);
                    }
                  }}
                  className={`w-full flex items-center gap-3 px-2 py-1.5 rounded
                              text-left text-sm transition-colors cursor-pointer
                              ${
                                isSelected
                                  ? "bg-steam-accent/15 text-steam-accent"
                                  : "text-steam-text hover:bg-steam-surface-hover"
                              }`}
                >
                  {/* Radio indicator */}
                  <span
                    className={`w-3.5 h-3.5 rounded-full border-2 flex items-center justify-center shrink-0
                              ${
                                isSelected
                                  ? "border-steam-accent"
                                  : "border-steam-text-muted/40"
                              }`}
                  >
                    {isSelected && (
                      <span className="w-1.5 h-1.5 rounded-full bg-steam-accent" />
                    )}
                  </span>
                  <a
                    href={storeUrl(game.app_id)}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => e.stopPropagation()}
                    className="flex-1 truncate text-steam-accent hover:underline"
                  >
                    {game.name}
                  </a>
                  <span className="text-steam-text-muted text-xs font-mono shrink-0">
                    {game.app_id}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

function StatusIcon({ status }: { status: LineSearchStatus }) {
  switch (status.status) {
    case "idle":
      return <span className="w-4 h-4 rounded-full border border-steam-text-muted/30 shrink-0" />;
    case "loading":
      return (
        <span className="w-4 h-4 shrink-0">
          <span className="block w-4 h-4 rounded-full border-2 border-steam-accent/30 border-t-steam-accent animate-spin" />
        </span>
      );
    case "found":
      return (
        <svg className="w-4 h-4 text-steam-success shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M5 13l4 4L19 7" />
        </svg>
      );
    case "not-found":
      return (
        <svg className="w-4 h-4 text-steam-text-muted shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
        </svg>
      );
    case "error":
      return (
        <svg className="w-4 h-4 text-steam-error shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 8v4m0 4h.01" />
        </svg>
      );
  }
}
