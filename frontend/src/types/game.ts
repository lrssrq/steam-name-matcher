export type MatchType = "exact" | "exact_ambiguous" | "fuzzy" | "none";

export interface Candidate {
  app_id: number;
  name: string;
  localized: Record<string, string>;
  score: number;
  match: "exact" | "fuzzy";
  match_basis: string;
  matched_language: string | null;
}

export interface SearchOutcome {
  original_query: string;
  query_used: string;
  price: string | null;
  strip_prices: boolean;
  match_type: MatchType;
  match_basis: string;
  review_required: boolean;
  exact_match_count: number;
  candidates: Candidate[];
}

export interface ApiErrorShape {
  code: string;
  message: string;
  retryable?: boolean;
  reason?: string;
  retryAfterSeconds?: number;
}

export interface LineItem {
  id: string;
  text: string;
}

export type LineState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "done"; outcome: SearchOutcome }
  | { status: "error"; error: ApiErrorShape };

export type ManualSelections = Map<string, number>;

export interface RuntimeLimits {
  maxLines: number;
  maxLineLength: number;
  maxCandidates: number;
  batchSize: number;
}

export interface RuntimeRateLimit {
  queries: number;
  windowSeconds: number;
}

export interface CatalogPicsProgress {
  available: boolean;
  enrichmentComplete: boolean;
  pending: number;
  complete: number;
  unavailable: number;
  retry: number;
  total: number;
}

export interface PublicServerConfig {
  configured: boolean;
  verified: boolean;
  siteKey: string | null;
  limits: RuntimeLimits;
  rateLimit: RuntimeRateLimit;
}

export interface SearchBatchRequestItem {
  id: string;
  query: string;
  stripPrices: boolean;
}

export interface SearchBatchResult extends Partial<SearchOutcome> {
  id: string;
  ok: boolean;
  error?: ApiErrorShape;
}

export interface SearchBatchResponse {
  results: SearchBatchResult[];
  meta?: {
    requestedLines: number;
    uniqueQueries: number;
    rateLimit?: {
      limit: number;
      remaining: number;
      resetAt: string;
    };
  };
}
