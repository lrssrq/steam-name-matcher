import { describe, expect, it } from "vitest";

import {
  conditionKey,
  dedupeBatchItems,
  extractOutcome,
  fanOutBatchResults,
  normalizeQueryText,
  validateAndNormalizeBatch,
} from "@/lib/batch";
import { hadesOutcome, outcome } from "./fixtures";

const limits = { maxLines: 3, maxLineLength: 10 };

describe("batch validation and normalization", () => {
  it("trims and collapses whitespace but keeps the original wording and booleans", () => {
    const result = validateAndNormalizeBatch(
      [{ id: "a", query: "  Portal   2  ", stripPrices: true }],
      limits,
    );
    expect(result).toEqual({
      ok: true,
      items: [{ id: "a", query: "Portal 2", stripPrices: true }],
    });
    expect(normalizeQueryText(" a \t b \n")).toBe("a b");
  });

  it("rejects non-arrays, empty/too-large batches and duplicate ids", () => {
    expect(validateAndNormalizeBatch(null, limits).ok).toBe(false);
    expect(validateAndNormalizeBatch([], limits).ok).toBe(false);
    expect(
      validateAndNormalizeBatch(
        [1, 2, 3, 4].map((id) => ({
          id: String(id),
          query: "Portal",
          stripPrices: false,
        })),
        limits,
      ).ok,
    ).toBe(false);
    expect(
      validateAndNormalizeBatch(
        [
          { id: "a", query: "Portal", stripPrices: false },
          { id: "a", query: "Portal 2", stripPrices: false },
        ],
        limits,
      ).ok,
    ).toBe(false);
  });

  it.each([
    [null],
    [{ id: "", query: "Portal", stripPrices: false }],
    [{ id: "a", query: "   ", stripPrices: false }],
    [{ id: "a", query: "12345678901", stripPrices: false }],
    [{ id: "a", query: "Portal", stripPrices: "true" }],
    [{ id: "a", query: 123, stripPrices: false }],
  ])("rejects invalid item %j", (item) => {
    expect(validateAndNormalizeBatch([item], limits).ok).toBe(false);
  });
});

describe("dedupe and fan-out", () => {
  it("collapses identical query and strip-price conditions, preserving first and all line ids", () => {
    const deduped = dedupeBatchItems([
      { id: "a", query: "Portal 2 15r", stripPrices: true },
      { id: "b", query: " Portal   2 15r ", stripPrices: true },
      { id: "c", query: "Portal 2 15r", stripPrices: false },
    ]);
    expect(deduped.jobs).toEqual([
      { id: "a", query: "Portal 2 15r", stripPrices: true },
      { id: "c", query: "Portal 2 15r", stripPrices: false },
    ]);
    expect([...deduped.jobToItems.get("a") ?? []]).toEqual(["a", "b"]);
    expect(deduped.itemToJob.get("b")).toBe("a");
    expect(deduped.itemToJob.get("c")).toBe("c");
    expect(conditionKey(" Portal  2 ", true)).not.toBe(
      conditionKey("Portal 2", false),
    );
  });

  it("fans one backend outcome out to every duplicate line id", () => {
    const deduped = dedupeBatchItems([
      { id: "a", query: "Hades", stripPrices: false },
      { id: "b", query: "Hades", stripPrices: false },
    ]);
    const backend = [
      { id: "a", ok: true, ...hadesOutcome },
      { id: "b", ok: true, ...hadesOutcome },
    ];
    const fanned = fanOutBatchResults(deduped, backend);
    expect(fanned.map((item) => item.id)).toEqual(["a", "b"]);
    expect(fanned.every((item) => item.ok)).toBe(true);
    expect(fanned.every((item) => extractOutcome(item)?.candidates.length === 2)).toBe(
      true,
    );
  });

  it("keeps an item error scoped to its duplicate group and turns missing results into errors", () => {
    const deduped = dedupeBatchItems([
      { id: "a", query: "Hades", stripPrices: false },
      { id: "b", query: "Hades", stripPrices: false },
      { id: "c", query: "Portal", stripPrices: false },
    ]);
    const fanned = fanOutBatchResults(deduped, [
      {
        id: "a",
        ok: false,
        error: { code: "item_error", message: "failed", retryable: true },
      },
    ]);
    expect(fanned.map((item) => item.id)).toEqual(["a", "b", "c"]);
    expect(fanned[0].error?.code).toBe("item_error");
    expect(fanned[1].error?.code).toBe("item_error");
    expect(fanned[2].error?.code).toBe("backend_invalid_response");
  });

  it("rejects malformed outcome shapes instead of showing a false match", () => {
    expect(extractOutcome({ id: "a", ok: true })).toBeNull();
    const valid = outcome("Portal", [], {
      match_type: "none",
      match_basis: "none",
    });
    expect(extractOutcome({ id: "a", ok: true, ...valid })).toEqual(valid);
  });
});
