/**
 * Highest used percentage across the metered quotas in a scorecard's quota JSON.
 *
 * Copilot stores one entry per resource key, each with `remaining_percentage`
 * (0-100) and `is_unlimited`. Older snapshots used `percentage_used` or
 * `used`/`total`. Unlimited quotas are ignored. Returns null when nothing is metered.
 */
export function quotaUsedPercent(quotaJson: string | null | undefined): number | null {
  if (!quotaJson) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(quotaJson);
  } catch {
    return null;
  }
  const entries = quotaEntries(parsed);
  let max: number | null = null;
  for (const entry of entries) {
    const pct = usedPercent(entry);
    if (pct != null && (max == null || pct > max)) max = pct;
  }
  return max;
}

type QuotaEntry = Record<string, unknown>;

function isEntry(value: unknown): value is QuotaEntry {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function quotaEntries(parsed: unknown): QuotaEntry[] {
  if (Array.isArray(parsed)) return parsed.length ? quotaEntries(parsed[parsed.length - 1]) : [];
  if (!isEntry(parsed)) return [];
  if (Array.isArray(parsed.snapshots)) return quotaEntries(parsed.snapshots);
  if (usedPercent(parsed) != null || parsed.is_unlimited != null) return [parsed];
  return Object.values(parsed).filter(isEntry);
}

function usedPercent(entry: QuotaEntry): number | null {
  if (entry.is_unlimited === true) return null;
  if (typeof entry.remaining_percentage === "number") return 100 - entry.remaining_percentage;
  if (typeof entry.percentage_used === "number") return entry.percentage_used;
  const used = Number(entry.used);
  const total = Number(entry.total);
  if (entry.used != null && entry.total != null && Number.isFinite(used) && total > 0) return (used / total) * 100;
  return null;
}
