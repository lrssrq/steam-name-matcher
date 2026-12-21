export interface RateLimitDecision {
  allowed: boolean;
  limit: number;
  remaining: number;
  retryAfterSeconds: number;
  resetAt: number;
}

interface Bucket {
  used: number;
  resetAt: number;
}

/**
 * Small fixed-window limiter for one Next.js server process.
 * A request's cost is the number of distinct catalog queries it actually
 * causes; duplicate lines are free.
 */
export class MemoryRateLimiter {
  private readonly buckets = new Map<string, Bucket>();
  private readonly limit: number;
  private readonly windowMs: number;

  constructor(limit: number, windowMs: number) {
    if (!Number.isInteger(limit) || limit < 1) {
      throw new Error("rate limit must be a positive integer");
    }
    if (!Number.isFinite(windowMs) || windowMs < 1) {
      throw new Error("rate limit window must be positive");
    }
    this.limit = limit;
    this.windowMs = windowMs;
  }

  consume(key: string, cost = 1, now = Date.now()): RateLimitDecision {
    if (!Number.isInteger(cost) || cost < 0) {
      throw new Error("rate limit cost must be a non-negative integer");
    }
    this.cleanup(now);
    let bucket = this.buckets.get(key);
    if (!bucket || now >= bucket.resetAt) {
      bucket = { used: 0, resetAt: now + this.windowMs };
      this.buckets.set(key, bucket);
    }

    const retryAfterSeconds = Math.max(1, Math.ceil((bucket.resetAt - now) / 1000));
    if (cost > this.limit || bucket.used + cost > this.limit) {
      return {
        allowed: false,
        limit: this.limit,
        remaining: Math.max(0, this.limit - bucket.used),
        retryAfterSeconds,
        resetAt: bucket.resetAt,
      };
    }

    bucket.used += cost;
    return {
      allowed: true,
      limit: this.limit,
      remaining: this.limit - bucket.used,
      retryAfterSeconds: 0,
      resetAt: bucket.resetAt,
    };
  }

  private cleanup(now: number): void {
    if (this.buckets.size < 4096) return;
    for (const [key, bucket] of this.buckets) {
      if (now >= bucket.resetAt) this.buckets.delete(key);
    }
  }
}

interface LimiterHolder {
  signature: string;
  limiter: MemoryRateLimiter;
}

const QUERY_LIMITER_KEY = Symbol.for("steam-namer-matcher.query-rate-limiter");
const VERIFY_LIMITER_KEY = Symbol.for("steam-namer-matcher.verify-rate-limiter");

type LimiterGlobal = typeof globalThis & {
  [QUERY_LIMITER_KEY]?: LimiterHolder;
  [VERIFY_LIMITER_KEY]?: LimiterHolder;
};

function getSingletonLimiter(
  symbol: typeof QUERY_LIMITER_KEY | typeof VERIFY_LIMITER_KEY,
  limit: number,
  windowSeconds: number,
): MemoryRateLimiter {
  const scope = globalThis as LimiterGlobal;
  const signature = `${limit}:${windowSeconds}`;
  const existing = scope[symbol];
  if (existing && existing.signature === signature) return existing.limiter;
  const holder = {
    signature,
    limiter: new MemoryRateLimiter(limit, windowSeconds * 1000),
  };
  scope[symbol] = holder;
  return holder.limiter;
}

export function getQueryRateLimiter(limit: number, windowSeconds: number) {
  return getSingletonLimiter(QUERY_LIMITER_KEY, limit, windowSeconds);
}

export function getVerifyRateLimiter(limit: number, windowSeconds: number) {
  return getSingletonLimiter(VERIFY_LIMITER_KEY, limit, windowSeconds);
}
