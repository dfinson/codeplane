/**
 * Highest used percentage across the metered quotas in a scorecard's quota JSON.
 *
 * Copilot stores one entry per resource key, each with `remaining_percentage`
 * (0-100) and `is_unlimited`. Unlimited quotas are ignored. Returns null when
 * nothing is metered.
 */
export function quotaUsedPercent(quotaJson: string | null | undefined): number | null {
  if (!quotaJson) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(quotaJson);
  } catch {
    return null;
  }
  if (!isEntry(parsed)) return null;
  let max: number | null = null;
  for (const entry of Object.values(parsed)) {
    if (!isEntry(entry) || entry.is_unlimited === true) continue;
    if (typeof entry.remaining_percentage !== "number") continue;
    const pct = 100 - entry.remaining_percentage;
    if (max == null || pct > max) max = pct;
  }
  return max;
}

type QuotaEntry = Record<string, unknown>;

function isEntry(value: unknown): value is QuotaEntry {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}