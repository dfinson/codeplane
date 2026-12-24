import { useState, useEffect, useCallback, useLayoutEffect, useMemo, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useVirtualizer } from "@tanstack/react-virtual";
import { toast } from "sonner";
import { useShallow } from "zustand/react/shallow";
import { ArrowLeft, Search } from "lucide-react";
import { useStore, selectArchivedJobs, beginJobRead } from "../store";
import type { JobSummary } from "../store";
import { fetchJobs } from "../api/client";
import { StateBadge } from "./StateBadge";
import { Tooltip } from "./ui/tooltip";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { jobIdentityResolver, type JobIdentity } from "../lib/jobIdentity";
import { useProjects } from "../hooks/useProjects";
import { JobLineage } from "./JobLineage";
import { useBoardFilters } from "../hooks/useBoardFilters";
import { scopedPath } from "../hooks/useScope";
import { RepoFilter } from "./KanbanBoard";

const HISTORY_STATES = "review,completed,failed,canceled";

const RESOLUTION_FILTERS = [
  { value: "all", label: "All" },
  { value: "merged", label: "Merged" },
  { value: "pr_created", label: "PR created" },
  { value: "discarded", label: "Discarded" },
  { value: "failed", label: "Failed" },
  { value: "canceled", label: "Canceled" },
] as const;

const RESOLUTION_HINTS: Record<string, string> = {
  merged: "changes merged into the base branch",
  pr_created: "pull request opened for review",
  discarded: "changes discarded",
};

