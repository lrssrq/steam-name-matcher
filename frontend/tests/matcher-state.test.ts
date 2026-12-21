import { describe, expect, it } from "vitest";

import {
  computeBbcodeForLines,
  getLineDisplay,
  reconcileLineIds,
  summarizeSelections,
  validateLineInputs,
} from "@/lib/matcher-state";
import type { LineState, ManualSelections } from "@/types/game";
import {
  done,
  fuzzyOutcome,
  hadesOutcome,
  lineItems,
  notFoundOutcome,
  portal2Outcome,
  portalOutcome,
} from "./fixtures";

function idFactory(prefix = "new") {
  let value = 0;
  return () => {
    value += 1;
    return `${prefix}-${value}`;
  };
}

describe("stable line identity", () => {
  it("keeps both ids of duplicate lines when a new line is inserted above them", () => {
    const previous = lineItems(["Hades", "Hades"], ["A", "B"]);
    const next = reconcileLineIds(
      previous,
      ["New Game", "Hades", "Hades"],
      idFactory(),
    );
    expect(next).toEqual([
      { id: "new-1", text: "New Game" },
      { id: "A", text: "Hades" },
      { id: "B", text: "Hades" },
    ]);
  });

  it("keeps the surviving id when a leading duplicate is deleted or a line is edited", () => {
    const previous = lineItems(["Hades", "Hades", "Portal 2"], ["A", "B", "C"]);
    const afterDelete = reconcileLineIds(previous, ["Hades", "Portal 2"], idFactory());
    expect(afterDelete.map((line) => line.id)).toEqual(["A", "C"]);
    const afterEdit = reconcileLineIds(
      afterDelete,
      ["Changed", "Portal 2"],
      idFactory(),
    );
    expect(afterEdit[1].id).toBe("C");
    expect(afterEdit[0].id).toBe("new-1");
  });
});

describe("manual selection and BBCode", () => {
  const initialLines = lineItems(["Hades", "Hades"], ["A", "B"]);
  const sharedState: LineState = done(hadesOutcome);

  it("lets two identical lines select different games, keeps the choices after inserting a new line, and updates links on reselect", () => {
    const states = new Map<string, LineState>([
      ["A", sharedState],
      ["B", sharedState],
    ]);
    const manual: ManualSelections = new Map([
      ["A", 1101],
      ["B", 1100],
    ]);

    const first = computeBbcodeForLines(initialLines, states, manual);
    expect(first).toBe(
      [
        "[url=https://store.steampowered.com/app/1101]Hades[/url]",
        "[url=https://store.steampowered.com/app/1100]Hades[/url]",
      ].join("\n"),
    );

    const inserted = reconcileLineIds(
      initialLines,
      ["Portal", "Hades", "Hades"],
      idFactory(),
    );
    const nextStates = new Map(states);
    nextStates.set(inserted[0].id, { status: "idle" });
    const afterInsert = computeBbcodeForLines(inserted, nextStates, manual);
    expect(afterInsert).toBe(first);

    nextStates.set(inserted[0].id, done(portalOutcome));
    const afterNewLineResult = computeBbcodeForLines(inserted, nextStates, manual);
    expect(afterNewLineResult.split("\n")).toEqual([
      "[url=https://store.steampowered.com/app/400]Portal[/url]",
      "[url=https://store.steampowered.com/app/1101]Hades[/url]",
      "[url=https://store.steampowered.com/app/1100]Hades[/url]",
    ]);

    const changed: ManualSelections = new Map(manual);
    changed.set("B", 1101);
    expect(computeBbcodeForLines(inserted, nextStates, changed).split("\n")[2]).toBe(
      "[url=https://store.steampowered.com/app/1101]Hades[/url]",
    );
  });

  it("falls back to the top candidate when a manual id is absent from a refreshed candidate list", () => {
    const states = new Map<string, LineState>([["A", done(hadesOutcome)]]);
    const manual: ManualSelections = new Map([["A", 99999]]);
    const lines = lineItems(["Hades"], ["A"]);
    expect(computeBbcodeForLines(lines, states, manual)).toContain("/app/1100]");
    expect(getLineDisplay("A", states.get("A"), manual).label).toBe("待复查");
  });
});

describe("status and summary counts", () => {
  it("uses the required Chinese labels and colors tones for exact/review/unmatched", () => {
    const exact = getLineDisplay("A", done(portal2Outcome), new Map());
    expect(exact).toMatchObject({ tone: "exact", label: "精确" });
    const ambiguous = getLineDisplay("A", done(hadesOutcome), new Map());
    expect(ambiguous).toMatchObject({ tone: "review", label: "待复查" });
    const fuzzy = getLineDisplay("A", done(fuzzyOutcome), new Map());
    expect(fuzzy).toMatchObject({ tone: "review", label: "待复查" });
    const missing = getLineDisplay("A", done(notFoundOutcome), new Map());
    expect(missing).toMatchObject({ tone: "not-found", label: "未匹配" });
    const error = getLineDisplay(
      "A",
      {
        status: "error",
        error: { code: "database_error", message: "db" },
      },
      new Map(),
    );
    expect(error).toMatchObject({ tone: "error", label: "请求失败" });
  });

  it("counts yellow results for copy, keeps not-found rows out of links, and updates counts when selecting or resetting", () => {
    const lines = lineItems(
      ["Port", "Unknown", "Portal 2", "Broken"],
      ["fuzzy", "missing", "exact", "error"],
    );
    const states = new Map<string, LineState>([
      ["fuzzy", done(fuzzyOutcome)],
      ["missing", done(notFoundOutcome)],
      ["exact", done(portal2Outcome)],
      [
        "error",
        {
          status: "error",
          error: { code: "database_error", message: "query failed" },
        },
      ],
    ]);
    const manual: ManualSelections = new Map();

    const before = summarizeSelections(lines, states, manual);
    expect(before).toMatchObject({
      review: 1,
      unmatched: 1,
      errors: 1,
      manual: 0,
      links: 2,
    });
    const bbcode = computeBbcodeForLines(lines, states, manual);
    expect(bbcode).toContain("/app/620]Portal 2[/url]");
    expect(bbcode).not.toContain("Unknown");
    expect(bbcode).not.toContain("Broken");

    manual.set("fuzzy", 620);
    const afterSelect = summarizeSelections(lines, states, manual);
    expect(afterSelect).toMatchObject({ review: 0, manual: 1, links: 2 });
    expect(getLineDisplay("fuzzy", states.get("fuzzy"), manual)).toMatchObject({
      tone: "manual",
      label: "已手选",
    });

    manual.delete("fuzzy");
    expect(summarizeSelections(lines, states, manual)).toMatchObject({
      review: 1,
      manual: 0,
    });
  });
});

describe("line input limits", () => {
  it("reports too many lines and overly long lines", () => {
    const lines = lineItems(["a", "b", "c"]);
    expect(validateLineInputs(lines, { maxLines: 2, maxLineLength: 10 })).toContain(
      "最多支持 2 行",
    );
    expect(
      validateLineInputs(lineItems(["12345678901"]), {
        maxLines: 2,
        maxLineLength: 10,
      }),
    ).toContain("第 1 行");
    expect(
      validateLineInputs(lineItems(["short", "ok"]), {
        maxLines: 2,
        maxLineLength: 10,
      }),
    ).toBeNull();
  });
});
