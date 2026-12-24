// @vitest-environment node
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GET as sessionGET } from "@/app/api/session/route";
import { GET as catalogStatusGET } from "@/app/api/catalog-status/route";
import { POST as verifyPOST } from "@/app/api/verify/route";
import { GET as searchGET } from "@/app/api/search/route";
import { POST as batchPOST } from "@/app/api/search/batch/route";
import { issueSessionCookie } from "@/lib/session";
import { hadesOutcome, portal2Outcome, portalOutcome } from "./fixtures";
import type { SearchOutcome } from "@/types/game";

const ORIGINAL_ENV = { ...process.env };
const CONFIG_KEYS = [
  "BACKEND_URL",
  "INTERNAL_API_TOKEN",
  "TURNSTILE_SECRET_KEY",
  "TURNSTILE_SITE_KEY",
  "TURNSTILE_EXPECTED_HOSTNAME",
  "SESSION_SECRET",
  "SESSION_TTL_SECONDS",
  "RATE_LIMIT_WINDOW_SECONDS",
  "RATE_LIMIT_QUERIES",
  "RATE_LIMIT_VERIFY",
  "TRUST_PROXY",
  "CLIENT_IP_HEADER",
  "MAX_LINES",
  "MAX_LINE_LENGTH",
  "MAX_CANDIDATES",
  "SEARCH_BATCH_SIZE",
];
const SESSION_SECRET = "session-secret-0123456789abcdefghijklmnopqrstuvwxyz";
const INTERNAL_TOKEN = "internal-token-0123456789abcdefghijklmnopqrstuvwxyz";

function validEnv(): Record<string, string> {
  return {
    BACKEND_URL: "http://api:5000",
    INTERNAL_API_TOKEN: INTERNAL_TOKEN,
    TURNSTILE_SECRET_KEY: "turnstile-secret",
    TURNSTILE_SITE_KEY: "turnstile-site-key",
    TURNSTILE_EXPECTED_HOSTNAME: "matcher.example.com",
    SESSION_SECRET,
    RATE_LIMIT_QUERIES: "20",
    RATE_LIMIT_VERIFY: "10",
  };
}

function install(values: Record<string, string>) {
  for (const key of CONFIG_KEYS) delete process.env[key];
  Object.assign(process.env, values);
}

function clearLimiters() {
  const scope = globalThis as unknown as Record<symbol, unknown>;
  delete scope[Symbol.for("steam-name-matcher.query-rate-limiter")];
  delete scope[Symbol.for("steam-name-matcher.verify-rate-limiter")];
}

async function sessionCookie(): Promise<string> {
  const session = await issueSessionCookie(SESSION_SECRET, 30);
  return `sn-session=${session.value}`;
}

function request(
  path: string,
  init: ConstructorParameters<typeof NextRequest>[1] = {},
  host = "matcher.example.com",
) {
  return new NextRequest(`https://${host}${path}`, init);
}