export function HistoryScreen() {
  const navigate = useNavigate();
  const allArchived = useStore(useShallow(selectArchivedJobs));
  const { scope, repo, setRepo, inScopeOnly } = useBoardFilters();
  const archivedJobs = useMemo(() => inScopeOnly(allArchived), [allArchived, inScopeOnly]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [cursor, setCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const { data: projects } = useProjects();
  const identityOf = useMemo(() => jobIdentityResolver(projects), [projects]);

  // The server narrows pages to the scope so a busy fleet cannot crowd a project
  // out of the first page; the client filter above stays as the source of truth.
  const scopeQuery = useMemo(
    () => ({ projectId: scope.projectId ?? undefined, repo: repo ?? undefined }),
    [scope.projectId, repo],
  );

  // Load archived jobs for the scope
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setCursor(null);
    setHasMore(false);
    const readSeq = beginJobRead();
    fetchJobs({ state: HISTORY_STATES, limit: 100, archived: true, ...scopeQuery })
      .then((result) => {
        if (cancelled) return;
        useStore.getState().upsertJobs(result.items as JobSummary[], readSeq);
        setCursor(result.cursor);
        setHasMore(result.hasMore);
      })
      .catch((err) => {
        if (!cancelled) console.error("Failed to fetch job history", err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [scopeQuery]);

  // The ref guards clicks that land before React re-renders the disabled button.
  const loadingMoreRef = useRef(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const loadMore = useCallback(async () => {
    if (!cursor || loadingMoreRef.current) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    try {
      const readSeq = beginJobRead();
      const result = await fetchJobs({ state: HISTORY_STATES, limit: 50, cursor, archived: true, ...scopeQuery });
      useStore.getState().upsertJobs(result.items as JobSummary[], readSeq);
      setCursor(result.cursor);
      setHasMore(result.hasMore);
    } catch (err) {
      toast.error(`Could not load more job history: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      loadingMoreRef.current = false;
      setLoadingMore(false);
    }
  }, [cursor, scopeQuery]);

  const filtered = useMemo(() => {
    let jobs = archivedJobs;
    if (search) {
      const q = search.toLowerCase();
      jobs = jobs.filter(
        (j) =>
          (j.title ?? "").toLowerCase().includes(q) ||
          j.prompt.toLowerCase().includes(q) ||
          j.id.toLowerCase().includes(q) ||
          (j.repo ?? "").toLowerCase().includes(q) ||
          (identityOf(j).project ?? "").toLowerCase().includes(q),
      );
    }
    if (filter !== "all") {
      jobs = jobs.filter((j) => {
        if (filter === "failed") return j.state === "failed";
        if (filter === "canceled") return j.state === "canceled";
        return j.resolution === filter;
      });
    }
    return jobs;
  }, [archivedJobs, search, filter, identityOf]);

  return (
    <div className="max-w-4xl mx-auto">
      <Button variant="ghost" size="sm" onClick={() => navigate(scopedPath(scope.projectId, "board"))} className="mb-4">
        <ArrowLeft size={14} />
        Jobs
      </Button>

      <h3 className="text-lg font-semibold text-foreground mb-4">{scope.projectId ? `${scope.project?.name ?? "Project"} history` : "Job History"}</h3>

      {/* Filters */}
      <div className="flex flex-wrap gap-2 mb-4">
        <div className="relative flex-1 min-w-[200px]">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <Input
            placeholder="Search by title, prompt, project..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="pl-8 h-8 sm:h-8 min-h-[44px] sm:min-h-0 text-sm"
            aria-label="Search jobs"
          />
        </div>
        <RepoFilter repoPaths={scope.repoPaths} repo={repo} onChange={setRepo} />
        <div className="flex rounded-lg bg-muted p-0.5 gap-0.5">
          {RESOLUTION_FILTERS.map((f) => (
            <button
              key={f.value}
              onClick={() => setFilter(f.value)}
              aria-pressed={filter === f.value}
              className={`rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors min-h-[44px] sm:min-h-0 flex items-center ${
                filter === f.value
                  ? "bg-background text-foreground shadow"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {loading ? (
        <div className="flex justify-center py-12">
          <Spinner />
        </div>
      ) : filtered.length === 0 ? (
        <p className="text-sm text-muted-foreground text-center py-12">
          No archived jobs{search ? " matching your search" : ""}
        </p>
      ) : (
        <div>
          <HistoryList jobs={filtered} identityOf={identityOf} onNavigate={(jobId) => navigate(`/jobs/${jobId}`)} />
          {hasMore && (
            <Button variant="ghost" className="w-full mt-2" onClick={loadMore} disabled={loadingMore}>
              {loadingMore ? "Loading..." : "Load more"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

const ROW_GAP_PX = 8;

// The app shell's <main> is the scroll container, so rows are virtualized
// against it with the list's offset inside it as the scroll margin.
function HistoryList({ jobs, identityOf, onNavigate }: { jobs: JobSummary[]; identityOf: (job: JobSummary) => JobIdentity; onNavigate: (jobId: string) => void }) {
  const listRef = useRef<HTMLDivElement>(null);
  const [scrollElement, setScrollElement] = useState<HTMLElement | null>(null);
  const [scrollMargin, setScrollMargin] = useState(0);

  useLayoutEffect(() => {
    const list = listRef.current;
    const main = list?.closest("main") ?? null;
    if (!list || !main) return;
    const measure = () => {
      setScrollMargin(list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop);
    };
    setScrollElement(main);
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  const virtualizer = useVirtualizer({
    count: jobs.length,
    getScrollElement: () => scrollElement,
    estimateSize: () => 96,
    gap: ROW_GAP_PX,
    overscan: 8,
    scrollMargin,
    getItemKey: (index) => jobs[index]?.id ?? index,
  });

  if (!scrollElement) {
    return (
      <div ref={listRef} className="space-y-2">
        {jobs.map((job) => (
          <HistoryRow key={job.id} job={job} identity={identityOf(job)} onNavigate={() => onNavigate(job.id)} />
        ))}
      </div>
    );
  }

  return (
    <div ref={listRef} style={{ height: `${virtualizer.getTotalSize()}px`, position: "relative", width: "100%" }}>
      {virtualizer.getVirtualItems().map((item) => {
        const job = jobs[item.index];
        if (!job) return null;
        return (
          <div
            key={item.key}
            data-index={item.index}
            ref={virtualizer.measureElement}
            style={{ position: "absolute", top: 0, left: 0, width: "100%", transform: `translateY(${item.start - scrollMargin}px)` }}
          >
            <HistoryRow job={job} identity={identityOf(job)} onNavigate={() => onNavigate(job.id)} />
          </div>
        );
      })}
    </div>
  );
}

function HistoryRow({ job, identity, onNavigate }: { job: JobSummary; identity: JobIdentity; onNavigate: () => void }) {
  const resolutionColor: Record<string, string> = {
    merged: "text-green-500",
    pr_created: "text-blue-500",
    discarded: "text-muted-foreground",
  };

  return (
    <button
      className="w-full flex items-center gap-3 rounded-lg border border-border bg-card p-3 text-left cursor-pointer hover:border-primary/60 hover:bg-accent transition-colors focus:outline-none focus:ring-2 focus:ring-primary"
      onClick={onNavigate}
    >
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 mb-0.5">
          <span className="text-sm font-semibold truncate">{job.title ?? job.id}</span>
          <StateBadge state={job.state} />
          {job.resolution && (
            <Tooltip content={`How the job was resolved: ${RESOLUTION_HINTS[job.resolution] ?? job.resolution}`}>
              <span className={`text-xs font-medium ${resolutionColor[job.resolution] ?? "text-muted-foreground"}`}>
                {job.resolution}
              </span>
            </Tooltip>
          )}
        </div>
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          {(identity.project || identity.repo) && (
            <span className="min-w-0 truncate">
              {identity.project && <span className="font-medium text-foreground/90" title={`Project: ${identity.project}`}>{identity.project}</span>}
              {identity.project && identity.repo && <span aria-hidden="true"> / </span>}
              {identity.repo && <span className="font-mono" title={`Repository: ${identity.repo}`}>{identity.repo}</span>}
            </span>
          )}
          <Tooltip content="Job ID">
            <span className="font-mono">{job.id}</span>
          </Tooltip>
          {job.completedAt && <span>{new Date(job.completedAt).toLocaleDateString()}</span>}
        </div>
        <Tooltip content={job.prompt}>
          <p className="text-xs text-foreground/80 truncate mt-0.5">{job.prompt}</p>
        </Tooltip>
        <JobLineage jobId={job.id} parentJobId={job.parentJobId} />
      </div>
    </button>
  );
}
