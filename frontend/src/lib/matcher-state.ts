import type {
  Candidate,
  LineItem,
  LineState,
  ManualSelections,
  SearchOutcome,
} from "@/types/game";
import { conditionKey } from "./batch";
import { formatBbcode } from "./utils";

export { conditionKey };

export type DisplayTone =
  | "idle"
  | "loading"
  | "exact"
  | "manual"
  | "review"
  | "not-found"
  | "error";

export interface LineDisplay {
  tone: DisplayTone;
  label: string;
  reviewedByHand: boolean;
  candidate: Candidate | null;
}

/**
 * Preserve stable line ids across paste/delete/insert edits using an LCS diff
 * of the raw trimmed line texts.  Unchanged duplicate lines keep their
 * occurrence order, so inserting a new line does not move manual choices to a
 * different row.
 */
export function reconcileLineIds(
  previous: LineItem[],
  nextTexts: string[],
  makeId: () => string,
): LineItem[] {
  const n = previous.length;
  const m = nextTexts.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () =>
    Array<number>(m + 1).fill(0),
  );
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i][j] =
        previous[i].text === nextTexts[j]
          ? 1 + dp[i + 1][j + 1]
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const result: Array<LineItem | undefined> = Array.from(
    { length: m },
    () => undefined,
  );
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (previous[i].text === nextTexts[j]) {
      result[j] = { id: previous[i].id, text: previous[i].text };
      i += 1;
      j += 1;
    } else if (dp[i][j + 1] >= dp[i + 1][j]) {
      // Prefer matching earlier old lines to earlier new lines.
      j += 1;
    } else {
      i += 1;
    }
  }
  return nextTexts.map((text, index) => {
    const matched = result[index];
    return matched ?? { id: makeId(), text };
  });
}

export function manualAppIdForLine(
  lineId: string,
  state: LineState | undefined,
  manualSelections: ManualSelections,
): number | null {
  if (!state || state.status !== "done") return null;
  const appId = manualSelections.get(lineId);
  if (appId === undefined) return null;
  return state.outcome.candidates.some((candidate) => candidate.app_id === appId)
    ? appId
    : null;
}

export function selectedCandidate(
  lineId: string,
  state: LineState | undefined,
  manualSelections: ManualSelections,
): Candidate | null {
  if (!state || state.status !== "done") return null;
  const candidates = state.outcome.candidates;
  if (candidates.length === 0) return null;
  const manualAppId = manualAppIdForLine(lineId, state, manualSelections);
  if (manualAppId !== null) {
    return (
      candidates.find((candidate) => candidate.app_id === manualAppId) ??
      candidates[0]
    );
  }
  return candidates[0];
}

export function getLineDisplay(
  lineId: string,
  state: LineState | undefined,
  manualSelections: ManualSelections,
): LineDisplay {
  if (!state || state.status === "idle") {
    return {
      tone: "idle",
      label: "尚未搜索",
      reviewedByHand: false,
      candidate: null,
    };
  }
  if (state.status === "loading") {
    return {
      tone: "loading",
      label: "查询中",
      reviewedByHand: false,
      candidate: null,
    };
  }
  if (state.status === "error") {
    return {
      tone: "error",
      label: "请求失败",
      reviewedByHand: false,
      candidate: null,
    };
  }
  const candidate = selectedCandidate(lineId, state, manualSelections);
  if (!candidate) {
    return {
      tone: "not-found",
      label: "未匹配",
      reviewedByHand: false,
      candidate: null,
    };
  }
  const manualAppId = manualAppIdForLine(lineId, state, manualSelections);
  if (manualAppId !== null) {
    return {
      tone: "manual",
      label: "已手选",
      reviewedByHand: true,
      candidate,
    };
  }
  if (state.outcome.match_type === "exact") {
    return {
      tone: "exact",
      label: "精确",
      reviewedByHand: false,
      candidate,
    };
  }
  return {
    tone: "review",
    label: "待复查",
    reviewedByHand: false,
    candidate,
  };
}

export function computeBbcodeForLines(
  lines: LineItem[],
  states: Map<string, LineState>,
  manualSelections: ManualSelections,
): string {
  const output: string[] = [];
  for (const line of lines) {
    const candidate = selectedCandidate(
      line.id,
      states.get(line.id),
      manualSelections,
    );
    if (candidate) output.push(formatBbcode(candidate.app_id, candidate.name));
  }
  return output.join("\n");
}

export interface SelectionSummary {
  review: number;
  manual: number;
  unmatched: number;
  errors: number;
  pending: number;
  links: number;
}

export function summarizeSelections(
  lines: LineItem[],
  states: Map<string, LineState>,
  manualSelections: ManualSelections,
): SelectionSummary {
  const summary: SelectionSummary = {
    review: 0,
    manual: 0,
    unmatched: 0,
    errors: 0,
    pending: 0,
    links: 0,
  };
  for (const line of lines) {
    const state = states.get(line.id);
    if (!state || state.status === "idle" || state.status === "loading") {
      summary.pending += 1;
      continue;
    }
    if (state.status === "error") {
      summary.errors += 1;
      continue;
    }
    const candidates = state.outcome.candidates;
    if (candidates.length === 0) {
      summary.unmatched += 1;
      continue;
    }
    summary.links += 1;
    const manual = manualAppIdForLine(line.id, state, manualSelections);
    if (manual !== null) {
      summary.manual += 1;
    } else if (state.outcome.match_type !== "exact") {
      summary.review += 1;
    }
  }
  return summary;
}

export function describeMatchBasis(basis: string, matchType?: string): string {
  switch (basis) {
    case "exact_name":
      return "原名精确";
    case "exact_localized":
      return "本地化名精确";
    case "fuzzy_name":
      return "原名模糊";
    case "fuzzy_localized":
      return "本地化名模糊";
    case "none":
      return "无候选";
    default:
      return matchType === "exact_ambiguous" ? "同名歧义" : basis;
  }
}

export function isUniqueExact(outcome: SearchOutcome): boolean {
  return outcome.match_type === "exact" && outcome.candidates.length === 1;
}

export function validateLineInputs(
  lines: LineItem[],
  limits: { maxLines: number; maxLineLength: number },
): string | null {
  if (lines.length > limits.maxLines) {
    return `一次最多支持 ${limits.maxLines} 行，当前有 ${lines.length} 行。`;
  }
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].text.length > limits.maxLineLength) {
      return `第 ${index + 1} 行超过 ${limits.maxLineLength} 个字符，请缩短后再搜索。`;
    }
  }
  return null;
}
