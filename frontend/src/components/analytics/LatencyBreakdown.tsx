import { useMemo } from "react";
import type { LatencyBucket } from "../MetricsPanelTypes";
import { formatActivityBucket } from "../MetricsPanelTypes";
import { Tooltip } from "../ui/tooltip";

// ---------------------------------------------------------------------------
// Per-Job Latency Breakdown — mirrors cost breakdown with activity categories
// ---------------------------------------------------------------------------

export type LatencyBucketData = LatencyBucket;

interface Props {
  activityBuckets: LatencyBucketData[];
  categoryBuckets: LatencyBucketData[];
  totalDurationMs: number;
  idleMs: number;
  parallelismRatio: number;
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  return `${(ms / 60_000).toFixed(1)}m`;
}

const ACTIVITY_COLORS: Record<string, string> = {
  implementation: "bg-emerald-500",
  investigation: "bg-blue-500",
  verification: "bg-amber-500",
  git_ops: "bg-purple-500",
  setup: "bg-cyan-500",
  overhead: "bg-slate-400",
  reasoning: "bg-indigo-400",
  communication: "bg-violet-500",
  idle: "bg-slate-600",
  // Legacy
  delegation: "bg-blue-500",
};

export function LatencyBreakdown({
  activityBuckets,
  categoryBuckets,
  totalDurationMs,
  idleMs,
  parallelismRatio,
}: Props) {
  // Primary view: activity buckets (like cost breakdown)
  const segments = useMemo(() => {
    const buckets = activityBuckets.length > 0 ? activityBuckets : categoryBuckets;
    const sorted = [...buckets].sort(
      (a, b) => b.wallClockMs - a.wallClockMs,
    );
    // Add idle as a synthetic segment
    const all = [
      ...sorted,
      ...(idleMs > 0
        ? [
            {
              dimension: "category",
              bucket: "idle",
              wallClockMs: idleMs,
              sumDurationMs: idleMs,
              spanCount: 0,
              p50Ms: 0,
              p95Ms: 0,
              maxMs: 0,
              pctOfTotal:
                totalDurationMs > 0 ? (idleMs / totalDurationMs) * 100 : 0,
            },
          ]
        : []),
    ];
    return all;
  }, [activityBuckets, categoryBuckets, idleMs, totalDurationMs]);

  if (totalDurationMs <= 0 || segments.length === 0) {
    return null;
  }

  return (
    <div className="space-y-2">
      {/* Stacked bar */}
      <div className="h-4 rounded-full bg-muted overflow-hidden flex">
        {segments.map((seg) => {
          const pct =
            totalDurationMs > 0
              ? (seg.wallClockMs / totalDurationMs) * 100
              : 0;
          if (pct < 1) return null;
          return (
            <Tooltip key={seg.bucket} content={`${formatActivityBucket(seg.bucket)}: ${formatDuration(seg.wallClockMs)} (${pct.toFixed(0)}%)`}>
              <div
                className={`h-full ${ACTIVITY_COLORS[seg.bucket] ?? "bg-slate-400"} first:rounded-l-full last:rounded-r-full`}
                style={{ width: `${pct}%` }}
              />
            </Tooltip>
          );
        })}
      </div>

      {/* Legend + details */}
      <div className="grid grid-cols-2 gap-x-4 gap-y-1">
        {segments.map((seg) => {
          const pct =
            totalDurationMs > 0
              ? (seg.wallClockMs / totalDurationMs) * 100
              : 0;
          return (
            <div
              key={seg.bucket}
              className="flex items-center gap-1.5 text-[0.6875rem]"
            >
              <div
                className={`w-2 h-2 rounded-sm ${ACTIVITY_COLORS[seg.bucket] ?? "bg-slate-400"}`}
              />
              <span className="text-muted-foreground">
                {formatActivityBucket(seg.bucket)}
              </span>
              <span className="text-foreground ml-auto tabular-nums">
                {formatDuration(seg.wallClockMs)}
              </span>
              <span className="text-muted-foreground tabular-nums">
                ({pct.toFixed(0)}%)
              </span>
            </div>
          );
        })}
      </div>

      {/* Parallelism indicator */}
      {parallelismRatio > 1.1 && (
        <div className="text-[0.6875rem] text-muted-foreground">
          Parallelism ratio:{" "}
          <span className="text-foreground">
            {parallelismRatio.toFixed(2)}x
          </span>{" "}
          — operations overlapped in time
        </div>
      )}

      {/* P95 stats for top activities */}
      <div className="grid grid-cols-2 gap-x-4 gap-y-0.5">
        {(activityBuckets.length > 0 ? activityBuckets : categoryBuckets)
          .filter((b) => b.spanCount > 0)
          .sort((a, b) => b.p95Ms - a.p95Ms)
          .map((seg) => (
            <div
              key={seg.bucket}
              className="flex items-center gap-1 text-[0.6875rem] text-muted-foreground"
            >
              <span>{formatActivityBucket(seg.bucket)} p95:</span>
              <span className="text-foreground tabular-nums">
                {formatDuration(seg.p95Ms)}
              </span>
            </div>
          ))}
      </div>
    </div>
  );
}
