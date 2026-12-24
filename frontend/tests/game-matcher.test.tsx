import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import GameMatcher from "@/components/game-matcher";
import {
  ApiError,
  fetchCatalogStatus,
  fetchSession,
  searchBatch,
  verifyTurnstile,
} from "@/lib/api";
import type {
  PublicServerConfig,
  SearchBatchRequestItem,
  SearchBatchResponse,
  SearchOutcome,
} from "@/types/game";
import {
  candidate,
  hadesOutcome,
  notFoundOutcome,
  outcome,
  portal2Outcome,
  portalOutcome,
} from "./fixtures";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchCatalogStatus: vi.fn(),
    fetchSession: vi.fn(),
    searchBatch: vi.fn(),
    verifyTurnstile: vi.fn(),
  };
});

const mockedFetchSession = vi.mocked(fetchSession);
const mockedFetchCatalogStatus = vi.mocked(fetchCatalogStatus);
const mockedSearchBatch = vi.mocked(searchBatch);
const mockedVerifyTurnstile = vi.mocked(verifyTurnstile);

const RUNTIME_CONFIG: PublicServerConfig = {
  configured: true,
  verified: true,
  siteKey: "test-site-key",
  limits: { maxLines: 100, maxLineLength: 200, maxCandidates: 10, batchSize: 25 },
  rateLimit: { queries: 100, windowSeconds: 60 },
};

function outcomeFor(query: string): SearchOutcome {
  switch (query) {
    case "Hades":
      return hadesOutcome;
    case "Portal":
      return portalOutcome;
    case "Portal 2":
      return portal2Outcome;
    case "Unknown":
      return notFoundOutcome;
    case "New Game A":
      return outcome(query, [candidate(8101, "New Game A")]);
    case "New Game B":
      return outcome(query, [candidate(8102, "New Game B")]);
    default:
      return outcome(query, []);
  }
}

function resultsFor(items: SearchBatchRequestItem[]): SearchBatchResponse {
  return {
    results: items.map((item) => ({
      id: item.id,
      ok: true,
      ...outcomeFor(item.query.trim().replace(/\s+/g, " ")),
    })),
  };
}

function summary(label: string): HTMLElement {
  return screen.getByLabelText(label);
}

function bbcodeValue(): string {
  return (screen.getByLabelText("BBCode 输出内容") as HTMLTextAreaElement).value;
}

function cards(): HTMLElement[] {
  return screen.getAllByTestId("result-card");
}

function cardContaining(text: string): HTMLElement {
  const match = cards().find((card) => card.textContent?.includes(text));
  if (!match) throw new Error(`No result card containing ${text}`);
  return match;
}

function statusSnapshot() {
  return screen
    .getAllByTestId(/^status-/)
    .map((badge) => [badge.getAttribute("data-tone"), badge.textContent]);
}

async function setInput(value: string) {
  fireEvent.change(screen.getByLabelText("游戏名称，每行一个"), {
    target: { value },
  });
}

async function clickSearchWhenEnabled() {
  const button = screen.getByRole("button", { name: "搜索" });
  await waitFor(() => expect(button).toBeEnabled());
  await userEvent.click(button);
}

beforeEach(() => {
  mockedFetchSession.mockReset();
  mockedFetchCatalogStatus.mockReset();
  mockedSearchBatch.mockReset();
  mockedVerifyTurnstile.mockReset();
  mockedFetchSession.mockResolvedValue(RUNTIME_CONFIG);
  mockedFetchCatalogStatus.mockResolvedValue({
    available: true,
    enrichmentComplete: true,
    pending: 0,
    complete: 280000,
    unavailable: 10,
    retry: 0,
    total: 280010,
  });
  mockedSearchBatch.mockImplementation(async (items) => resultsFor(items));
});

