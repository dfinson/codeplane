import { memo } from "react";
import { GitBranch, AlertTriangle, XCircle, ArrowDownCircle, FolderGit2, CheckCircle2, Coins, ShieldQuestion, GitPullRequest, Layers } from "lucide-react";
import { useStore, type JobSummary } from "../store";
import { selectPendingDecision } from "../store/selectors";
import { StateBadge, stateLabel } from "./StateBadge";
import { SdkBadge } from "./SdkBadge";
import { Tooltip } from "./ui/tooltip";
import { jobCostWithTokens } from "../lib/jobCost";
import { pathBasename } from "../lib/paths";
import { approvalQuestion, type ApprovalQuestion } from "../lib/policyAction";
import type { JobIdentity } from "../lib/jobIdentity";

function elapsed(createdAt: string): string {
  const ms = Date.now() - new Date(createdAt).getTime();
  if (Number.isNaN(ms)) return "";
  if (ms < 0) return "just now";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

function ResolutionBadge({ resolution }: { resolution: string }) {
  const styles: Record<string, string> = {
    unresolved: "bg-amber-500/15 text-amber-600 border-amber-500/30",
    conflict: "bg-orange-500/15 text-orange-600 border-orange-500/30",
    merged: "bg-green-500/15 text-green-600 border-green-500/30",
    pr_created: "bg-blue-500/15 text-blue-600 border-blue-500/30",
    discarded: "bg-muted text-muted-foreground border-border",
  };
  const labels: Record<string, string> = {
    unresolved: "Needs review",
    conflict: "Conflict",
    merged: "Merged",
    pr_created: "PR created",
    discarded: "Discarded",
  };
  const tips: Record<string, string> = {
    unresolved: "Changes need your review before merging",
    conflict: "Merge conflict detected — manual resolution required",
    merged: "Changes have been merged into the target branch",
    pr_created: "A pull request was created for these changes",
    discarded: "Changes were discarded and not applied",
  };
  return (
    <Tooltip content={tips[resolution] ?? `Resolution: ${resolution}`}>
      <span className={`inline-flex items-center rounded-full border px-1.5 py-0.5 text-xs font-medium ${styles[resolution] ?? styles.unresolved}`}>
        {resolution === "conflict" && <AlertTriangle size={10} className="mr-0.5" />}
        {labels[resolution] ?? resolution}
      </span>
    </Tooltip>
  );
}

/** PR number plus its check or review state, beside the elapsed time so the title keeps its width. */
function PrBadge({ job }: { job: JobSummary }) {
  if (!job.prState || !job.prUrl) return null;
  const number = job.prUrl.match(/\/pull\/(\d+)/)?.[1];
  const failing = job.prChecks === "failure";
  const changes = job.prReviewDecision === "CHANGES_REQUESTED";
  const tone = failing
    ? "bg-red-500/15 text-red-500 border-red-500/30"
    : changes ? "bg-amber-500/15 text-amber-600 border-amber-500/30"
    : job.prState === "MERGED" ? "bg-green-500/15 text-green-600 border-green-500/30"
    : "bg-blue-500/15 text-blue-500 border-blue-500/30";
  const detail = job.prState === "MERGED" ? "merged"
    : job.prState === "CLOSED" ? "closed"
    : failing ? "checks failing"
    : changes ? "changes requested"
    : job.prChecks === "success" ? "checks pass"
    : job.prChecks === "pending" ? "checks running" : null;
  return (
    <Tooltip content={`Pull request${number ? ` #${number}` : ""}${detail ? `, ${detail}` : ""}`}>
      <span className={`inline-flex items-center gap-0.5 rounded-full border px-1.5 py-0.5 text-xs font-medium ${tone}`}>
        <GitPullRequest size={10} />{number ? `#${number}` : "PR"}{detail ? ` ${detail}` : ""}
      </span>
    </Tooltip>
  );
}

export interface JobCardProps {
  job: JobSummary;
  onOpen: (jobId: string) => void;
  /** Owning Project, with the repository named only when the Project has several. */
  identity?: JobIdentity;
  /** The job's first pending decision from the inbox, used until the session's own events arrive. */
  decision?: ApprovalQuestion;
}

function DecisionQuestion({ question }: { question: ApprovalQuestion }) {
  if (!question.target) return <>{question.text}</>;
  const target = <code className="rounded bg-amber-500/10 px-1 font-mono text-[0.75rem] text-amber-300 break-all">{question.target}</code>;
  if (question.kind === "other") return <>Use the {target} tool?</>;
  return <>{question.verb} {target}?</>;
}

export const JobCard = memo(function JobCard({ job, onOpen, identity, decision }: JobCardProps) {
  const approval = useStore(selectPendingDecision(job.id));
  const pendingDecision = approval
    ? approvalQuestion(approval.description, approval.proposedAction, job.worktreePath)
    : decision;
  const decisionCount = Math.max(job.openDecisionCount ?? 0, pendingDecision ? 1 : 0);
  const moreDecisions = decisionCount - 1;
  const repoPath = job.repo ?? "";
  const { project: projectName, repo: repoName } = identity ?? { project: null, repo: pathBasename(repoPath) || repoPath || null };
  // A progress headline names the current step. Once the session stops it is
  // only the last step reached, so it would misdescribe a finished job.
  const isLive = job.state === "running" || job.state === "waiting_for_approval";
  const previewHeadline = isLive ? job.progressHeadline ?? null : null;
  const previewSummary = isLive ? job.progressSummary ?? "" : "";

  const isFailed = job.state === "failed";
  const costLabel = jobCostWithTokens(job);
  return (
    <button
      className="w-full shrink-0 text-left rounded-lg border border-border bg-background p-3 cursor-pointer transition-colors hover:border-primary/60 hover:bg-accent overflow-hidden"
      onClick={() => onOpen(job.id)}
      aria-label={`Job: ${job.title || job.id}, ${stateLabel(job.state)}`}
    >
      <div className="flex justify-between items-start gap-2 mb-1.5">
        {job.title ? (
          <span className="text-sm font-semibold text-primary flex-1 min-w-0 break-words line-clamp-2" title={job.title}>{job.title}</span>
        ) : (
          <span className="text-sm font-semibold text-primary flex-1 min-w-0 break-words line-clamp-2" title={job.id}>{job.id}</span>
        )}
        <div className="flex items-center gap-1 shrink-0 flex-wrap justify-end">
          {job.resolution && !(job.state === "review" && job.resolution === "unresolved") && <ResolutionBadge resolution={job.resolution} />}
          <StateBadge state={job.state} />
        </div>
      </div>

      <div className="flex items-center gap-1 mb-1 min-w-0">
        <FolderGit2 size={11} className="text-muted-foreground/85 shrink-0" />
        {projectName && (
          <span className="shrink-0 max-w-[60%] truncate text-xs font-medium text-foreground/90" title={`Project: ${projectName}`}>{projectName}</span>
        )}
        {projectName && repoName && <span className="text-xs text-muted-foreground/70" aria-hidden="true">/</span>}
        {repoName && (
          <span className="text-xs text-muted-foreground/90 font-mono truncate" title={`Repository: ${repoName}`}>{repoName}</span>
        )}
        {job.factory && (
          <span className="ml-auto max-w-[50%] truncate rounded border border-border px-1.5 text-xs text-muted-foreground"
            title={`${job.factory.sourceName} / ${job.factory.workflowName}: ${job.factory.phase ?? "Unknown phase"}`}>
            {job.factory.inferred && "Estimated: "}{job.factory.phase ?? "Unknown phase"}
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 mb-1">
        {job.branch && (
          <div className="flex items-center gap-1 min-w-0">
            <GitBranch size={12} className="text-muted-foreground shrink-0" />
            <span className="text-xs text-muted-foreground truncate" title={job.branch}>{job.branch}</span>
          </div>
        )}
        <SdkBadge sdk={job.sdk} size="sm" />
        {job.profileName && job.profileName !== "Direct" && (
          <Tooltip content={`Agent profile: ${job.profileName}`}>
            <span className="inline-flex items-center gap-0.5 rounded-full border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 text-[0.75rem] font-medium text-sky-400">
              <Layers size={9} />{job.profileName}
            </span>
          </Tooltip>
        )}
      </div>

      {previewHeadline ? (
        <div className="text-xs leading-snug text-foreground/85 mb-2">
          <p className="italic text-primary/70 line-clamp-1">{previewHeadline}</p>
          {previewSummary && (
            <p className="text-xs text-muted-foreground/90 mt-0.5 line-clamp-2">
              {previewSummary}
            </p>
          )}
        </div>
      ) : null}

      {decisionCount > 0 && (
        <div
          className="flex items-start gap-1.5 text-xs text-amber-500 mb-2 rounded bg-amber-500/10 border border-amber-500/30 px-2 py-1.5"
          title="Open to approve, reject or ask the agent a question"
        >
          <ShieldQuestion size={12} className="shrink-0 mt-0.5" />
          <span className="min-w-0">
            <span className="block font-medium line-clamp-2">
              {pendingDecision ? <DecisionQuestion question={pendingDecision} /> : "Needs your decision"}
            </span>
            {moreDecisions > 0 && (
              <span className="block text-amber-500/70">
                {moreDecisions === 1 ? "1 more decision waiting" : `${moreDecisions} more decisions waiting`}
              </span>
            )}
          </span>
        </div>
      )}

      {/* Model downgrade warning */}
      {job.modelDowngraded && (
        <div className="flex items-start gap-1.5 text-xs text-amber-600 mb-2 rounded bg-amber-500/10 border border-amber-500/30 px-2 py-1.5">
          <ArrowDownCircle size={12} className="shrink-0 mt-0.5" />
          <span>Model downgraded: requested <span className="font-medium">{job.requestedModel}</span> but received <span className="font-medium">{job.actualModel}</span></span>
        </div>
      )}

      {/* Failure reason */}
      {isFailed && job.failureReason && (
        <div className="flex items-start gap-1.5 text-xs text-red-500 mb-2 rounded bg-red-500/10 px-2 py-1.5">
          <XCircle size={12} className="shrink-0 mt-0.5" />
          <span className="line-clamp-2">{job.failureReason}</span>
        </div>
      )}

      {/* Success outcome */}
      {(job.state === "review" || job.state === "completed") && job.resolution && job.resolution !== "unresolved" && (
        <div className={`flex items-start gap-1.5 text-xs mb-2 rounded px-2 py-1.5 ${job.resolution === "conflict" ? "text-orange-600 bg-orange-500/10" : "text-green-600 bg-green-500/10"}`}>
          {job.resolution === "conflict"
            ? <AlertTriangle size={12} className="shrink-0 mt-0.5" />
            : <CheckCircle2 size={12} className="shrink-0 mt-0.5" />}
          <span>
            {job.resolution === "merged" && "Changes merged into base branch"}
            {job.resolution === "pr_created" && "Pull request created"}
            {job.resolution === "discarded" && "Changes discarded"}
            {job.resolution === "conflict" && "Merge conflict — needs manual resolution"}
          </span>
        </div>
      )}

      {/* Conflict file list */}
      {job.resolution === "conflict" && job.conflictFiles && job.conflictFiles.length > 0 && (
        <div className="text-xs text-orange-600 mb-2">
          <span className="font-medium">Conflicts in {job.conflictFiles.length} file{job.conflictFiles.length > 1 ? "s" : ""}:</span>
          <span className="ml-1">{job.conflictFiles.slice(0, 3).join(", ")}{job.conflictFiles.length > 3 ? "…" : ""}</span>
        </div>
      )}

      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span className="flex items-center gap-1.5 min-w-0"><Tooltip content="Time since the job was created"><span>{elapsed(job.createdAt)}</span></Tooltip><PrBadge job={job} /></span>
        {costLabel && (
          <Tooltip content="Estimated cost and tokens used">
            <span className="inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 bg-emerald-500/15 text-emerald-400 font-medium">
              <Coins size={10} />
              {costLabel}
            </span>
          </Tooltip>
        )}
      </div>

    </button>
  );
});
