import type {
  Candidate,
  LineItem,
  LineState,
  SearchOutcome,
} from "@/types/game";

export function candidate(
  appId: number,
  name: string,
  overrides: Partial<Candidate> = {},
): Candidate {
  return {
    app_id: appId,
    name,
    localized: {},
    score: 100,
    match: "exact",
    match_basis: "exact_name",
    matched_language: null,
    ...overrides,
  };
}

export function outcome(
  query: string,
  candidates: Candidate[],
  overrides: Partial<SearchOutcome> = {},
): SearchOutcome {
  const exactCount = candidates.filter((item) => item.match === "exact").length;
  const matchType =
    exactCount === 1
      ? "exact"
      : exactCount > 1
        ? "exact_ambiguous"
        : candidates.length > 0
          ? "fuzzy"
          : "none";
  return {
    original_query: query,
    query_used: query,
    price: null,
    strip_prices: false,
    match_type: matchType,
    match_basis:
      candidates[0]?.match_basis ?? (matchType === "none" ? "none" : "fuzzy_name"),
    review_required: matchType !== "exact",
    exact_match_count: exactCount,
    candidates,
    ...overrides,
  };
}

export const hadesOutcome = outcome("Hades", [
  candidate(1100, "Hades"),
  candidate(1101, "Hades"),
]);

export const portal2Outcome = outcome("Portal 2", [
  candidate(620, "Portal 2"),
]);

export const portalOutcome = outcome("Portal", [candidate(400, "Portal")]);

export const fuzzyOutcome = outcome("Port", [
  candidate(620, "Portal 2", {
    score: 87.71,
    match: "fuzzy",
    match_basis: "fuzzy_name",
  }),
]);

export const notFoundOutcome = outcome("Unknown", [], {
  match_type: "none",
  match_basis: "none",
  review_required: true,
});

export function done(stateOutcome: SearchOutcome): LineState {
  return { status: "done", outcome: stateOutcome };
}

export function lineItems(texts: string[], ids?: string[]): LineItem[] {
  return texts.map((text, index) => ({
    id: ids?.[index] ?? `line-${index + 1}`,
    text,
  }));
}
