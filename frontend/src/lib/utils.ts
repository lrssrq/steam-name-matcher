import { STEAM_STORE_URL } from "./constants";

/** Parse non-empty trimmed raw lines. Price recognition is backend-only. */
export function parseLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export function formatBbcode(appId: number, name?: string): string {
  const link = `${STEAM_STORE_URL}/${appId}`;
  return name ? `[url=${link}]${name}[/url]` : `[url]${link}[/url]`;
}

export async function processWithConcurrency<T>(
  items: T[],
  concurrency: number,
  handler: (item: T, index: number) => Promise<void>,
  signal: AbortSignal,
): Promise<void> {
  let nextIndex = 0;
  const worker = async () => {
    while (nextIndex < items.length && !signal.aborted) {
      const index = nextIndex;
      nextIndex += 1;
      await handler(items[index], index);
    }
  };
  await Promise.all(
    Array.from(
      { length: Math.min(Math.max(1, concurrency), items.length) },
      () => worker(),
    ),
  );
}
