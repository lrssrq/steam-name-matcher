export interface GameResult {
  app_id: number;
  name: string;
  localized?: Record<string, string>;
}

export interface SearchResponse {
  count: number;
  results: GameResult[];
}

export type LineSearchStatus =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "found"; games: GameResult[] }
  | { status: "not-found" }
  | { status: "error"; message: string };
