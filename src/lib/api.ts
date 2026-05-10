import type { GameResult, SearchResponse } from "@/types/game";
import { SEARCH_LIMIT } from "./constants";

export async function searchGame(
  query: string,
  signal?: AbortSignal,
): Promise<GameResult[]> {
  const url = `/api/search?q=${encodeURIComponent(query)}&limit=${SEARCH_LIMIT}`;
  const res = await fetch(url, { signal });

  if (!res.ok) {
    throw new Error(`Search failed: ${res.status}`);
  }

  const data: SearchResponse = await res.json();
  return data.results;
}
