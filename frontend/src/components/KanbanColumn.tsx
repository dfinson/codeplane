import { memo, type ReactNode } from "react";
import { PlayCircle, CheckCircle2 } from "lucide-react";
import type { JobSummary } from "../store";
import type { ApprovalQuestion } from "../lib/policyAction";
import type { JobIdentityOf } from "../lib/jobIdentity";
import { JobCard } from "./JobCard";
import { Button } from "./ui/button";
import { Tooltip } from "./ui/tooltip";

interface KanbanColumnProps {
  title: string;
  jobs: JobSummary[];
  onOpen: (jobId: string) => void;
  identityOf: JobIdentityOf;
  decisionOf: (job: JobSummary) => ApprovalQuestion | undefined;
  onLoadMore?: () => void;
  hasMore?: boolean;
  /** True when a search filter hides every job this column would otherwise show. */
  filtered?: boolean;
  /** Cards rendered before the jobs (planned tasks), counted separately in the header. */
  prepend?: ReactNode;
  prependCount?: number;
}

export const KanbanColumn = memo(function KanbanColumn({
  title,
  jobs,
  onOpen,
  identityOf,
  decisionOf,
  onLoadMore,
  hasMore,
  filtered,
  prepend,
  prependCount = 0,
}: KanbanColumnProps) {
  return (
    <div className="flex flex-col overflow-hidden h-full rounded-lg border border-border bg-card" role="region" aria-label={title}>
      <div className="flex items-center justify-between px-4 py-3 border-b border-border shrink-0">
        <span className="text-sm font-semibold text-muted-foreground">{title}</span>
        <Tooltip content={`${jobs.length} ${jobs.length === 1 ? "job" : "jobs"}${prependCount > 0 ? ` and ${prependCount} planned ${prependCount === 1 ? "task" : "tasks"}` : ""} in this column`}>
          <span className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium text-muted-foreground">
            {jobs.length}{prependCount > 0 && ` + ${prependCount} planned`}
          </span>
        </Tooltip>
      </div>

      <div className="flex flex-col gap-2 flex-1 min-h-0 overflow-y-auto p-2">
        {prepend}
        {jobs.length === 0 && prependCount === 0 ? (
          (() => {
            if (filtered) {
              return <p className="px-4 py-6 text-center text-sm text-muted-foreground">No jobs match your filter</p>;
            }
            if (title === "In Progress") {
              return (
                <div className="flex flex-col items-center gap-3 px-4 py-6">
                  <div className="rounded-full bg-primary/10 p-3">
                    <PlayCircle className="h-6 w-6 text-primary" aria-hidden="true" />
                  </div>
                  <div className="text-center">
                    <p className="text-sm font-medium text-muted-foreground">No jobs running</p>
                    <p className="text-xs text-muted-foreground/90 mt-1">Create a new job to get started</p>
                  </div>
                </div>
              );
            }
            if (title === "Awaiting Input") {
              return (
                <div className="flex flex-col items-center gap-3 px-4 py-6">
                  <div className="rounded-full bg-emerald-500/10 p-3">
                    <CheckCircle2 className="h-6 w-6 text-emerald-500" aria-hidden="true" />
                  </div>
                  <div className="text-center">
                    <p className="text-sm font-medium text-muted-foreground">All caught up</p>
                    <p className="text-xs text-muted-foreground/90 mt-1">Nothing is waiting for your input</p>
                  </div>
                </div>
              );
            }
            if (title === "Failed") {
              return (
                <div className="flex flex-col items-center gap-3 px-4 py-6">
                  <div className="rounded-full bg-emerald-500/10 p-3">
                    <CheckCircle2 className="h-6 w-6 text-emerald-500" aria-hidden="true" />
                  </div>
                  <div className="text-center">
                    <p className="text-sm font-medium text-muted-foreground">All clear</p>
                    <p className="text-xs text-muted-foreground/90 mt-1">No failures or issues</p>
                  </div>
                </div>
              );
            }
            return (
              <p className="text-center text-sm text-muted-foreground px-4">
                No {title.toLowerCase()} jobs
              </p>
            );
          })()
        ) : (
          jobs.map((job) => <JobCard key={job.id} job={job} onOpen={onOpen} identity={identityOf(job)} decision={decisionOf(job)} />)
        )}
        {hasMore && onLoadMore && (
          <Button variant="ghost" size="sm" className="w-full" onClick={onLoadMore}>
            Load more
          </Button>
        )}
      </div>
    </div>
  );
});