describe("GameMatcher batch, manual selection and BBCode flow", () => {
  it("keeps per-line manual choices through duplicate rows and an inserted line, then only searches the new row", async () => {
    const user = userEvent.setup();
    render(<GameMatcher />);
    await waitFor(() => expect(mockedFetchSession).toHaveBeenCalled());

    await setInput("Hades\nHades\nUnknown\nPortal 2");
    await clickSearchWhenEnabled();

    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["review", "待复查"],
        ["review", "待复查"],
        ["not-found", "未匹配"],
        ["exact", "精确"],
      ]);
    });
    expect(mockedSearchBatch).toHaveBeenCalledTimes(1);
    expect(mockedSearchBatch.mock.calls[0][0].map((item) => item.query)).toEqual([
      "Hades",
      "Unknown",
      "Portal 2",
    ]);
    expect(summary("待复查 2 条")).toBeInTheDocument();
    expect(summary("未匹配 1 条")).toBeInTheDocument();
    expect(bbcodeValue()).toBe(
      [
        "[url=https://store.steampowered.com/app/1100]Hades[/url]",
        "[url=https://store.steampowered.com/app/1100]Hades[/url]",
        "[url=https://store.steampowered.com/app/620]Portal 2[/url]",
      ].join("\n"),
    );

    // First duplicate row: manually choose app 1101.
    await user.click(within(cards()[0]).getByRole("button", { name: /个候选/ }));
    await user.click(within(cards()[0]).getByRole("radio", { name: /1101/ }));
    await waitFor(() => {
      expect(statusSnapshot()[0]).toEqual(["manual", "已手选"]);
    });
    expect(summary("待复查 1 条")).toBeInTheDocument();
    expect(summary("已手选 1 条")).toBeInTheDocument();
    expect(bbcodeValue().split("\n")[0]).toContain("/app/1101]Hades");

    // Second duplicate row: choose 1101 then change it back to 1100.  The first
    // row's manual choice must remain independent.
    await user.click(within(cards()[1]).getByRole("button", { name: /个候选/ }));
    await user.click(within(cards()[1]).getByRole("radio", { name: /1101/ }));
    await waitFor(() => {
      expect(bbcodeValue().split("\n")[1]).toContain("/app/1101]Hades");
    });
    expect(bbcodeValue().split("\n")[0]).toContain("/app/1101]Hades");
    await user.click(within(cards()[1]).getByRole("radio", { name: /1100/ }));
    await waitFor(() => {
      expect(bbcodeValue().split("\n")[1]).toContain("/app/1100]Hades");
    });
    expect(summary("待复查 0 条")).toBeInTheDocument();
    expect(summary("已手选 2 条")).toBeInTheDocument();

    // Insert a new line above both duplicates.  Existing line identities and
    // manual choices must stay attached to the same Hades rows.
    await setInput("Portal\nHades\nHades\nUnknown\nPortal 2");
    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["idle", "尚未搜索"],
        ["manual", "已手选"],
        ["manual", "已手选"],
        ["not-found", "未匹配"],
        ["exact", "精确"],
      ]);
    });
    expect(bbcodeValue()).toBe(
      [
        "[url=https://store.steampowered.com/app/1101]Hades[/url]",
        "[url=https://store.steampowered.com/app/1100]Hades[/url]",
        "[url=https://store.steampowered.com/app/620]Portal 2[/url]",
      ].join("\n"),
    );

    // The next search uses cached outcomes for all completed lines and sends
    // only the newly inserted Portal row to the backend.
    await clickSearchWhenEnabled();
    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["exact", "精确"],
        ["manual", "已手选"],
        ["manual", "已手选"],
        ["not-found", "未匹配"],
        ["exact", "精确"],
      ]);
    });
    expect(mockedSearchBatch).toHaveBeenCalledTimes(2);
    expect(
      mockedSearchBatch.mock.calls[1][0].map((item) => item.query),
    ).toEqual(["Portal"]);
    expect(bbcodeValue()).toBe(
      [
        "[url=https://store.steampowered.com/app/400]Portal[/url]",
        "[url=https://store.steampowered.com/app/1101]Hades[/url]",
        "[url=https://store.steampowered.com/app/1100]Hades[/url]",
        "[url=https://store.steampowered.com/app/620]Portal 2[/url]",
      ].join("\n"),
    );
    expect(summary("待复查 0 条")).toBeInTheDocument();
    expect(summary("未匹配 1 条")).toBeInTheDocument();
    expect(summary("已手选 2 条")).toBeInTheDocument();
  });

  it("keeps completed/manual results on 429 and retries only the failed line on demand", async () => {
    const user = userEvent.setup();
    let phase: "ok" | "rate-limited" | "recovered" = "ok";
    mockedSearchBatch.mockImplementation(async (items) => {
      if (phase === "rate-limited") {
        throw new ApiError(
          429,
          {
            code: "rate_limited",
            message: "查询次数已达上限，请 7 秒后重试。",
            retryable: true,
            retryAfterSeconds: 7,
          },
          7,
        );
      }
      return resultsFor(items);
    });

    render(<GameMatcher />);
    await waitFor(() => expect(mockedFetchSession).toHaveBeenCalled());
    await setInput("Portal 2\nHades");
    await clickSearchWhenEnabled();
    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["exact", "精确"],
        ["review", "待复查"],
      ]);
    });

    // Confirm the yellow row so a manual selection must survive the limit.
    await user.click(within(cards()[1]).getByRole("button", { name: "确认当前" }));
    await waitFor(() => {
      expect(statusSnapshot()[1]).toEqual(["manual", "已手选"]);
    });
    const beforeLimit = bbcodeValue();
    expect(beforeLimit.split("\n")).toHaveLength(2);

    phase = "rate-limited";
    await setInput("Portal 2\nHades\nNew Game A\nNew Game B");
    await clickSearchWhenEnabled();

    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["exact", "精确"],
        ["manual", "已手选"],
        ["error", "请求失败"],
        ["error", "请求失败"],
      ]);
    });
    expect(mockedSearchBatch).toHaveBeenCalledTimes(2);
    expect(mockedSearchBatch.mock.calls[1][0]).toHaveLength(2);
    expect(screen.getByRole("alert").textContent).toContain("7 秒");
    expect(bbcodeValue()).toBe(beforeLimit);
    expect(summary("已手选 1 条")).toBeInTheDocument();
    expect(screen.getByText("失败 2")).toBeInTheDocument();

    // Recover, then retry only New Game A.  The other failed line stays failed
    // and previously completed rows are not requested again.
    phase = "recovered";
    await user.click(
      within(cardContaining("New Game A")).getByRole("button", { name: "重试" }),
    );
    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["exact", "精确"],
        ["manual", "已手选"],
        ["exact", "精确"],
        ["error", "请求失败"],
      ]);
    });
    expect(mockedSearchBatch).toHaveBeenCalledTimes(3);
    expect(
      mockedSearchBatch.mock.calls[2][0].map((item) => item.query),
    ).toEqual(["New Game A"]);
    expect(bbcodeValue()).toContain("New Game A");
    expect(screen.getByText("失败 1")).toBeInTheDocument();

    await user.click(
      within(cardContaining("New Game B")).getByRole("button", { name: "重试" }),
    );
    await waitFor(() => {
      expect(statusSnapshot()).toEqual([
        ["exact", "精确"],
        ["manual", "已手选"],
        ["exact", "精确"],
        ["exact", "精确"],
      ]);
    });
    expect(mockedSearchBatch).toHaveBeenCalledTimes(4);
    expect(
      mockedSearchBatch.mock.calls[3][0].map((item) => item.query),
    ).toEqual(["New Game B"]);
    expect(bbcodeValue().split("\n")).toEqual([
      "[url=https://store.steampowered.com/app/620]Portal 2[/url]",
      "[url=https://store.steampowered.com/app/1100]Hades[/url]",
      "[url=https://store.steampowered.com/app/8101]New Game A[/url]",
      "[url=https://store.steampowered.com/app/8102]New Game B[/url]",
    ]);
    expect(summary("已手选 1 条")).toBeInTheDocument();
  });

  it("keeps many intermediate results in a bounded scroll window and explains match states", async () => {
    const manyQueries = Array.from(
      { length: 30 },
      (_, index) => `Unknown ${index + 1}`,
    );
    render(<GameMatcher />);
    await waitFor(() => expect(mockedFetchSession).toHaveBeenCalled());
    expect(
      screen.getByRole("heading", { level: 1, name: "Steam Name Matcher" }),
    ).toBeInTheDocument();

    await setInput(manyQueries.join("\n"));
    await clickSearchWhenEnabled();
    await waitFor(() => expect(cards()).toHaveLength(30));

    const resultsWindow = screen.getByRole("region", {
      name: "匹配结果列表",
    });
    expect(resultsWindow).toHaveClass("overflow-y-auto", "flex-1", "min-h-0");
    expect(resultsWindow).not.toHaveClass("max-h-[60vh]");
    expect(resultsWindow).toHaveAttribute("tabindex", "0");
    expect(resultsWindow).toContainElement(cards()[0]);
    expect(resultsWindow).toContainElement(cards()[29]);
    expect(screen.getByText(/列表在窗口内滚动/)).toBeInTheDocument();

    const help = screen.getByText(
      (_, element) => element?.getAttribute("id") === "result-state-help",
    );
    expect(help.textContent).toContain("同名不同 AppID 会列出多个精确候选");
    expect(help.textContent).toContain("会尝试模糊候选");
    expect(help.textContent).toContain("没有任何通过阈值的候选");

    const layout = screen.getByTestId("matcher-layout");
    const columns = screen.getByTestId("matcher-columns");
    const input = screen.getByLabelText("游戏名称，每行一个");
    const bbcodePanel = screen.getByTestId("bbcode-panel");
    expect(layout).toHaveClass("h-full", "min-h-0", "flex-col");
    expect(columns).toHaveClass(
      "min-h-0",
      "flex-1",
      "lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.25fr)]",
    );
    expect(screen.getByLabelText("输入与搜索")).toContainElement(input);
    expect(screen.getByLabelText("输入与搜索")).not.toContainElement(
      resultsWindow,
    );
    expect(columns).not.toContainElement(bbcodePanel);
    expect(layout.lastElementChild).toBe(bbcodePanel);
  });

  it("shows a localized-name preparation hint while PICS enrichment is pending", async () => {
    mockedFetchCatalogStatus.mockResolvedValue({
      available: true,
      enrichmentComplete: false,
      pending: 120_000,
      complete: 20_000,
      unavailable: 500,
      retry: 12,
      total: 140_512,
    });
    render(<GameMatcher />);
    const hint = await screen.findByTestId("pics-progress-hint");
    expect(hint).toHaveTextContent("正在准备本地化名字");
    expect(hint).toHaveTextContent("搜索英文名或商店默认名称");
    expect(hint).toHaveTextContent("已处理 20500 / 140512 个应用");
  });
});
