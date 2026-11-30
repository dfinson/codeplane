import { Progress } from "./ui/progress";
import { cn } from "../lib/utils";
import { useModelPricing } from "../hooks/useModelPricing";
import type { TelemetryData } from "./MetricsPanelTypes";
import { formatUsd } from "./MetricsPanelTypes";

export function CopilotCostView({ data }: { data: TelemetryData }) {
  const snapshots = data.quotaSnapshots ?? {};
  const snapshotEntries = Object.entries(snapshots);

  // Separate metered (non-unlimited) from unlimited snapshots
  const meteredEntries = snapshotEntries.filter(([, snap]) => !snap.isUnlimited);
  const allUnlimited = snapshotEntries.length > 0 && meteredEntries.length === 0;

  return (
    <div className="space-y-3">
      {(data.premiumRequests ?? 0) > 0 && (
        <div className="flex items-baseline justify-between text-xs">
          <span className="text-muted-foreground">This session</span>
          <span className="font-semibold tabular-nums text-yellow-400">
            {data.premiumRequests} premium request{data.premiumRequests !== 1 ? "s" : ""}
          </span>
        </div>
      )}

      {/* When all quotas are unlimited, show a single compact line */}
      {allUnlimited && (
        <div className="flex items-center justify-between text-xs">
          <span className="text-muted-foreground">Quota</span>
          <span className="text-green-400">Unlimited</span>
        </div>
      )}

      {/* Only render individual rows for metered (non-unlimited) quotas */}
      {meteredEntries.map(([key, snap]) => {
        const label = key.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
        const pct = snap.remainingPercentage;
        const usedPct = Math.min(100, 100 - pct);
        const exhausted = pct <= 0;
        const nearLimit = pct < 20 && pct > 0;

        return (
          <div key={key} className="space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="text-muted-foreground">{label}</span>
              <span className={cn("tabular-nums text-xs", exhausted ? "text-red-400" : nearLimit ? "text-yellow-400" : "text-muted-foreground")}>
                {snap.usedRequests.toFixed(1)} / {snap.entitlementRequests.toFixed(0)} used
                {snap.overage > 0 && ` (+${snap.overage.toFixed(1)} overage)`}
              </span>
            </div>
            <Progress
              value={usedPct}
              color={exhausted || nearLimit ? "red" : "blue"}
            />
            {snap.resetDate && (
              <p className="text-xs text-muted-foreground">
                Resets {new Date(snap.resetDate).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
              </p>
            )}
          </div>
        );
      })}

      {(data.premiumRequests ?? 0) === 0 && snapshotEntries.length === 0 && (
        <p className="text-xs text-muted-foreground italic">Premium request data available after session completes.</p>
      )}
    </div>
  );
}

export function ClaudeCostView({ data }: { data: TelemetryData }) {
  const totalCost = data.totalCost;
  const pricing = useModelPricing(data.model);

  return (
    <div className="space-y-2">
      <div className="flex items-baseline justify-between text-xs">
        <span className="text-muted-foreground">Total API cost</span>
        <span className={cn("font-semibold tabular-nums", (totalCost ?? -1) > 5 ? "text-red-400" : (totalCost ?? -1) > 1 ? "text-yellow-400" : "text-green-400")}>
          {formatUsd(totalCost)}
        </span>
      </div>

      {pricing && (
        <p className="text-xs text-muted-foreground">
          ${pricing.input}/MTok input · ${pricing.output}/MTok output
          {pricing.cache_read > 0 && ` · $${pricing.cache_read}/MTok cache read`}
        </p>
      )}

      {totalCost == null && (
        <p className="text-xs text-muted-foreground italic">Cost data available after session completes.</p>
      )}

      <p className="text-xs text-muted-foreground leading-snug">
        Claude Max and enterprise (Bedrock/Vertex/Foundry) plans do not expose quota via the SDK.
      </p>
    </div>
  );
}
