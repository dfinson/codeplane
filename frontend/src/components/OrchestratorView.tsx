import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bot, Crown, ListChecks, MessageCircle, RotateCcw, Square } from "lucide-react";
import { toast } from "sonner";
import { useShallow } from "zustand/react/shallow";
import { useStore } from "../store";
import type { JobSummary } from "../store";
import { cancelJob, resumeJob } from "../api/client";
import { useJobHydration } from "../hooks/useJobHydration";
import { useInbox } from "../hooks/useInbox";
import { useOpenJob } from "../hooks/useOpenJob";
import { scopedPath } from "../hooks/useScope";
import { useProjects } from "../hooks/useProjects";
import { GLOBAL_PROJECT_ID, coordinatorPresence, isCoordinator } from "../lib/jobRole";
import { LIVE_STATES } from "../lib/jobStates";
import { timeAgo, formatDateTime } from "../lib/time";
import { cn } from "../lib/utils";
import { SessionChat } from "./SessionChat";
import { InboxRow } from "./InboxScreen";
import { PresenceBadge, StateBadge } from "./StateBadge";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { Tooltip } from "./ui/tooltip";

/**
 * The project orchestrator is a persistent conversation, not a job: no
 * resolution, review, diff or cost chrome. The conversation is the main
 * surface. Beside it, a rail shows what the orchestrator is coordinating:
 * what needs you across the project and the project's sessions.
 */
