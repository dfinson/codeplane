import { Suspense, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AlertTriangle, ArrowLeft, Crown, MessageCircle, Plus } from "lucide-react";
import { toast } from "sonner";
import { useShallow } from "zustand/react/shallow";
import { useStore } from "../store";
import type { JobSummary } from "../store";
import { startGlobalOrchestrator, startProjectCoordinator } from "../api/client";
import { useScope, scopedPath } from "../hooks/useScope";
import { useBoardJobs } from "../hooks/useBoardJobs";
import { useProjects } from "../hooks/useProjects";
import { GLOBAL_PROJECT_ID, isCoordinator, orchestratorPath } from "../lib/jobRole";
import { LIVE_STATES } from "../lib/jobStates";
import { lazyRetry } from "../lib/lazyRetry";
import { timeAgo, formatDateTime } from "../lib/time";
import { cn } from "../lib/utils";
import { PresenceBadge } from "./StateBadge";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";

const OrchestratorView = lazyRetry(() =>
  import("./OrchestratorView").then((module) => ({ default: module.OrchestratorView })),
);

/** The app-level conversation first, then live ones, then the rest by recency. */
function rank(job: JobSummary): number {
  if (job.projectId === GLOBAL_PROJECT_ID) return 0;
  return LIVE_STATES.has(job.state) ? 1 : 2;
}

/**
 * Chat: the orchestrator conversations in scope. Globally that is the
 * CodePlane orchestrator plus every project's; in a project, its own. The
 * list sits on the left and the thread on the right; phones show one at a time.
 */
export function ChatScreen() {
  const scope = useScope();
  const { jobId } = useParams<{ jobId?: string }>();
  const navigate = useNavigate();
  const { loading, error, retry } = useBoardJobs();
  const { data: projects } = useProjects();
  const [starting, setStarting] = useState(false);

  const chats = useStore(useShallow((state) =>
    Object.values(state.jobs).filter((job) =>
      isCoordinator(job) && !job.archivedAt && (!scope.projectId || job.projectId === scope.projectId),
    ),
  ));
  const sorted = useMemo(
    () => [...chats].sort((a, b) => rank(a) - rank(b) || Date.parse(b.updatedAt) - Date.parse(a.updatedAt)),
    [chats],
  );
  const projectNames = useMemo(() => new Map((projects ?? []).map((p) => [p.id, p.name])), [projects]);
  const ownProjectId = scope.projectId ?? GLOBAL_PROJECT_ID;
  const hasOwn = chats.some((job) => job.projectId === ownProjectId);
  const base = scopedPath(scope.projectId, "chat");
  const ownLabel = scope.projectId ? `${scope.project?.name ?? "Project"} orchestrator` : "CodePlane orchestrator";

  async function start() {
    setStarting(true);
    try {
      const { jobId: started } = scope.projectId
        ? await startProjectCoordinator(scope.projectId)
        : await startGlobalOrchestrator();
      navigate(orchestratorPath({ id: started, projectId: ownProjectId }));
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setStarting(false);
    }
  }

  const startButton = (
    <Button size="sm" onClick={() => void start()} loading={starting}>
      <Plus size={14} /> {scope.projectId ? "Start project chat" : "Start chat"}
    </Button>
  );

  return (
    <div className="flex h-full min-h-[34rem] flex-col gap-4">
      <div className={cn("shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-2", jobId ? "hidden md:flex" : "flex")}>
        <h1 className="w-full truncate text-xl font-semibold sm:w-auto sm:min-w-0 sm:flex-1">
          {scope.projectId ? `${scope.project?.name ?? "Project"} chat` : "Chat"}
        </h1>
        {!hasOwn && startButton}
      </div>

      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)] grid-rows-[minmax(0,1fr)] gap-4 md:grid-cols-[18rem_minmax(0,1fr)] xl:grid-cols-[20rem_minmax(0,1fr)]">
        <aside
          aria-label="Conversations"
          className={cn("min-h-0 min-w-0 flex-col gap-2 rounded-lg border border-border bg-card p-2", jobId ? "hidden md:flex" : "flex")}
        >
          {error && (
            <div role="alert" className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
              <AlertTriangle size={14} className="shrink-0 text-destructive" aria-hidden="true" />
              <span className="min-w-0 flex-1 text-foreground">Couldn't load conversations: {error}</span>
              <Button size="sm" variant="outline" onClick={retry}>Retry</Button>
            </div>
          )}
          <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
            {loading && sorted.length === 0 ? (
              <div className="flex justify-center py-10"><Spinner /></div>
            ) : sorted.length === 0 ? (
              !error && <p className="px-3 py-4 text-sm text-muted-foreground">No conversations yet.</p>
            ) : sorted.map((job) => {
              const isGlobal = job.projectId === GLOBAL_PROJECT_ID;
              const name = isGlobal ? "CodePlane orchestrator" : `${projectNames.get(job.projectId ?? "") ?? "Project"} orchestrator`;
              return (
                <Link
                  key={job.id}
                  to={orchestratorPath(job)}
                  aria-current={jobId === job.id ? "page" : undefined}
                  className={cn(
                    "block w-full rounded-md px-3 py-2 text-left text-sm no-underline text-foreground",
                    jobId === job.id ? "bg-accent" : "hover:bg-accent/50",
                  )}
                >
                  <span className="flex items-center gap-1.5">
                    <Crown size={13} className={cn("shrink-0", isGlobal ? "text-primary" : "text-amber-400")} aria-hidden="true" />
                    <span className="min-w-0 flex-1 truncate font-medium">{name}</span>
                    <PresenceBadge state={job.state} />
                  </span>
                  <span className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground">
                    <span className="truncate">{isGlobal ? "All projects and settings" : "This project"}</span>
                    <time dateTime={job.updatedAt} title={formatDateTime(job.updatedAt)} className="ml-auto shrink-0">
                      {timeAgo(job.updatedAt)}
                    </time>
                  </span>
                </Link>
              );
            })}
          </div>
        </aside>

        <section
          aria-label="Conversation"
          className={cn("min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card", jobId ? "flex" : "hidden md:flex")}
        >
          {jobId ? (
            <>
              <header className="flex shrink-0 items-center border-b border-border px-4 py-2 text-sm md:hidden">
                <Link to={base} className="inline-flex items-center gap-1 text-muted-foreground no-underline hover:text-foreground">
                  <ArrowLeft size={14} /> All conversations
                </Link>
              </header>
              <div className="min-h-0 flex-1 overflow-y-auto md:flex md:flex-col md:overflow-hidden">
                <Suspense fallback={<div className="flex justify-center py-20"><Spinner size="lg" /></div>}>
                  <OrchestratorView key={jobId} jobId={jobId} />
                </Suspense>
              </div>
            </>
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-sm text-muted-foreground">
              <MessageCircle size={28} aria-hidden="true" />
              {hasOwn ? (
                <p>Select a conversation.</p>
              ) : (
                <>
                  <p>
                    {scope.projectId
                      ? `Talk to the ${ownLabel}. It plans and delegates this project's work.`
                      : "Talk to the CodePlane orchestrator. It can read every project and setting and delegate work into projects."}
                  </p>
                  {startButton}
                </>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
