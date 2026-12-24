import { useMemo, useState } from "react";
import { ShieldQuestion, GitPullRequest, Crown, AlertTriangle, RotateCcw, ExternalLink, Send } from "lucide-react";
import { toast } from "sonner";
import { useQueryClient } from "@tanstack/react-query";
import { useStore } from "../store";
import { resumeJob } from "../api/client";
import type { ApprovalRequest, InboxItem } from "../api/types";
import { useScope } from "../hooks/useScope";
import { useInbox } from "../hooks/useInbox";
import { INBOX_QUERY_KEY } from "../lib/queryKeys";
import { useOpenJob } from "../hooks/useOpenJob";
import { InlineApprovalCard } from "./CuratedFeed";
import { ProposedAction } from "./ProposedAction";
import { approvalTitle } from "../lib/policyAction";
import { hideAbsolutePaths } from "../lib/pathDisplay";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { timeAgo, formatDateTime } from "../lib/time";

type Group = "decisions" | "orchestrator" | "prs" | "deliveries" | "executions";

const GROUPS: { key: Group; label: string; icon: typeof ShieldQuestion; count: (n: number) => string }[] = [
  { key: "decisions", label: "Decisions", icon: ShieldQuestion, count: (n) => `${n} to answer` },
  { key: "orchestrator", label: "Orchestrator requests", icon: Crown, count: (n) => `${n} to answer` },
  { key: "prs", label: "Pull requests", icon: GitPullRequest, count: (n) => `${n} need you` },
  { key: "deliveries", label: "Tracker updates", icon: Send, count: (n) => `${n} pending` },
  { key: "executions", label: "Failed and interrupted", icon: AlertTriangle, count: (n) => `${n} ${n === 1 ? "job" : "jobs"}` },
];

function groupOf(item: InboxItem): Group {
  if (item.kind === "decision") return item.fromCoordinator ? "orchestrator" : "decisions";
  if (item.kind === "pr_attention" || item.kind === "checks_failed" || item.kind === "review_finding") return "prs";
  if (item.kind === "tracker_delivery") return "deliveries";
  return "executions";
}

/**
 * Inbox: everything that needs the user, from every session in scope, so no
 * session has to be opened to discover an outstanding decision. Rows keep the
 * project attention queue's style; decisions render the job view's own
 * approval card, so answering here and in the session is the same action.
 */
export function InboxScreen() {
  const scope = useScope();
  const { data: items, isLoading, error, refetch } = useInbox(scope.projectId);

  const grouped = useMemo(() => {
    const out = new Map<Group, InboxItem[]>();
    for (const item of [...(items ?? [])].sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt))) {
      const key = groupOf(item);
      out.set(key, [...(out.get(key) ?? []), item]);
    }
    return out;
  }, [items]);

  const title = scope.projectId ? `${scope.project?.name ?? "Project"} inbox` : "Inbox";

  return (
    <div className="max-w-4xl space-y-4">
      <h1 className="text-xl font-semibold">{title}</h1>
      <section className="space-y-4 rounded-lg border border-amber-500/30 bg-card p-4" aria-label="Needs your attention">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Needs your attention</h2>
          {items && <span className="text-xs text-muted-foreground">{items.length} {items.length === 1 ? "item" : "items"}, oldest first within each group</span>}
        </header>
        {isLoading && <div className="flex justify-center py-8"><Spinner /></div>}
        {error && (
          <div role="alert" className="flex items-center gap-3 text-sm text-destructive">
            <span className="flex-1">Inbox read failed: {error instanceof Error ? error.message : String(error)}</span>
            <Button size="sm" variant="outline" onClick={() => void refetch()}>Retry</Button>
          </div>
        )}
        {items && items.length === 0 && <p className="text-sm text-muted-foreground">Nothing needs you right now.</p>}
        {GROUPS.map(({ key, label, icon: Icon, count }) => {
          const group = grouped.get(key);
          if (!group?.length) return null;
          return (
            <div key={key} className="space-y-2">
              <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <Icon size={12} aria-hidden="true" />{label}
                <span className="ml-1 font-normal normal-case tracking-normal text-muted-foreground/90">{count(group.length)}</span>
              </h3>
              {group.map((item) => <InboxRow key={item.id} item={item} showProject={!scope.projectId} />)}
            </div>
          );
        })}
      </section>
    </div>
  );
}

// A gate's detail is its internal binding proposal; only the step's proposed
// action, when present, is meant for a person.
function gateProposedAction(detail: string | null | undefined): string | null {
  if (!detail) return null;
  try {
    const parsed: unknown = JSON.parse(detail);
    if (parsed && typeof parsed === "object" && "proposed_action" in parsed) {
      const action = (parsed as { proposed_action?: unknown }).proposed_action;
      return typeof action === "string" && action.trim() ? action : null;
    }
    return null;
  } catch {
    return detail;
  }
}

