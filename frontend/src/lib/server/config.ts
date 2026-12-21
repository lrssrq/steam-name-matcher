import type { PublicServerConfig, RuntimeLimits } from "@/types/game";

export interface ServerRuntimeConfig {
  configured: boolean;
  errors: string[];
  backendUrl: string;
  internalApiToken: string;
  turnstileSecretKey: string;
  turnstileSiteKey: string;
  expectedHostnames: Set<string>;
  sessionSecret: string;
  sessionTtlSeconds: number;
  rateLimitQueries: number;
  rateLimitVerify: number;
  rateLimitWindowSeconds: number;
  trustProxy: boolean;
  clientIpHeader: string;
  limits: RuntimeLimits;
}

function readString(name: string): string {
  return (process.env[name] ?? "").trim();
}

function readInt(
  name: string,
  fallback: number,
  min: number,
  max: number,
  errors: string[],
): number {
  const raw = readString(name);
  if (!raw) return fallback;
  const parsed = Number(raw);
  if (!Number.isInteger(parsed) || parsed < min || parsed > max) {
    errors.push(`${name} must be an integer between ${min} and ${max}`);
    return fallback;
  }
  return parsed;
}

function readBoolean(name: string, fallback: boolean, errors: string[]): boolean {
  const raw = readString(name).toLowerCase();
  if (!raw) return fallback;
  if (["1", "true", "yes", "on"].includes(raw)) return true;
  if (["0", "false", "no", "off"].includes(raw)) return false;
  errors.push(`${name} must be a boolean`);
  return fallback;
}

export function readServerConfig(): ServerRuntimeConfig {
  const errors: string[] = [];

  const backendUrl = readString("BACKEND_URL").replace(/\/+$/, "");
  if (!backendUrl) {
    errors.push("BACKEND_URL is required");
  } else {
    try {
      const parsed = new URL(backendUrl);
      if (!["http:", "https:"].includes(parsed.protocol)) {
        errors.push("BACKEND_URL must use http or https");
      }
    } catch {
      errors.push("BACKEND_URL is not a valid URL");
    }
  }

  const internalApiToken = readString("INTERNAL_API_TOKEN");
  if (internalApiToken.length < 32) {
    errors.push("INTERNAL_API_TOKEN must be at least 32 characters");
  }

  const sessionSecret = readString("SESSION_SECRET");
  if (sessionSecret.length < 32) {
    errors.push("SESSION_SECRET must be at least 32 characters");
  }

  const turnstileSecretKey = readString("TURNSTILE_SECRET_KEY");
  if (!turnstileSecretKey) errors.push("TURNSTILE_SECRET_KEY is required");

  const turnstileSiteKey =
    readString("TURNSTILE_SITE_KEY") ||
    readString("NEXT_PUBLIC_TURNSTILE_SITE_KEY");
  if (!turnstileSiteKey) errors.push("TURNSTILE_SITE_KEY is required");

  const expectedHostnames = new Set<string>();
  for (const entry of readString("TURNSTILE_EXPECTED_HOSTNAME").split(",")) {
    const hostname = entry.trim().toLowerCase().replace(/\.$/, "");
    if (!hostname) continue;
    if (
      hostname.includes("://") ||
      hostname.includes("/") ||
      hostname.includes(":")
    ) {
      errors.push(
        "TURNSTILE_EXPECTED_HOSTNAME entries must be bare hostnames, without scheme, port or path",
      );
      continue;
    }
    expectedHostnames.add(hostname);
  }
  if (expectedHostnames.size === 0) {
    errors.push("TURNSTILE_EXPECTED_HOSTNAME is required");
  }

  const sessionTtlSeconds = readInt("SESSION_TTL_SECONDS", 30, 5, 300, errors);
  const rateLimitWindowSeconds = readInt(
    "RATE_LIMIT_WINDOW_SECONDS",
    60,
    1,
    3600,
    errors,
  );
  const rateLimitQueries = readInt(
    "RATE_LIMIT_QUERIES",
    120,
    1,
    100000,
    errors,
  );
  const rateLimitVerify = readInt("RATE_LIMIT_VERIFY", 10, 1, 10000, errors);
  const trustProxy = readBoolean("TRUST_PROXY", false, errors);
  let clientIpHeader = readString("CLIENT_IP_HEADER").toLowerCase() || "x-real-ip";
  if (!/^[a-z0-9-]+$/.test(clientIpHeader)) {
    errors.push("CLIENT_IP_HEADER must be a valid HTTP header name");
    clientIpHeader = "x-real-ip";
  }

  const limits: RuntimeLimits = {
    maxLines: readInt("MAX_LINES", 100, 1, 500, errors),
    maxLineLength: readInt("MAX_LINE_LENGTH", 200, 1, 1000, errors),
    maxCandidates: readInt("MAX_CANDIDATES", 10, 1, 50, errors),
    batchSize: readInt("SEARCH_BATCH_SIZE", 25, 1, 100, errors),
  };

  return {
    configured: errors.length === 0,
    errors,
    backendUrl,
    internalApiToken,
    turnstileSecretKey,
    turnstileSiteKey,
    expectedHostnames,
    sessionSecret,
    sessionTtlSeconds,
    rateLimitQueries,
    rateLimitVerify,
    rateLimitWindowSeconds,
    trustProxy,
    clientIpHeader,
    limits,
  };
}

export function toPublicServerConfig(
  runtime: ServerRuntimeConfig,
  verified: boolean,
): PublicServerConfig {
  return {
    configured: runtime.configured,
    verified: runtime.configured && verified,
    siteKey: runtime.configured ? runtime.turnstileSiteKey : null,
    limits: runtime.limits,
    rateLimit: {
      queries: runtime.rateLimitQueries,
      windowSeconds: runtime.rateLimitWindowSeconds,
    },
  };
}
