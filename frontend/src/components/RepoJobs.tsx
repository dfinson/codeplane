import { useEffect, useMemo, useState } from "react";
import { useParams, Link } from "react-router-dom";
import { toast } from "sonner";
import { fetchAnalyticsJobs } from "../api/client";
import { JobLineage, type LineageJob } from "./JobLineage";
import { Spinner } from "./ui/spinner";
import { cn } from "../lib/utils";
import { selectClassName } from "./ui/select";
import { NO_USD_TITLE, UNKNOWN_USD } from "../lib/currency";
import { costLabel } from "../lib/jobCost";
import type { UsageAmount } from "../api/types";

function stateColor(state: string): string {
  switch (state) {
    case "running":
    case "preparing":
      return "text-blue-400";
    case "completed":
      return "text-green-400";
    case "failed":
    case "error":
      return "text-red-400";
    case "paused":
      return "text-yellow-400";
    default:
      return "text-muted-foreground";
  }
}

function formatCost(usd: number): string {
  if (usd === 0) return "$0.00";
  if (usd < 0.01) return "<$0.01";
  return `$${usd.toFixed(2)}`;
}

function formatDate(dateStr: string): string {
  return new Date(dateStr).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

interface JobRow {
  job_id: string;
  title?: string;
  status: string;
  model?: string;
  total_cost_usd?: number | null;
  cost_usage?: UsageAmount[];
  input_tokens?: number;
  output_tokens?: number;
  duration_ms?: number;
  completed_at?: string;
  created_at?: string;
  parent_job_id?: string | null;
}

export function RepoJobs() {
  const { repoPath } = useParams<{ repoPath: string }>();
  const decoded = repoPath ?? "";

  const [loading, setLoading] = useState(true);
  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [period, setPeriod] = useState(30);
  const lineageJobs = useMemo<LineageJob[]>(
    () => jobs.map((job) => ({ id: job.job_id, title: job.title, parentJobId: job.parent_job_id })),
    [jobs],
  );

  useEffect(() => {
    if (!decoded) return;
    let ignore = false;
    setLoading(true);
    fetchAnalyticsJobs({ period, repo: decoded, limit: 100 })
      .then((res) => { if (!ignore) setJobs(res.jobs as unknown as JobRow[]); })
      .catch(() => { if (!ignore) toast.error("Failed to load jobs"); })
      .finally(() => { if (!ignore) setLoading(false); });
    return () => { ignore = true; };
  }, [decoded, period]);

  return (
    <div className="max-w-4xl space-y-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-muted-foreground">Jobs in this repository</h2>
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
      ) : jobs.length === 0 ? (
        <p className="text-sm text-muted-foreground text-center py-12">
          No jobs found for this repository in the last {period} days.
        </p>
      ) : (
        <div className="rounded-lg border border-border bg-card overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-xs text-muted-foreground">
                <th className="text-left px-4 py-2.5 font-medium">Job</th>
                <th className="text-left px-4 py-2.5 font-medium">State</th>
                <th className="text-left px-4 py-2.5 font-medium">Model</th>
                <th className="text-right px-4 py-2.5 font-medium">Cost</th>
                <th className="text-right px-4 py-2.5 font-medium">Tokens</th>
                <th className="text-right px-4 py-2.5 font-medium">Date</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.job_id} className="border-b border-border/50 hover:bg-accent/30 transition-colors">
                  <td className="px-4 py-2.5">
                    <Link
                      to={`/jobs/${job.job_id}`}
                      className="text-foreground/90 hover:text-foreground font-medium truncate block max-w-[16rem]"
                    >
                      {job.title || job.job_id.slice(0, 8)}
                    </Link>
                    <JobLineage jobId={job.job_id} parentJobId={job.parent_job_id} related={lineageJobs} interactive />
                  </td>
                  <td className="px-4 py-2.5">
                    <span className={cn("text-xs font-medium", stateColor(job.status))}>
                      {job.status}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-xs text-muted-foreground truncate max-w-[8rem]">
                    {job.model || "—"}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-right text-muted-foreground">
                    {costLabel(job.total_cost_usd == null ? null : formatCost(job.total_cost_usd), job.cost_usage)
                      ?? <span title={NO_USD_TITLE}>{UNKNOWN_USD}</span>}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-right text-muted-foreground">
                    {(job.input_tokens || 0) + (job.output_tokens || 0) > 0
                      ? ((job.input_tokens || 0) + (job.output_tokens || 0)).toLocaleString()
                      : "—"}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-right text-muted-foreground">
                    {job.completed_at ? formatDate(job.completed_at) : job.created_at ? formatDate(job.created_at) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
