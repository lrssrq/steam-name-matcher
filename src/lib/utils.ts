import { STEAM_STORE_URL } from "./constants";

export function parseLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export function formatBbcode(appId: number): string {
  return `[url]${STEAM_STORE_URL}/${appId}[/url]`;
}

export function computeBbcode(
  lines: string[],
  selected: Map<number, { app_id: number }>,
): string {
  return lines
    .map((_, i) => {
      const game = selected.get(i);
      return game ? formatBbcode(game.app_id) : null;
    })
    .filter(Boolean)
    .join("\n");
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
      const index = nextIndex++;
      await handler(items[index], index);
    }
  };

  await Promise.all(
    Array.from({ length: Math.min(concurrency, items.length) }, () => worker()),
  );
}
