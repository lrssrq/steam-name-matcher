"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { GameResult, LineSearchStatus } from "@/types/game";
import { SEARCH_CONCURRENCY } from "@/lib/constants";
import { searchGame, verifyTurnstile, TurnstileError } from "@/lib/api";
import { parseLines, computeBbcode, processWithConcurrency } from "@/lib/utils";
import GameResultCard from "./game-result-card";
import BbcodeOutput from "./bbcode-output";
import TurnstileWidget from "./turnstile-widget";

export default function GameMatcher() {
  const [rawText, setRawText] = useState("");
  const [results, setResults] = useState<Map<number, LineSearchStatus>>(
    new Map(),
  );
  const [selected, setSelected] = useState<Map<number, GameResult>>(new Map());
  const [globalError, setGlobalError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const cacheRef = useRef<
    Map<string, { result: LineSearchStatus; selected?: GameResult }>
  >(new Map());

  const [isVerified, setIsVerified] = useState(() => {
    if (typeof window !== "undefined") {
      return window.location.hostname !== "steam-name-matcher.vercel.app";
    }
    return false;
  });
  const [verifying, setVerifying] = useState(false);
  const [searchPending, setSearchPending] = useState(false);
  const [searchTrigger, setSearchTrigger] = useState(0);

  const [stripPrices, setStripPrices] = useState(false);

  const lines = useMemo(
    () => parseLines(rawText, stripPrices),
    [rawText, stripPrices],
  );

  // Search on manual trigger
  useEffect(() => {
    if (searchTrigger === 0) return;

    if (abortRef.current) {
      abortRef.current.abort();
    }

    if (lines.length === 0 || !isVerified) return;

    const controller = new AbortController();
    abortRef.current = controller;

    const cache = cacheRef.current;

    const newResults = new Map<number, LineSearchStatus>();
    const newSelected = new Map<number, GameResult>();
    const toSearch: { query: string; index: number }[] = [];

    for (let i = 0; i < lines.length; i++) {
      const query = lines[i];
      const cached = cache.get(query);
      if (
        cached &&
        cached.result.status !== "loading" &&
        cached.result.status !== "error"
      ) {
        newResults.set(i, cached.result);
        if (cached.selected) newSelected.set(i, cached.selected);
      } else {
        newResults.set(i, { status: "loading" });
        toSearch.push({ query, index: i });
      }
    }

    setResults(new Map(newResults));
    setSelected(new Map(newSelected));
    setGlobalError(null);

    if (toSearch.length === 0) return;

    processWithConcurrency(
      toSearch,
      SEARCH_CONCURRENCY,
      async (job) => {
        if (controller.signal.aborted) return;
        const { query, index: i } = job;
        try {
          const games = await searchGame(query, controller.signal);
          if (controller.signal.aborted) return;
          if (games.length > 0) {
            newResults.set(i, { status: "found", games });
            newSelected.set(i, games[0]);
            cache.set(query, {
              result: { status: "found", games },
              selected: games[0],
            });
          } else {
            newResults.set(i, { status: "not-found" });
            cache.set(query, { result: { status: "not-found" } });
          }
        } catch (err: unknown) {
          if (err instanceof DOMException && err.name === "AbortError") return;
          if (controller.signal.aborted) return;
          if (err instanceof TurnstileError) {
            setIsVerified(false);
            setSearchPending(true);
            return;
          }
          newResults.set(i, {
            status: "error",
            message: err instanceof Error ? err.message : "Unknown error",
          });
        }
        setResults(new Map(newResults));
        setSelected(new Map(newSelected));
      },
      controller.signal,
    ).catch(() => {});

    return () => controller.abort();
  }, [searchTrigger]);

  const handleSelect = useCallback((lineIndex: number, game: GameResult) => {
    setSelected((prev) => {
      const next = new Map(prev);
      next.set(lineIndex, game);
      return next;
    });
  }, []);

  const handleRetry = useCallback(
    async (lineIndex: number) => {
      const query = lines[lineIndex];
      if (!query) return;

      setResults((prev) => {
        const next = new Map(prev);
        next.set(lineIndex, { status: "loading" });
        return next;
      });

      try {
        const games = await searchGame(query);
        setResults((prev) => {
          const next = new Map(prev);
          if (games.length > 0) {
            next.set(lineIndex, { status: "found", games });
            cacheRef.current.set(query, {
              result: { status: "found", games },
              selected: games[0],
            });
            setSelected((sel) => {
              const s = new Map(sel);
              if (!s.has(lineIndex)) s.set(lineIndex, games[0]);
              return s;
            });
          } else {
            next.set(lineIndex, { status: "not-found" });
            cacheRef.current.set(query, { result: { status: "not-found" } });
          }
          return next;
        });
      } catch (err: unknown) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof TurnstileError) {
          setIsVerified(false);
          setSearchPending(true);
          return;
        }
        setResults((prev) => {
          const next = new Map(prev);
          next.set(lineIndex, {
            status: "error",
            message: err instanceof Error ? err.message : "Unknown error",
          });
          return next;
        });
      }
    },
    [lines],
  );

  const bbcode = useMemo(
    () => computeBbcode(lines, selected),
    [lines, selected],
  );

  const isSearching = useMemo(
    () =>
      lines.length > 0 &&
      Array.from(results.values()).some((r) => r.status === "loading"),
    [results, lines.length],
  );

  const handleVerify = useCallback(async (token: string) => {
    setVerifying(true);
    const ok = await verifyTurnstile(token);
    if (ok) {
      setIsVerified(true);
      setSearchPending(false);
      setSearchTrigger((n) => n + 1);
    }
    setVerifying(false);
  }, []);

  const handleSearch = useCallback(() => {
    if (lines.length === 0) return;
    if (!isVerified) {
      setSearchPending(true);
    } else {
      setSearchTrigger((n) => n + 1);
    }
  }, [lines.length, isVerified]);

  return (
    <div className="max-w-2xl mx-auto w-full space-y-6 px-4 pb-12">
      {/* Header */}
      <header className="text-center pt-8 pb-2">
        <h1 className="text-2xl font-bold text-steam-text tracking-tight">
          Steam Name Matcher
        </h1>
        <p className="mt-1 text-sm text-steam-text-muted">
          Paste game names below, one per line, to generate Steam store bbcode
          links
        </p>
      </header>

      {/* Global error banner */}
      {globalError && (
        <div className="bg-steam-error/10 border border-steam-error/30 rounded-lg px-4 py-3 text-sm text-steam-error">
          Backend unreachable: {globalError}. Check BACKEND_URL.
        </div>
      )}

      {/* Input */}
      <div>
        <textarea
          value={rawText}
          onChange={(e) => setRawText(e.target.value)}
          placeholder={"Counter-Strike 2\nPortal\nHalf-Life\n..."}
          rows={6}
          className="w-full bg-steam-surface border border-white/10 rounded-lg p-3
                     text-steam-text placeholder:text-steam-text-muted/50
                     focus:outline-none focus:ring-2 focus:ring-steam-accent/50 focus:border-steam-accent/30
                     resize-y text-sm leading-relaxed
                     transition-shadow"
        />
        <div className="flex items-center justify-between mt-1.5">
          <div className="flex items-center gap-3">
            <span className="text-xs text-steam-text-muted">
              {lines.length > 0
                ? `${lines.length} game${lines.length > 1 ? "s" : ""} detected`
                : "Enter game names above"}
            </span>
            <label className="flex items-center gap-1.5 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={stripPrices}
                onChange={(e) => setStripPrices(e.target.checked)}
                className="w-3.5 h-3.5 rounded border-steam-text-muted/40
                           bg-steam-bg accent-steam-accent
                           cursor-pointer"
              />
              <span className="text-xs text-steam-text-muted hover:text-steam-text transition-colors">
                Strip prices
              </span>
            </label>
          </div>
          <button
            onClick={handleSearch}
            disabled={lines.length === 0 || isSearching}
            className="px-4 py-1.5 text-sm rounded-md transition-colors
                       bg-steam-accent/15 text-steam-accent border border-steam-accent/30
                       hover:bg-steam-accent/25 hover:border-steam-accent/50
                       disabled:opacity-30 disabled:cursor-not-allowed
                       active:scale-[0.97]"
          >
            {isSearching ? "Searching..." : "Search"}
          </button>
        </div>
      </div>

      {/* Turnstile — only show when user clicks Search while not verified */}
      {searchPending && !isVerified && (
        <div className="bg-steam-surface/50 rounded-lg border border-steam-warning/20 p-4">
          <p className="text-sm text-steam-text mb-2">
            {verifying
              ? "Verifying..."
              : "Complete verification to enable search"}
          </p>
          <TurnstileWidget onVerify={handleVerify} />
        </div>
      )}

      {/* Results */}
      {results.size > 0 && (
        <div className="space-y-1">
          <h2 className="text-sm font-medium text-steam-text-muted uppercase tracking-wider mb-2">
            Results
          </h2>
          {lines.map((query, i) => (
            <GameResultCard
              key={`${query}-${i}`}
              index={i}
              query={query}
              status={results.get(i) ?? { status: "idle" }}
              selected={selected.get(i)}
              onSelect={(game) => handleSelect(i, game)}
              onRetry={() => handleRetry(i)}
            />
          ))}
        </div>
      )}

      {/* BBCode Output */}
      {results.size > 0 && <BbcodeOutput value={bbcode} />}
    </div>
  );
}
