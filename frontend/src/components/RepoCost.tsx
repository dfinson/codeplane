import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { DollarSign, BarChart3 } from "lucide-react";
import { toast } from "sonner";
import {
  fetchModelComparison, fetchYield,
} from "../api/client";
import type { ModelComparisonRow, YieldCategoryRow } from "../api/client-analytics";
import { Spinner } from "./ui/spinner";
import { Tooltip } from "./ui/tooltip";
import { CostEvidence } from "./CostEvidence";
import { selectClassName } from "./ui/select";
import { NO_USD_TITLE, UNKNOWN_USD, sumKnown } from "../lib/currency";
import { costLabel } from "../lib/jobCost";
import type { UsageAmount } from "../api/types";

function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  if (usd < 0.01) return "<$0.01";
  return `$${usd.toFixed(2)}`;
}

function modelUsage(usage: UsageAmount[], model: string): UsageAmount[] {
  return usage.filter((item) => item.model === model);
}

function CostCell({ usd, usage, perCount }: { usd: number | null | undefined; usage?: UsageAmount[]; perCount?: number }) {
  const label = costLabel(usd == null ? null : formatCost(usd), usage, { allRoles: true, perCount });
  return label ?? <span title={NO_USD_TITLE}>{UNKNOWN_USD}</span>;
}

export function RepoCost() {
  const { repoPath } = useParams<{ repoPath: string }>();
  const decoded = repoPath ?? "";

  const [loading, setLoading] = useState(true);
  const [period, setPeriod] = useState(30);
  const [models, setModels] = useState<ModelComparisonRow[]>([]);
  const [yieldData, setYieldData] = useState<YieldCategoryRow[]>([]);
  const [totalCost, setTotalCost] = useState<number | null>(null);
  const [totalJobs, setTotalJobs] = useState(0);
  const [costUsage, setCostUsage] = useState<UsageAmount[]>([]);

  useEffect(() => {
    if (!decoded) return;
    let ignore = false;
    setLoading(true);
    Promise.all([
      fetchModelComparison(period, decoded),
      fetchYield(period, decoded),
    ])
      .then(([modelRes, yieldRes]) => {
        if (ignore) return;
        setModels(modelRes.models);
        setYieldData(yieldRes.categories);
        setTotalCost(sumKnown(modelRes.models.map(m => m.totalCostUsd)));
        setTotalJobs(modelRes.models.reduce((s, m) => s + (m.jobCount || 0), 0));
        setCostUsage(modelRes.costUsage ?? []);
      })
      .catch(() => { if (!ignore) toast.error("Failed to load cost data"); })
      .finally(() => { if (!ignore) setLoading(false); });
    return () => { ignore = true; };
  }, [decoded, period]);

  return (
    <div className="max-w-4xl space-y-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-muted-foreground">Cost analytics</h2>
        <select
          value={period}
          onChange={(e) => setPeriod(Number(e.target.value))}
          className={selectClassName}
          aria-label="Time period"
        >
          <option value={7}>7 days</option>
          <option value={30}>30 days</option>
          <option value={90}>90 days</option>
          <option value={365}>1 year</option>
        </select>
      </div>

      {loading ? (
        <div className="flex justify-center py-12">
          <Spinner size="lg" />
        </div>
      ) : (
        <div className="space-y-5">
          {/* Summary cards */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div className="rounded-lg border border-border bg-card p-4 text-center">
              <p className="text-2xl font-bold text-foreground">{costLabel(totalCost == null ? null : formatCost(totalCost), costUsage, { allRoles: true }) ?? "Not reported"}</p>
              <Tooltip content="Verified USD plus native Copilot cost units and premium requests, kept separate and never converted.">
                <p className="text-xs text-muted-foreground cursor-help">Cost ({period}d)</p>
              </Tooltip>
            </div>
            <div className="rounded-lg border border-border bg-card p-4 text-center">
              <p className="text-2xl font-bold text-foreground">{totalJobs}</p>
              <p className="text-xs text-muted-foreground">Total Jobs</p>
            </div>
            <div className="rounded-lg border border-border bg-card p-4 text-center">
              <p className="text-2xl font-bold text-foreground">
                {totalJobs === 0
                  ? "No jobs"
                  : costLabel(totalCost == null ? null : formatCost(totalCost / totalJobs), costUsage, { allRoles: true, perCount: totalJobs }) ?? "Not reported"}
              </p>
              <Tooltip content="Cost divided by all jobs in the period, including jobs without cost evidence.">
                <p className="text-xs text-muted-foreground cursor-help">Cost per job</p>
              </Tooltip>
            </div>
          </div>
          <CostEvidence usage={costUsage} />

          {/* Model comparison */}
          {models.length > 0 && (
            <div className="rounded-lg border border-border bg-card overflow-x-auto">
              <div className="px-4 py-3 border-b border-border">
                <span className="text-sm font-semibold flex items-center gap-2">
                  <BarChart3 size={14} className="text-muted-foreground" />
                  Model Comparison
                </span>
              </div>
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-border text-xs text-muted-foreground">
                    <th className="text-left px-4 py-2 font-medium">Model</th>
                    <th className="text-right px-4 py-2 font-medium">Jobs</th>
                    <th className="text-right px-4 py-2 font-medium">Cost</th>
                    <th className="text-right px-4 py-2 font-medium">
                      <Tooltip content="Verified USD averages only jobs with USD evidence. Native units average over all jobs of the model.">
                        <span className="cursor-help">Average per job</span>
                      </Tooltip>
                    </th>
                    <th className="text-right px-4 py-2 font-medium">Requests</th>
                  </tr>
                </thead>
                <tbody>
                  {models.map((m) => (
                    <tr key={m.model} className="border-b border-border/50">
                      <td className="px-4 py-2 text-foreground font-medium truncate max-w-[12rem]">{m.model}</td>
                      <td className="px-4 py-2 text-right text-muted-foreground">{m.jobCount}</td>
                      <td className="px-4 py-2 text-right text-muted-foreground"><CostCell usd={m.totalCostUsd} usage={modelUsage(costUsage, m.model)} /></td>
                      <td className="px-4 py-2 text-right text-muted-foreground"><CostCell usd={m.avgCost} usage={modelUsage(costUsage, m.model)} perCount={m.jobCount} /></td>
                      <td className="px-4 py-2 text-right text-muted-foreground">{m.premiumRequests.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Yield breakdown */}
          {yieldData.length > 0 && (
            <div className="rounded-lg border border-border bg-card p-4 space-y-3">
              <span className="text-sm font-semibold flex items-center gap-2">
                <DollarSign size={14} className="text-muted-foreground" />
                Cost Yield Breakdown
              </span>
              <div className="space-y-2">
                {yieldData.map((cat) => (
                  <div key={cat.category} className="flex items-center gap-3">
                    <span className="text-xs text-foreground w-24 truncate">{cat.category}</span>
                    <div className="flex-1 bg-muted rounded-full h-2 overflow-hidden">
                      <div
                        className="bg-primary h-full rounded-full transition-all"
                        style={{ width: `${Math.min(100, cat.pctOfTotal ?? 0)}%` }}
                      />
                    </div>
                    <span className="text-xs text-muted-foreground w-16 text-right">
                      <CostCell usd={cat.totalCostUsd} />
                    </span>
                    <span className="text-xs text-muted-foreground w-10 text-right">
                      {cat.jobCount}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
