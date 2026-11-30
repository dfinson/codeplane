import { useMemo } from "react";
import { Link } from "react-router-dom";
import { CornerLeftUp, GitFork } from "lucide-react";
import { useStore, selectChildJobIndex, selectJobTitle } from "../store";
import { Tooltip } from "./ui/tooltip";

export interface LineageJob {
  id: string;
  title?: string | null;
  parentJobId?: string | null;
}

interface JobLineageProps {
  jobId: string;
  parentJobId?: string | null;
  /** Jobs the caller loaded outside the global store, such as Project Board pages. */
  related?: ReadonlyArray<LineageJob>;
  /**
   * Render the parent as a link and the child count as a focusable tooltip trigger.
   * Leave off inside interactive containers such as row buttons and links.
   */
  interactive?: boolean;
}

const CHILD_COUNT_HINT = "Child jobs started from this job that are loaded in this view";

/** Parent and child job summary for job list rows and cards. */
export function JobLineage({ jobId, parentJobId, related, interactive = false }: JobLineageProps) {
  const storeParentTitle = useStore(selectJobTitle(parentJobId));
  const storeChildren = useStore((state) => selectChildJobIndex(state)[jobId]);
  const parentTitle = useMemo(
    () => storeParentTitle ?? related?.find((job) => job.id === parentJobId)?.title ?? null,
    [storeParentTitle, related, parentJobId],
  );
  const childCount = useMemo(() => {
    const ids = new Set(storeChildren?.map((job) => job.id));
    for (const job of related ?? []) if (job.parentJobId === jobId) ids.add(job.id);
    return ids.size;
  }, [storeChildren, related, jobId]);

  if (!parentJobId && childCount === 0) return null;
  const parentLabel = parentTitle || parentJobId;
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" data-testid="job-lineage">
      {parentJobId && (
        <span className="inline-flex min-w-0 max-w-full items-center gap-1">
          <CornerLeftUp size={11} className="shrink-0" aria-hidden />
          <span className="truncate">
            Parent job:{" "}
            {interactive
              ? <Link className="text-primary underline" to={`/jobs/${encodeURIComponent(parentJobId)}`}>{parentLabel}</Link>
              : parentLabel}
          </span>
        </span>
      )}
      {childCount > 0 && (interactive ? (
        <Tooltip content={CHILD_COUNT_HINT}>
          <span tabIndex={0} className="inline-flex items-center gap-1 rounded-full border border-border px-1.5 py-0.5 focus:outline-none focus-visible:ring-1 focus-visible:ring-primary">
            <GitFork size={10} aria-hidden />
            {childCount} child job{childCount === 1 ? "" : "s"}
          </span>
        </Tooltip>
      ) : (
        <span title={CHILD_COUNT_HINT} className="inline-flex items-center gap-1 rounded-full border border-border px-1.5 py-0.5">
          <GitFork size={10} aria-hidden />
          <span>{childCount} child job{childCount === 1 ? "" : "s"}</span>
          <span className="sr-only"> started from this job and loaded in this view</span>
        </span>
      ))}
    </div>
  );
}
