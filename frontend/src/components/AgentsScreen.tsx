import { Suspense, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AlertTriangle, ArrowLeft, Bot, Crown, Maximize2, Plus } from "lucide-react";
import { toast } from "sonner";
import { useShallow } from "zustand/react/shallow";
import { useStore } from "../store";
import type { JobSummary } from "../store";
import { startProjectCoordinator } from "../api/client";
import { useScope, inScope, newJobPath, scopedPath } from "../hooks/useScope";
import { useBoardJobs } from "../hooks/useBoardJobs";
import { useProjects } from "../hooks/useProjects";
import { StateBadge } from "./StateBadge";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { cn } from "../lib/utils";
import { timeAgo, formatDateTime } from "../lib/time";
import { pathBasename } from "../lib/paths";
import { lazyRetry } from "../lib/lazyRetry";
import { LIVE_STATES } from "../lib/jobStates";

const JobDetailScreen = lazyRetry(() =>
  import("./JobDetailScreen").then((module) => ({ default: module.JobDetailScreen })),
);

function isCoordinator(job: JobSummary): boolean {
  return job.role === "coordinator";
}

/** Coordinators first, then sessions that are live, then the rest by recency. */
function rank(job: JobSummary): number {
  if (isCoordinator(job)) return 0;
  return LIVE_STATES.has(job.state) ? 1 : 2;
}

/**
 * Agents: every session in scope, each opening its real job view (live chat,
 * TOC, diffs) in the right pane. This replaces Chats: a conversation is the
 * session itself, so nothing is handed off between a chat and a job.
 */
export function AgentsScreen() {
  const scope = useScope();
  const { jobId } = useParams<{ jobId?: string }>();
  const navigate = useNavigate();
  const { loading, error, retry } = useBoardJobs();
  const { data: projects } = useProjects();
  const [starting, setStarting] = useState(false);

  const jobs = useStore(useShallow((state) =>
    Object.values(state.jobs).filter((job) =>
      !job.archivedAt && !job.parentJobId && !job.observationOnly && inScope(job.repo, scope),
    ),
  ));
  const sessions = useMemo(
    () => [...jobs].sort((a, b) => rank(a) - rank(b) || Date.parse(b.updatedAt) - Date.parse(a.updatedAt)),
    [jobs],
  );
  const projectNames = useMemo(() => new Map((projects ?? []).map((p) => [p.id, p.name])), [projects]);
  const foreman = scope.projectId ? sessions.find(isCoordinator) : undefined;
  const base = scopedPath(scope.projectId, "agents");
  const sessionUrl = (id: string) => `${base}/${encodeURIComponent(id)}`;

  async function openForeman() {
    if (!scope.projectId) return;
    if (foreman) {
      navigate(sessionUrl(foreman.id));
      return;
    }
    setStarting(true);
    try {
      const { jobId } = await startProjectCoordinator(scope.projectId);
      navigate(sessionUrl(jobId));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error));
    } finally {
      setStarting(false);
    }
  }

  const title = scope.projectId ? `${scope.project?.name ?? "Project"} agents` : "Agents";

  return (
    // The floor keeps the session pane usable on short screens; the page
    // scrolls instead of squeezing the conversation to nothing.
    <div className="flex h-full min-h-[34rem] flex-col gap-4">
      <div className={cn("shrink-0 items-center justify-between gap-3", jobId ? "hidden md:flex" : "flex")}>
        <h1 className="truncate text-xl font-semibold">{title}</h1>
        <div className="flex items-center gap-2">
          {scope.projectId && (
            <Button size="sm" variant="secondary" onClick={() => void openForeman()} loading={starting}>
              <Crown size={14} /> {foreman ? "Open Foreman" : "Start Foreman"}
            </Button>
          )}
          <Button size="sm" onClick={() => navigate(newJobPath(scope))}>
            <Plus size={14} /> New session
          </Button>
        </div>
      </div>

      <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,1fr)] gap-4 md:grid-cols-[18rem_minmax(0,1fr)] xl:grid-cols-[20rem_minmax(0,1fr)]">
        <aside
          aria-label="Agent sessions"
          className={cn("min-h-0 flex-col gap-2 rounded-lg border border-border bg-card p-2", jobId ? "hidden md:flex" : "flex")}
        >
          {error && (
            <div role="alert" className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
              <AlertTriangle size={14} className="shrink-0 text-destructive" aria-hidden="true" />
              <span className="min-w-0 flex-1 text-foreground">Couldn't load sessions: {error}</span>
              <Button size="sm" variant="outline" onClick={retry}>Retry</Button>
            </div>
          )}
          <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
            {loading && sessions.length === 0 ? (
              <div className="flex justify-center py-10"><Spinner /></div>
            ) : sessions.length === 0 ? (
              !error &&
              <p className="px-3 py-4 text-sm text-muted-foreground">No agent sessions yet. Start one with New session.</p>
            ) : sessions.map((job) => (
              <Link
                key={job.id}
                to={sessionUrl(job.id)}
                aria-current={jobId === job.id ? "page" : undefined}
                className={cn(
                  "block w-full rounded-md px-3 py-2 text-left text-sm no-underline text-foreground",
                  jobId === job.id ? "bg-accent" : "hover:bg-accent/50",
                )}
              >
                <span className="flex items-center gap-1.5">
                  {isCoordinator(job)
                    ? <Crown size={13} className="shrink-0 text-amber-400" aria-label="Foreman" />
                    : <Bot size={13} className="shrink-0 text-muted-foreground" aria-hidden="true" />}
                  <span className="min-w-0 flex-1 truncate font-medium">{job.title || job.id}</span>
                  <StateBadge state={job.state} />
                </span>
                <span className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground">
                  {!scope.projectId && job.projectId && (
                    <span className="truncate">{projectNames.get(job.projectId) ?? "Project"}</span>
                  )}
                  <span className="truncate">{pathBasename(job.repo ?? "")}</span>
                  {job.profileName && job.profileName !== "Direct" && <span className="truncate">{job.profileName}</span>}
                  <time dateTime={job.updatedAt} title={formatDateTime(job.updatedAt)} className="ml-auto shrink-0">
                    {timeAgo(job.updatedAt)}
                  </time>
                </span>
              </Link>
            ))}
          </div>
        </aside>

        <section
          aria-label="Session"
          className={cn("min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card", jobId ? "flex" : "hidden md:flex")}
        >
          {jobId ? (
            <>
              <header className="flex shrink-0 items-center gap-3 border-b border-border px-4 py-2 text-sm">
                <Link to={base} className="inline-flex items-center gap-1 text-muted-foreground no-underline hover:text-foreground md:hidden">
                  <ArrowLeft size={14} /> All sessions
                </Link>
                <span className="flex-1" />
                <Link
                  to={`/jobs/${encodeURIComponent(jobId)}`}
                  className="inline-flex items-center gap-1.5 text-xs text-muted-foreground no-underline hover:text-foreground"
                >
                  <Maximize2 size={12} /> Open full page
                </Link>
              </header>
              <div className="min-h-0 flex-1 overflow-y-auto md:flex md:flex-col md:overflow-hidden">
                <Suspense fallback={<div className="flex justify-center py-20"><Spinner size="lg" /></div>}>
                  <JobDetailScreen key={jobId} embeddedJobId={jobId} />
                </Suspense>
              </div>
            </>
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-sm text-muted-foreground">
              <Bot size={28} aria-hidden="true" />
              <p>Select a session to talk to its agent.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
