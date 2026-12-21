import { STEAM_STORE_URL } from "./constants";

export function stripPriceFromLine(line: string): string {
  const tokens = line.trim().split(/\s+/);
  if (tokens.length >= 2) {
    const last = tokens[tokens.length - 1];
    // Price-like: short, contains a digit (e.g. "4750", "6r", "11r")
    if (last.length <= 5 && /\d/.test(last)) {
      return tokens.slice(0, -1).join(" ");
    }
  }
  return line.trim();
}

export function parseLines(text: string, stripPrices = false): string[] {
  return text
    .split("\n")
    .map((line) => {
      const trimmed = line.trim();
      if (!trimmed) return null;
      return stripPrices ? stripPriceFromLine(trimmed) : trimmed;
    })
    .filter((line): line is string => line !== null && line.length > 0);
}

export function formatBbcode(appId: number, name?: string): string {
  const link = `${STEAM_STORE_URL}/${appId}`;
  return name ? `[url=${link}]${name}[/url]` : `[url]${link}[/url]`;
}

export function computeBbcode(
  lines: string[],
  selected: Map<number, { app_id: number; name?: string }>,
): string {
  return lines
    .map((_, i) => {
      const game = selected.get(i);
      return game ? formatBbcode(game.app_id, game.name) : null;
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
