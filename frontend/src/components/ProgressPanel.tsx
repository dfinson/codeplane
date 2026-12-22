import { useMemo } from "react";
import { ChevronRight, ListChecks } from "lucide-react";
import { useStore, selectActivityTimeline, selectJobPlan } from "../store";
import { buildProgressToc, type ProgressToc } from "../lib/progressToc";
import { cn } from "../lib/utils";

/** The job's single table of contents, rebuilt whenever the plan or turns change. */
export function useProgressToc(jobId: string, jobState?: string): ProgressToc {
  const timeline = useStore(selectActivityTimeline(jobId));
  const planSteps = useStore(selectJobPlan(jobId));
  const jobTitle = useStore((s) => s.jobs[jobId]?.title ?? "");
  return useMemo(
    () => buildProgressToc(planSteps, timeline.activities, jobState, jobTitle),
    [planSteps, timeline.activities, jobState, jobTitle],
  );
}

export function ProgressBar({ done, total, className }: { done: number; total: number; className?: string }) {
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;
  return (
    <div
      className={cn("h-1 w-full rounded-full bg-muted overflow-hidden", className)}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={total}
      aria-valuenow={done}
    >
      <div
        className={cn(
          "h-full rounded-full transition-all duration-500 ease-out",
          pct === 100 ? "bg-emerald-400" : "bg-blue-400",
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

/** Mobile peek bar above the feed: where the agent is, and how far along. Opens the Progress drawer. */
export function ProgressPeekBar({
  jobId,
  jobState,
  onOpen,
}: {
  jobId: string;
  jobState?: string;
  onOpen: () => void;
}) {
  const toc = useProgressToc(jobId, jobState);
  if (toc.total === 0) return null;
  const complete = toc.done === toc.total;
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label="Open progress"
      className="md:hidden flex items-center gap-2 w-full px-3 py-2 border-b border-border bg-card text-left active:bg-accent/50"
    >
      <ListChecks size={14} className={cn("shrink-0", complete ? "text-emerald-400" : "text-blue-400")} />
      <span className="text-xs font-medium text-foreground truncate flex-1 min-w-0">
        {toc.current?.label ?? "Progress"}
      </span>
      <span className="text-[0.75rem] text-muted-foreground tabular-nums shrink-0">
        {toc.done}/{toc.total}
      </span>
      <ProgressBar done={toc.done} total={toc.total} className="w-12 shrink-0" />
      <ChevronRight size={14} className="text-muted-foreground shrink-0" />
    </button>
  );
}
