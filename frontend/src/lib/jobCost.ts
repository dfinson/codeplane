import type { Job, UsageAmount } from "../api/types";

type CostJob = Pick<Job, "totalCostUsd" | "totalTokens" | "costUsage">;

export interface UsageLabelOptions {
  /** Count every producer role (scouts, utilities) instead of only the primary agent. */
  allRoles?: boolean;
  /** Leave verified USD out, for callers that already show a USD figure. */
  excludeUsd?: boolean;
  /** Divide each unit total by this count, for per-job averages. */
  perCount?: number;
}

/**
 * Native cost evidence as one readable figure, for example "3.40 Copilot cost units"
 * or "$1.20 + 2.00 premium requests". Units are kept apart, never converted, and
 * legacy totals without a currency contract are withheld rather than guessed.
 */
export function usageCostLabel(
  usage: readonly UsageAmount[] | null | undefined,
  { allRoles = false, excludeUsd = false, perCount }: UsageLabelOptions = {},
): string | null {
  const amounts = new Map<string, number>();
  for (const item of usage ?? []) {
    if (!allRoles && item.role !== "primary") continue;
    const amount = Number(item.amount);
    if (!Number.isFinite(amount) || amount < 0) continue;
    const unit = item.unit === "USD" && item.currency === "USD" && item.verified
      ? (excludeUsd ? null : "USD")
      : item.unit === "copilot_cost_unit" && item.currency == null
        ? "Copilot cost units"
        : item.unit === "premium_requests" && item.currency == null
          ? "premium requests"
          : null;
    if (unit) amounts.set(unit, (amounts.get(unit) ?? 0) + amount);
  }
  if (!amounts.size) return null;
  const divisor = perCount && perCount > 0 ? perCount : 1;
  return [...amounts].map(([unit, total]) => {
    const amount = total / divisor;
    if (unit === "USD") return `$${formatAmount(amount)}`;
    if (unit === "premium requests") {
      return `${formatCount(amount)} ${amount === 1 ? "premium request" : unit}`;
    }
    return `${formatAmount(amount)} ${unit}`;
  }).join(" + ");
}

/**
 * A verified USD figure (already formatted) followed by any native non-USD units.
 * With `allRoles`, only non-USD units widen to every role. A missing `usdText`
 * falls back to primary-agent verified USD, so a scout's USD never stands in for
 * the primary subtotal.
 */
export function costLabel(
  usdText: string | null,
  usage: readonly UsageAmount[] | null | undefined,
  options: UsageLabelOptions = {},
): string | null {
  const usd = usdText ?? (options.excludeUsd ? null : usageCostLabel(
    (usage ?? []).filter((item) => item.role === "primary" && item.unit === "USD"),
    { perCount: options.perCount },
  ));
  const native = usageCostLabel(usage, { ...options, excludeUsd: true });
  return [usd, native].filter(Boolean).join(" + ") || null;
}

export function jobCostLabel(job: CostJob): string | null {
  return usageCostLabel(job.costUsage);
}

export function jobCostWithTokens(job: CostJob): string | null {
  const cost = jobCostLabel(job);
  if (!job.totalTokens) return cost;
  const tokens = job.totalTokens >= 1_000_000
    ? `${(job.totalTokens / 1_000_000).toFixed(1)}M`
    : job.totalTokens >= 1_000 ? `${(job.totalTokens / 1_000).toFixed(0)}k` : String(job.totalTokens);
  return cost ? `${cost} · ${tokens} tok` : `${tokens} tok`;
}

/** Premium requests are counted, so whole totals read as "6", averages as "1.50". */
function formatCount(amount: number): string {
  return Number.isInteger(amount) ? amount.toLocaleString() : formatAmount(amount);
}

function formatAmount(amount: number): string {
  const digits = amount > 0 && amount < 0.01 ? 4 : 2;
  return amount.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