export function OrchestratorView({ jobId }: { jobId: string }) {
  const { loading, loadError } = useJobHydration(jobId);
  const job = useStore((s) => s.jobs[jobId]);
  const [pane, setPane] = useState<"chat" | "context">("chat");
  const [mobileProgressOpen, setMobileProgressOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const isGlobal = job?.projectId === GLOBAL_PROJECT_ID;
  // The app-level orchestrator spans every project, so its rail does too.
  const projectId = isGlobal ? null : job?.projectId ?? null;
  const { data: projects } = useProjects();
  const projectName = isGlobal ? "CodePlane" : projects?.find((p) => p.id === projectId)?.name;

  const { data: inbox } = useInbox(projectId);
  // The orchestrator's own decisions are already inline in its conversation.
  const needsYou = useMemo(
    () => (inbox ?? []).filter((item) => !(item.kind === "decision" && item.jobId === jobId)),
    [inbox, jobId],
  );
  const sessions = useStore(useShallow((s) =>
    Object.values(s.jobs).filter((j) =>
      (isGlobal || (!!projectId && j.projectId === projectId)) && !isCoordinator(j) && !j.archivedAt && !j.parentJobId && !j.observationOnly,
    ),
  ));
  const sortedSessions = useMemo(
    () => [...sessions].sort((a, b) =>
      Number(LIVE_STATES.has(b.state)) - Number(LIVE_STATES.has(a.state)) || Date.parse(b.updatedAt) - Date.parse(a.updatedAt)),
    [sessions],
  );

  if (!job) {
    return (
      <div className="flex flex-1 justify-center py-20">
        {loading ? <Spinner size="lg" /> : <p className="text-sm text-muted-foreground">{loadError ?? "This orchestrator no longer exists."}</p>}
      </div>
    );
  }

  const presence = coordinatorPresence(job.state);
  const live = presence === "working" || presence === "needs_you";

  async function act(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    try {
      await action();
      toast.success(done);
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  }

  const contextCount = needsYou.length;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex shrink-0 items-center gap-2.5 border-b border-border px-4 py-2">
        <Crown size={15} className="shrink-0 text-amber-400" aria-hidden="true" />
        <h2 className="min-w-0 truncate text-sm font-semibold" title={job.title || undefined}>{projectName ? `${projectName} orchestrator` : job.title || "Orchestrator"}</h2>
        <time className="hidden shrink-0 text-xs text-muted-foreground sm:inline" dateTime={job.updatedAt} title={formatDateTime(job.updatedAt)}>Active {timeAgo(job.updatedAt)}</time>
        <span className="flex-1" />
        <PresenceBadge state={job.state} />
        {live && (
          <Tooltip content="Stop the orchestrator. Its sessions keep running, and a message resumes it later.">
            <Button size="sm" variant="outline" loading={busy} onClick={() => void act(() => cancelJob(jobId), "Orchestrator stopped")}>
              <Square size={12} /> Stop
            </Button>
          </Tooltip>
        )}
        {(presence === "interrupted" || presence === "ended") && (
          <Tooltip content="Resume the orchestrator in the same session, with its history">
            <Button size="sm" loading={busy} onClick={() => void act(() => resumeJob(jobId), "Orchestrator resumed")}>
              <RotateCcw size={12} /> Resume
            </Button>
          </Tooltip>
        )}
      </header>

      {/* Below 2xl the rail would squeeze the chat and its Progress TOC, so the panes switch; the switch carries the attention count. */}
      <div role="tablist" aria-label="Orchestrator view" className="flex shrink-0 border-b border-border 2xl:hidden">
        {([["chat", "Conversation", MessageCircle], ["context", isGlobal ? "All projects" : "Project", ListChecks]] as const).map(([key, label, Icon]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={pane === key}
            onClick={() => setPane(key)}
            className={cn(
              "flex min-h-[44px] flex-1 items-center justify-center gap-1.5 text-sm",
              pane === key ? "border-b-2 border-primary font-medium text-foreground" : "text-muted-foreground",
            )}
          >
            <Icon size={14} aria-hidden="true" />{label}
            {key === "context" && contextCount > 0 && (
              <span className="rounded-full bg-amber-500/20 px-1.5 text-xs text-amber-400">{contextCount}</span>
            )}
          </button>
        ))}
      </div>

      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)] 2xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className={cn("min-h-0 min-w-0 md:h-full", pane === "chat" ? "block" : "hidden 2xl:block")}>
          <SessionChat
            jobId={jobId}
            sdk={job.sdk}
            interactive
            conversational
            jobState={job.state}
            pausable={job.state === "running"}
            prompt={job.prompt}
            promptTimestamp={job.createdAt}
            mobileProgressOpen={mobileProgressOpen}
            onMobileProgressOpenChange={setMobileProgressOpen}
            mobileHeightClass="h-[calc(100dvh-196px)]"
          />
        </div>
        <aside
          aria-label={isGlobal ? "All projects context" : "Project context"}
          className={cn("min-h-0 space-y-5 overflow-y-auto border-border p-3 2xl:border-l", pane === "context" ? "block" : "hidden 2xl:block")}
        >
          <section aria-label="Needs you" className="space-y-2">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              Needs you
              {contextCount > 0 && <span className="font-normal normal-case tracking-normal text-muted-foreground/90">{contextCount}</span>}
            </h3>
            {needsYou.length === 0
              ? <p className="text-xs text-muted-foreground">{isGlobal ? "Nothing needs you right now." : "Nothing in this project needs you right now."}</p>
              : needsYou.map((item) => <InboxRow key={item.id} item={item} showProject={false} />)}
            {projectId && needsYou.length > 0 && (
              <Link to={scopedPath(projectId, "inbox")} className="block text-xs text-muted-foreground hover:text-foreground">Open project inbox</Link>
            )}
          </section>
          <section aria-label={isGlobal ? "Sessions" : "Project sessions"} className="space-y-1">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{isGlobal ? "Sessions" : "Project sessions"}</h3>
            {sortedSessions.length === 0
              ? <p className="text-xs text-muted-foreground">{isGlobal ? "No sessions yet. Ask the orchestrator to start one in a project." : "No sessions in this project yet. Ask the orchestrator to start one."}</p>
              : sortedSessions.map((session) => <SessionRow key={session.id} job={session} />)}
          </section>
        </aside>
      </div>
    </div>
  );
}

function SessionRow({ job }: { job: JobSummary }) {
  const openJob = useOpenJob();
  return (
    <button
      type="button"
      onClick={() => openJob(job.id)}
      className="flex w-full min-h-[44px] flex-col gap-0.5 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent/50 md:min-h-0"
    >
      <span className="flex w-full items-center gap-1.5">
        <Bot size={12} className="shrink-0 text-muted-foreground" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate" title={job.title || job.id}>{job.title || job.id}</span>
        <StateBadge state={job.state} />
      </span>
      {job.progressHeadline && LIVE_STATES.has(job.state) && (
        <span className="truncate pl-[18px] text-xs text-muted-foreground">{job.progressHeadline}</span>
      )}
    </button>
  );
}
