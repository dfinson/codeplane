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

/** Mobile peek bar above the feed: the section the agent is in now. Opens the Progress drawer. */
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
      <ChevronRight size={14} className="text-muted-foreground shrink-0" />
    </button>
  );
}
