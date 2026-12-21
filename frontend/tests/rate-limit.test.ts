import { describe, expect, it } from "vitest";

import { MemoryRateLimiter } from "@/lib/rate-limit";

describe("MemoryRateLimiter", () => {
  it("counts actual query cost per source and rejects without consuming partial budget", () => {
    const limiter = new MemoryRateLimiter(5, 60_000);
    const start = 1_000_000;

    expect(limiter.consume("1.2.3.4", 3, start)).toMatchObject({
      allowed: true,
      remaining: 2,
    });
    expect(limiter.consume("1.2.3.4", 3, start + 100)).toMatchObject({
      allowed: false,
      remaining: 2,
      retryAfterSeconds: 60,
    });
    expect(limiter.consume("1.2.3.4", 2, start + 200)).toMatchObject({
      allowed: true,
      remaining: 0,
    });
    expect(limiter.consume("1.2.3.4", 1, start + 300).allowed).toBe(false);
    expect(limiter.consume("5.6.7.8", 1, start + 300)).toMatchObject({
      allowed: true,
      remaining: 4,
    });
  });

  it("resets at the next fixed window and never allows a single request above the limit", () => {
    const limiter = new MemoryRateLimiter(5, 60_000);
    const start = 5_000_000;

    expect(limiter.consume("source", 6, start)).toMatchObject({
      allowed: false,
      remaining: 5,
    });
    expect(limiter.consume("source", 5, start + 1).allowed).toBe(true);
    expect(limiter.consume("source", 1, start + 60_000).allowed).toBe(true);
  });

  it("treats duplicate lines as zero cost and validates its arguments", () => {
    const limiter = new MemoryRateLimiter(2, 1000);
    expect(limiter.consume("source", 0, 1).allowed).toBe(true);
    expect(limiter.consume("source", 2, 2).allowed).toBe(true);
    expect(() => new MemoryRateLimiter(0, 1000)).toThrow();
    expect(() => new MemoryRateLimiter(1, 0)).toThrow();
    expect(() => limiter.consume("source", -1, 3)).toThrow();
  });
});
