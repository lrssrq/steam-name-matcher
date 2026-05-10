import type { GameResult, SearchResponse } from "@/types/game";
import { SEARCH_LIMIT } from "./constants";

export async function searchGame(
  query: string,
  signal?: AbortSignal,
): Promise<GameResult[]> {
  const url = `/api/search?q=${encodeURIComponent(query)}&limit=${SEARCH_LIMIT}`;
  const res = await fetch(url, { signal });

  if (res.status === 403) {
    throw new TurnstileError("Verification required");
  }
  if (!res.ok) {
    throw new Error(`Search failed: ${res.status}`);
  }

  const data: SearchResponse = await res.json();
  return data.results;
}

export async function verifyTurnstile(token: string): Promise<boolean> {
  const res = await fetch("/api/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  return res.ok;
}

export class TurnstileError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TurnstileError";
  }
}
