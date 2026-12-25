import { useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { PlayCircle, CheckCircle2, Search, Plus } from "lucide-react";
import { useStore, selectJobs, selectActiveJobs, selectSignoffJobs, selectAttentionJobs } from "../store";
import type { AppState, JobSummary } from "../store";
import { JobCard } from "./JobCard";
import { BoardView } from "./BoardView";
import { cn } from "../lib/utils";
import { KANBAN_COLUMNS } from "../constants/kanban";
import type { KanbanColumn } from "../constants/kanban";
import { Input } from "./ui/input";
import { Button } from "./ui/button";
import { useBoardFilters } from "../hooks/useBoardFilters";
import { RepoFilter } from "./KanbanBoard";
import { useJobCardProps } from "../hooks/useJobCardProps";
import { newJobPath } from "../hooks/useScope";

const TABS = [
  KANBAN_COLUMNS.IN_PROGRESS,
  KANBAN_COLUMNS.AWAITING_INPUT,
  KANBAN_COLUMNS.FAILED,
] as const;

function filterForTab(state: AppState, tab: KanbanColumn): JobSummary[] {
  switch (tab) {
    case KANBAN_COLUMNS.IN_PROGRESS:
      return selectActiveJobs(state);
    case KANBAN_COLUMNS.AWAITING_INPUT:
      return selectSignoffJobs(state);
    case KANBAN_COLUMNS.FAILED:
      return selectAttentionJobs(state);
    default:
      return [];
  }
}

export function MobileJobList({ inProgressPrepend, inProgressPrependCount = 0 }: { inProgressPrepend?: ReactNode; inProgressPrependCount?: number } = {}) {
  const navigate = useNavigate();
  const [chosenTab, setTab] = useState<KanbanColumn | null>(null);
  const filters = useBoardFilters();
  const { query, process, inScopeOnly, scope, repo } = filters;
  const { onOpen, identityOf, decisionOf } = useJobCardProps();
  const jobs = useStore(selectJobs);
  const counts = useMemo(
    () => new Map(TABS.map((t) => [t, inScopeOnly(filterForTab({ jobs } as AppState, t)).length])),
    [jobs, inScopeOnly],
  );
  const tabCount = (t: KanbanColumn) =>
    (counts.get(t) ?? 0) + (t === KANBAN_COLUMNS.IN_PROGRESS ? inProgressPrependCount : 0);
  // Until the user picks a tab, open on the first one that has something to show.
  const tab = chosenTab ?? TABS.find((t) => tabCount(t) > 0) ?? KANBAN_COLUMNS.IN_PROGRESS;

  const tabJobs = useMemo(() => inScopeOnly(filterForTab({ jobs } as AppState, tab)), [jobs, tab, inScopeOnly]);
  const filterHidesJobs = !!query.trim() && tabJobs.length > 0;
  const filtered = useMemo(() => process(tabJobs), [tabJobs, process]);
  const prepend = tab === KANBAN_COLUMNS.IN_PROGRESS ? inProgressPrepend : null;
  const prependCount = tab === KANBAN_COLUMNS.IN_PROGRESS ? inProgressPrependCount : 0;

  return (
    <div className="md:hidden" style={{ paddingBottom: "calc(6rem + env(safe-area-inset-bottom, 0px))" }}>
      <div className="flex items-center gap-2 mb-3">
      <div className="relative flex-1">
        <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none" />
        <Input
          value={query}
          onChange={(e) => filters.setQuery(e.target.value)}
          placeholder="Filter active jobs…"
          aria-label="Filter active jobs"
          className="pl-8 h-8 text-sm"
        />
      </div>
      <RepoFilter repoPaths={scope.repoPaths} repo={repo} onChange={filters.setRepo} className="h-8 gap-1.5 text-xs shrink-0" />
      </div>
      <BoardView filters={filters} jobs={filters.factory ? TABS.flatMap((t) => filterForTab({ jobs } as AppState, t)) : []}
        cards={{ onOpen, identityOf, decisionOf }} plans={inProgressPrepend} planCount={inProgressPrependCount}>
      <div className="flex rounded-lg bg-muted p-1 mb-4 gap-0.5" role="group" aria-label="Job status">
        {TABS.map((t) => {
          const count = tabCount(t);
          return (
            <button
              key={t}
              type="button"
              aria-pressed={tab === t}
              aria-label={count > 0 ? `${t}, ${count} ${count === 1 ? "job" : "jobs"}` : t}
              onClick={() => setTab(t)}
              className={cn(
                "flex-1 rounded-md px-2 py-2 text-xs font-medium transition-colors min-h-[44px] flex items-center justify-center gap-1.5",
                tab === t
                  ? "bg-background text-foreground shadow"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <span>{t}</span>
              {count > 0 && (
                <span className="inline-flex items-center rounded-full border border-border px-1.5 text-[0.75rem] font-medium text-muted-foreground">
                  {count}
                </span>
              )}
            </button>
          );
        })}
      </div>
      <div className="flex flex-col gap-2">
        {prepend}
        {filtered.length === 0 && prependCount === 0 ? (
          (() => {
            if (filterHidesJobs) {
              return <p className="px-4 py-6 text-center text-sm text-muted-foreground">No jobs match your filter</p>;
            }
            if (tab === KANBAN_COLUMNS.IN_PROGRESS) {
              return (
                <div className="flex flex-col items-center gap-3 px-4 py-6">
                  <div className="rounded-full bg-primary/10 p-3">
                    <PlayCircle className="h-6 w-6 text-primary" aria-hidden="true" />
                  </div>
                  <div className="text-center">
                    <p className="text-sm font-medium text-muted-foreground">No jobs running</p>
                    <p className="text-xs text-muted-foreground/90 mt-1">Create a new job to get started</p>
                  </div>
                  <Button size="sm" onClick={() => navigate(newJobPath(scope, repo))}>
                    <Plus size={14} />
                    New Job
                  </Button>
                </div>
              );
            }
            if (tab === KANBAN_COLUMNS.AWAITING_INPUT) {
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
            if (tab === KANBAN_COLUMNS.FAILED) {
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
            return null;
          })()
        ) : (
          filtered.map((job) => <JobCard key={job.id} job={job} onOpen={onOpen} identity={identityOf(job)} decision={decisionOf(job)} />)
        )}
      </div>
      </BoardView>
    </div>
  );
}