function backendResponse(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function outcomeFor(query: string): SearchOutcome {
  if (query === "Hades") return hadesOutcome;
  if (query === "Portal 2") return portal2Outcome;
  return portalOutcome;
}

function mockBackend() {
  return vi.fn(
    async (input: string | URL | Request, init?: RequestInit) => {
      void input;
      const body = JSON.parse(String(init?.body)) as {
        items: Array<{ id: string; query: string }>;
      };
      return backendResponse({
        results: body.items.map((item) => ({
          id: item.id,
          ok: true,
          ...outcomeFor(item.query),
        })),
      });
    },
  );
}

beforeEach(() => {
  install(validEnv());
  clearLimiters();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  process.env = { ...ORIGINAL_ENV };
  clearLimiters();
});

describe("public batch proxy", () => {
  it("rejects an unverified request on a newly configured domain and accepts a valid session", async () => {
    const fetchMock = mockBackend();
    vi.stubGlobal("fetch", fetchMock);
    const body = JSON.stringify({
      items: [{ id: "a", query: "Portal 2", stripPrices: false }],
    });

    const rejected = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      }),
    );
    expect(rejected.status).toBe(403);
    expect((await rejected.json()).error.code).toBe("verification_required");
    expect(fetchMock).not.toHaveBeenCalled();

    const expired = await issueSessionCookie(SESSION_SECRET, 30, Date.now() - 31_000);
    const rejectedExpired = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: `sn-session=${expired.value}`,
        },
        body,
      }),
    );
    expect(rejectedExpired.status).toBe(403);

    const accepted = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: await sessionCookie(),
        },
        body,
      }),
    );
    expect(accepted.status).toBe(200);
    const payload = await accepted.json();
    expect(payload.results[0]).toMatchObject({
      id: "a",
      ok: true,
      match_type: "exact",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("deduplicates before calling the internal API and fans results back to every line id", async () => {
    const fetchMock = mockBackend();
    vi.stubGlobal("fetch", fetchMock);
    const body = JSON.stringify({
      items: [
        { id: "a", query: "Hades", stripPrices: false },
        { id: "b", query: "  Hades ", stripPrices: false },
        { id: "c", query: "Portal 2", stripPrices: false },
      ],
    });

    const response = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: await sessionCookie(),
        },
        body,
      }),
    );
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.meta).toMatchObject({
      requestedLines: 3,
      uniqueQueries: 2,
    });
    expect(payload.results.map((item: { id: string }) => item.id)).toEqual([
      "a",
      "b",
      "c",
    ]);
    expect(payload.results[0].candidates.map((c: { app_id: number }) => c.app_id)).toEqual([
      1100, 1101,
    ]);
    expect(payload.results[1].candidates).toEqual(payload.results[0].candidates);
    expect(payload.results[2].candidates[0].app_id).toBe(620);
    expect(response.headers.get("X-RateLimit-Remaining")).toBe("18");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://api:5000/search/batch");
    expect((init?.headers as Record<string, string>).Authorization).toBe(
      `Bearer ${INTERNAL_TOKEN}`,
    );
    const backendBody = JSON.parse(String(init?.body));
    expect(backendBody.items).toHaveLength(2);
    expect(backendBody.items.map((item: { query: string }) => item.query)).toEqual([
      "Hades",
      "Portal 2",
    ]);
  });

  it("charges rate-limit cost by distinct queries and source, returning 429 before calling Python", async () => {
    install({
      ...validEnv(),
      TRUST_PROXY: "true",
      RATE_LIMIT_QUERIES: "2",
    });
    const fetchMock = mockBackend();
    vi.stubGlobal("fetch", fetchMock);
    const cookie = await sessionCookie();
    const headers = (ip: string) => ({
      "Content-Type": "application/json",
      cookie,
      "x-real-ip": ip,
    });

    const duplicatePair = JSON.stringify({
      items: [
        { id: "a", query: "Hades", stripPrices: false },
        { id: "b", query: "Hades", stripPrices: false },
      ],
    });
    const first = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: headers("203.0.113.10"),
        body: duplicatePair,
      }),
    );
    expect(first.status).toBe(200);
    expect(first.headers.get("X-RateLimit-Remaining")).toBe("1");

    const twoUnique = JSON.stringify({
      items: [
        { id: "a", query: "Hades", stripPrices: false },
        { id: "b", query: "Portal 2", stripPrices: false },
      ],
    });
    const limited = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: headers("203.0.113.10"),
        body: twoUnique,
      }),
    );
    expect(limited.status).toBe(429);
    expect(limited.headers.get("Retry-After")).toBeTruthy();
    expect((await limited.json()).error.code).toBe("rate_limited");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const otherSource = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: headers("203.0.113.11"),
        body: twoUnique,
      }),
    );
    expect(otherSource.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("rejects disabled or invalid configuration and does not call the backend", async () => {
    install({});
    const fetchMock = mockBackend();
    vi.stubGlobal("fetch", fetchMock);

    const sessionResponse = await sessionGET(
      request("/api/session", { headers: { cookie: await sessionCookie() } }),
    );
    expect(sessionResponse.status).toBe(200);
    expect(await sessionResponse.json()).toMatchObject({
      configured: false,
      verified: false,
      siteKey: null,
    });

    const batch = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: await sessionCookie(),
        },
        body: JSON.stringify({
          items: [{ id: "a", query: "Portal", stripPrices: false }],
        }),
      }),
    );
    expect(batch.status).toBe(503);
    expect((await batch.json()).error.code).toBe("not_configured");

    const verify = await verifyPOST(
      request("/api/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: "token" }),
      }),
    );
    expect(verify.status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("surfaces database failure separately from a valid empty result", async () => {
    const fetchMock = vi.fn(async () =>
      backendResponse(
        {
          error: {
            code: "database_error",
            message: "The catalog database could not be queried.",
            retryable: true,
          },
        },
        503,
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const response = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: await sessionCookie(),
        },
        body: JSON.stringify({
          items: [{ id: "a", query: "Portal 2 15r", stripPrices: true }],
        }),
      }),
    );
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({
      error: { code: "database_error", retryable: true },
    });
  });

  it("maps a service credential error on the internal API to a generic backend failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        backendResponse(
          { error: { code: "unauthorized", message: "Invalid token" } },
          401,
        ),
      ),
    );
    const response = await batchPOST(
      request("/api/search/batch", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          cookie: await sessionCookie(),
        },
        body: JSON.stringify({
          items: [{ id: "a", query: "Portal", stripPrices: false }],
        }),
      }),
    );
    expect(response.status).toBe(502);
    const payload = await response.json();
    expect(payload.error.code).toBe("backend_error");
    expect(JSON.stringify(payload)).not.toContain("Invalid token");
  });
});