export function InboxRow({ item, showProject }: { item: InboxItem; showProject: boolean }) {
  const openJob = useOpenJob();
  const stored = useStore((state) => (item.decisionId ? state.approvals[item.decisionId] : undefined));
  const storedRoot = useStore((state) => (item.jobId ? state.jobs[item.jobId]?.worktreePath : null));
  const worktreeRoot = storedRoot ?? item.worktreePath ?? null;
  // Workflow gates need their declared outputs and exact attempt, which only the
  // session's gate controls collect, so they are never approved from the inbox.
  const workflowGate = item.decisionKind === "workflow_gate";
  const gateAction = useMemo(() => (workflowGate ? gateProposedAction(item.detail) : null), [workflowGate, item.detail]);
  // The inbox row carries the decision itself, so it can be answered here
  // without first loading the session that raised it.
  const approval = useMemo<ApprovalRequest | undefined>(
    () => workflowGate ? undefined : stored ?? (item.kind === "decision" && item.decisionId && item.jobId
      ? {
          id: item.decisionId,
          jobId: item.jobId,
          description: item.title,
          proposedAction: item.detail ?? null,
          requestedAt: item.createdAt,
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: true,
          notes: null,
          kind: item.decisionKind ?? null,
          question: item.decisionKind === "question" ? item.title : null,
          why: item.why ?? null,
          recommendation: item.recommendation ?? null,
          alternatives: item.alternatives ?? [],
          links: item.links ?? [],
          specNote: item.specNote ?? null,
          summary: item.summary ?? null,
          stopReason: item.stopReason ?? null,
        }
      : undefined),
    [workflowGate, stored, item],
  );
  const client = useQueryClient();
  const [resuming, setResuming] = useState(false);

  async function resume() {
    if (!item.jobId) return;
    setResuming(true);
    try {
      await resumeJob(item.jobId);
      toast.success("Session resumed");
      await client.invalidateQueries({ queryKey: INBOX_QUERY_KEY });
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setResuming(false);
    }
  }

  const resumable = item.kind === "interrupted" && item.resumable;
  const opensSession = !!item.jobId && !approval;
  const hasActions = resumable || !!item.prUrl || opensSession;
  const jobLabel = item.jobTitle || item.jobId;
  const headingNamesJob = !!jobLabel && item.kind !== "decision" && item.title.includes(jobLabel);

  return (
    <article className="space-y-2 rounded-md border border-border p-3 text-sm">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-1 sm:flex-1">
          <h4 className="font-medium">{item.kind === "decision" ? approvalTitle(item.title, item.detail, worktreeRoot) : hideAbsolutePaths(item.title, worktreeRoot)}</h4>
          <p className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
            {showProject && item.projectName && (
              <span className="rounded border border-border bg-muted/50 px-1 text-[0.75rem] text-foreground/80">{item.projectName}</span>
            )}
            {item.fromCoordinator && item.kind !== "decision" && (
              <span title="This is the project's orchestrator session." className="inline-flex items-center gap-0.5 rounded border border-border bg-muted/50 px-1 text-[0.75rem] text-foreground/80">
                <Crown size={10} aria-hidden="true" />Orchestrator
              </span>
            )}
            {item.jobId && !headingNamesJob ? (
              <button type="button" onClick={() => openJob(item.jobId!)} className="text-left underline-offset-2 hover:text-foreground hover:underline">
                {jobLabel}
              </button>
            ) : null}
            <time dateTime={item.createdAt} title={formatDateTime(item.createdAt)}>{timeAgo(item.createdAt)}</time>
          </p>
          {workflowGate
            ? gateAction && <p className="text-xs text-muted-foreground/90">{hideAbsolutePaths(gateAction, worktreeRoot)}</p>
            : item.detail && !approval && (item.kind === "decision"
            ? <div className="mt-1"><ProposedAction text={item.detail} jobId={item.jobId} worktreeRoot={worktreeRoot} stopReason={item.stopReason} /></div>
            : <p className="text-xs text-muted-foreground/90">{hideAbsolutePaths(item.detail, worktreeRoot)}</p>)}
          {item.why && <p className="text-xs"><span className="text-muted-foreground">Why: </span>{hideAbsolutePaths(item.why, worktreeRoot)}</p>}
          {item.recommendation && <p className="text-xs"><span className="text-muted-foreground">Recommended: </span>{hideAbsolutePaths(item.recommendation, worktreeRoot)}</p>}
          {workflowGate && <p className="text-xs text-muted-foreground">Workflow gate: open the session to fill in its outputs and decide.</p>}
        </div>
        {hasActions && (
        <div className="flex flex-wrap gap-2 sm:shrink-0">
          {resumable && (
            <Button size="sm" onClick={() => void resume()} loading={resuming} className="min-h-[44px] sm:min-h-0">
              <RotateCcw size={12} /> Resume
            </Button>
          )}
          {item.prUrl && (
            <Button asChild size="sm" variant="outline" className="min-h-[44px] sm:min-h-0">
              <a href={item.prUrl} target="_blank" rel="noreferrer"><ExternalLink size={12} /> Pull request</a>
            </Button>
          )}
          {opensSession && (
            <Button size="sm" variant="outline" className="min-h-[44px] sm:min-h-0" onClick={() => openJob(item.jobId!)}>
              Open session
            </Button>
          )}
        </div>
        )}
      </div>
      {approval && <InlineApprovalCard approval={approval} showTitle={false} onOpenSession={() => openJob(approval.jobId)} />}
    </article>
  );
}
