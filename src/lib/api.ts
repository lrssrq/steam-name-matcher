import type { GameResult, SearchResponse } from "@/types/game";
import { SEARCH_LIMIT } from "./constants";

export async function searchGame(
  query: string,
  signal?: AbortSignal,
  turnstileToken?: string,
): Promise<GameResult[]> {
  const url = `/api/search?q=${encodeURIComponent(query)}&limit=${SEARCH_LIMIT}`;
  const headers: Record<string, string> = {};
  if (turnstileToken) {
    headers["X-Turnstile-Token"] = turnstileToken;
  }
  const res = await fetch(url, { signal, headers });

  if (res.status === 403) {
    throw new TurnstileError("Verification required");
  }

  if (!res.ok) {
    throw new Error(`Search failed: ${res.status}`);
  }

  const data: SearchResponse = await res.json();
  return data.results;
}

export class TurnstileError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TurnstileError";
  }
}