describe("single-query proxy and Turnstile verification", () => {
  it("keeps a working single-query path with session validation and metadata", async () => {
    const fetchMock = vi.fn(
      async (input: string | URL | Request, init?: RequestInit) => {
        void input;
        void init;
        return backendResponse(portal2Outcome);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    const response = await searchGET(
      request("/api/search?q=Portal%202&strip_prices=false&limit=3", {
        headers: { cookie: await sessionCookie() },
      }),
    );
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.match_type).toBe("exact");
    expect(payload.candidates[0].app_id).toBe(620);
    expect(payload.count).toBeUndefined();
    expect(payload.results).toBeUndefined();
    const [url] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("http://api:5000/search?");
    expect(String(url)).toContain("strip_prices=false");
  });

  it("verifies the Turnstile hostname against explicit config before issuing a session cookie", async () => {
    vi.stubEnv("NODE_ENV", "production");
    const fetchMock = vi.fn(async () =>
      backendResponse({ success: true, hostname: "old.vercel.app" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const makeRequest = () =>
      request("/api/verify", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-real-ip": "203.0.113.30",
        },
        body: JSON.stringify({ token: "turnstile-token" }),
      });

    const wrongHost = await verifyPOST(makeRequest());
    expect(wrongHost.status).toBe(403);
    expect(wrongHost.headers.get("set-cookie")).toBeNull();
    expect((await wrongHost.json()).error.code).toBe("verification_failed");

    fetchMock.mockResolvedValueOnce(
      backendResponse({ success: true, hostname: "matcher.example.com" }),
    );
    const accepted = await verifyPOST(makeRequest());
    expect(accepted.status).toBe(200);
    expect(accepted.headers.get("set-cookie")).toContain("sn-session=");
    expect(accepted.headers.get("set-cookie")).toContain("HttpOnly");
    expect(accepted.headers.get("set-cookie")).toContain("SameSite=strict");
    expect(accepted.headers.get("set-cookie")).toContain("Secure");
  });
});

describe("catalog status proxy", () => {
  it("returns safe PICS progress for the localized-name hint", async () => {
    const fetchMock = vi.fn(async (input: string | URL | Request) => {
      expect(String(input)).toContain("/ready");
      return backendResponse({
        status: "ready",
        pics: {
          pending: 120,
          complete: 30,
          unavailable: 2,
          retry: 1,
          total: 153,
          enrichment_complete: false,
        },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const response = await catalogStatusGET();
    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(await response.json()).toEqual({
      available: true,
      enrichmentComplete: false,
      pending: 120,
      complete: 30,
      unavailable: 2,
      retry: 1,
      total: 153,
    });
  });

  it("hides the hint when the base catalog is not ready", async () => {
    const fetchMock = vi.fn(async () =>
      backendResponse(
        {
          error: {
            code: "not_ready",
            message: "not ready",
            reason: "catalog_not_ready",
          },
        },
        503,
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const response = await catalogStatusGET();
    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({
      available: false,
      enrichmentComplete: false,
    });
  });
});
