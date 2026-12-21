import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  readServerConfig,
  toPublicServerConfig,
} from "@/lib/server/config";

const ORIGINAL_ENV = { ...process.env };
const CONFIG_KEYS = [
  "BACKEND_URL",
  "INTERNAL_API_TOKEN",
  "TURNSTILE_SECRET_KEY",
  "TURNSTILE_SITE_KEY",
  "NEXT_PUBLIC_TURNSTILE_SITE_KEY",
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

function validEnv(): Record<string, string> {
  return {
    BACKEND_URL: "http://api:5000",
    INTERNAL_API_TOKEN: "internal-token-0123456789abcdefghijklmnopqrstuvwxyz",
    TURNSTILE_SECRET_KEY: "turnstile-secret",
    TURNSTILE_SITE_KEY: "turnstile-site-key",
    TURNSTILE_EXPECTED_HOSTNAME: "matcher.example.com",
    SESSION_SECRET: "session-secret-0123456789abcdefghijklmnopqrstuvwxyz",
  };
}

function install(values: Record<string, string>) {
  for (const key of CONFIG_KEYS) delete process.env[key];
  Object.assign(process.env, values);
}

beforeEach(() => {
  install(validEnv());
});

afterEach(() => {
  process.env = { ...ORIGINAL_ENV };
});

describe("server runtime configuration", () => {
  it("is configured only when every search/session/Turnstile setting is valid", () => {
    const runtime = readServerConfig();
    expect(runtime.configured).toBe(true);
    expect(runtime.errors).toEqual([]);
    expect(runtime.expectedHostnames.has("matcher.example.com")).toBe(true);
    expect(runtime.limits).toEqual({
      maxLines: 100,
      maxLineLength: 200,
      maxCandidates: 10,
      batchSize: 25,
    });
    expect(toPublicServerConfig(runtime, true)).toMatchObject({
      configured: true,
      verified: true,
      siteKey: "turnstile-site-key",
    });
  });

  it("fails closed when required secrets or explicit host configuration are missing", () => {
    install({});
    const runtime = readServerConfig();
    expect(runtime.configured).toBe(false);
    expect(runtime.errors).toEqual(
      expect.arrayContaining([
        expect.stringContaining("BACKEND_URL"),
        expect.stringContaining("SESSION_SECRET"),
        expect.stringContaining("TURNSTILE_EXPECTED_HOSTNAME"),
      ]),
    );
    expect(toPublicServerConfig(runtime, true)).toMatchObject({
      configured: false,
      verified: false,
      siteKey: null,
    });
  });

  it("rejects short shared secrets and scheme-bearing hostname entries", () => {
    install({
      ...validEnv(),
      INTERNAL_API_TOKEN: "short",
      SESSION_SECRET: "short",
      TURNSTILE_EXPECTED_HOSTNAME: "https://matcher.example.com/path",
    });
    const runtime = readServerConfig();
    expect(runtime.configured).toBe(false);
    expect(runtime.errors.join(" ")).toContain("INTERNAL_API_TOKEN");
    expect(runtime.errors.join(" ")).toContain("SESSION_SECRET");
    expect(runtime.errors.join(" ")).toContain("bare hostnames");
  });

  it("normalizes hostnames, parses trusted-proxy settings and range-checks limits", () => {
    install({
      ...validEnv(),
      TURNSTILE_EXPECTED_HOSTNAME: "Matcher.Example.com., localhost",
      TRUST_PROXY: "true",
      CLIENT_IP_HEADER: "X-Real-IP",
      MAX_LINES: "50",
      SEARCH_BATCH_SIZE: "10",
      RATE_LIMIT_QUERIES: "80",
      RATE_LIMIT_WINDOW_SECONDS: "30",
    });
    const runtime = readServerConfig();
    expect(runtime.configured).toBe(true);
    expect([...runtime.expectedHostnames]).toEqual([
      "matcher.example.com",
      "localhost",
    ]);
    expect(runtime.trustProxy).toBe(true);
    expect(runtime.clientIpHeader).toBe("x-real-ip");
    expect(runtime.limits.maxLines).toBe(50);
    expect(runtime.limits.batchSize).toBe(10);
    expect(runtime.rateLimitQueries).toBe(80);

    install({ ...validEnv(), MAX_LINES: "0", RATE_LIMIT_QUERIES: "NaN" });
    const invalid = readServerConfig();
    expect(invalid.configured).toBe(false);
    expect(invalid.errors.length).toBeGreaterThanOrEqual(2);
  });
});
