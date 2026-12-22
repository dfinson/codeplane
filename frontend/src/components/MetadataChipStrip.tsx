import { useState, useRef, useEffect, useCallback, forwardRef } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { ExternalLink, AlertTriangle, ArrowDownCircle, Loader2, Coins, FolderGit2 } from "lucide-react";
import type { JobSummary } from "../store";
import { Tooltip } from "./ui/tooltip";
import { cn, isActiveSetupStep, setupStepLabel } from "../lib/utils";
import { pathBasename } from "../lib/paths";
import { jobCostLabel, jobCostWithTokens } from "../lib/jobCost";
import { timeAgo, formatDateTime } from "../lib/time";

interface MetadataChipStripProps {
  job: JobSummary;
  hasMergeConflict: boolean;
  className?: string;
  onCostClick?: () => void;
}

const Chip = forwardRef<HTMLSpanElement, React.HTMLAttributes<HTMLSpanElement>>(
  function Chip({ children, className, ...props }, ref) {
    return (
      <span ref={ref} {...props} className={cn("inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium bg-muted text-muted-foreground whitespace-nowrap", className)}>
        {children}
      </span>
    );
  },
);

function CostChip({ job, onCostClick }: { job: JobSummary; onCostClick?: () => void }) {
  const [showTooltip, setShowTooltip] = useState(false);
  const chipRef = useRef<HTMLButtonElement>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ top: 0, left: 0 });

  const close = useCallback(() => setShowTooltip(false), []);

  // Position tooltip below chip when shown
  useEffect(() => {
    if (!showTooltip || !chipRef.current) return;
    const rect = chipRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 4, left: rect.left });
  }, [showTooltip]);

  useEffect(() => {
    if (!showTooltip) return;
    const handler = (e: MouseEvent | TouchEvent) => {
      if (
        chipRef.current?.contains(e.target as Node) ||
        tooltipRef.current?.contains(e.target as Node)
      ) return;
      close();
    };
    document.addEventListener("mousedown", handler);
    document.addEventListener("touchstart", handler);
    return () => {
      document.removeEventListener("mousedown", handler);
      document.removeEventListener("touchstart", handler);
    };
  }, [showTooltip, close]);

  const label = jobCostWithTokens(job);
  const cost = jobCostLabel(job);

  return (
    <span
      className="inline-flex"
      onMouseEnter={() => setShowTooltip(true)}
      onMouseLeave={() => setShowTooltip(false)}
    >
      <button
        ref={chipRef}
        type="button"
        className={cn(
          "inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium whitespace-nowrap",
          "bg-emerald-500/15 text-emerald-400",
          onCostClick && "cursor-pointer hover:bg-emerald-500/25 transition-colors",
        )}
        onClick={onCostClick}
        aria-label="View cost breakdown"
      >
        <Coins size={10} />
        {label}
      </button>
      {showTooltip && createPortal(
        <div
          ref={tooltipRef}
          role="tooltip"
          style={{ position: "fixed", top: pos.top, left: pos.left }}
          className="z-50 w-52 rounded-lg border border-border bg-popover p-2.5 shadow-lg text-[0.75rem] text-popover-foreground"
          onMouseEnter={() => setShowTooltip(true)}
          onMouseLeave={() => setShowTooltip(false)}
        >
          <div className="space-y-1">
            {cost && (
              <div className="flex justify-between gap-2">
                <span className="text-muted-foreground">Cost</span>
                <span className="font-medium">{cost}</span>
              </div>
            )}
            {job.inputTokens != null && job.inputTokens > 0 && (
              <div className="flex justify-between">
                <span className="text-muted-foreground">Input tokens</span>
                <span>{formatTokens(job.inputTokens)}</span>
              </div>
            )}
            {job.totalTokens != null && job.inputTokens != null && job.outputTokens != null && (job.totalTokens - job.inputTokens - job.outputTokens) > 0 && (
              <div className="flex justify-between">
                <span className="text-muted-foreground">Cache read <Tooltip content="Tokens served from prompt cache — reused context billed at a reduced rate"><span className="cursor-help">ⓘ</span></Tooltip></span>
                <span>{formatTokens(job.totalTokens - job.inputTokens - job.outputTokens)}</span>
              </div>
            )}
            {job.outputTokens != null && job.outputTokens > 0 && (
              <div className="flex justify-between">
                <span className="text-muted-foreground">Output tokens</span>
                <span>{formatTokens(job.outputTokens)}</span>
              </div>
            )}
            {job.totalTokens != null && job.totalTokens > 0 && (
              <div className="flex justify-between border-t border-border pt-1 mt-1">
                <span className="text-muted-foreground">Total tokens</span>
                <span className="font-medium">{formatTokens(job.totalTokens)}</span>
              </div>
            )}
          </div>
          {onCostClick && (
            <p className="mt-1 text-[0.6875rem] text-primary/70">Click for full breakdown →</p>
          )}
        </div>,
        document.body,
      )}
    </span>
  );
}

export function MetadataChipStrip({ job, hasMergeConflict, className, onCostClick }: MetadataChipStripProps) {
  const isPreparing = job.state === "preparing";
  const repoName = pathBasename(job.repo) || job.repo || "External observation";
  const navigate = useNavigate();

  return (
    <div className={cn("flex items-center gap-1.5 overflow-x-auto scrollbar-none", className)}>
      <Tooltip content={job.repo ? `Repository: ${job.repo}` : "Not tied to a local repository"}>
        <Chip
          className={job.repo && !job.observationOnly ? "cursor-pointer hover:bg-muted/80" : undefined}
          onClick={job.repo && !job.observationOnly ? (e: React.MouseEvent) => {
            e.stopPropagation();
            if (job.repo) navigate(`/projects/${encodeURIComponent(job.repo)}`);
          } : undefined}
        ><FolderGit2 size={10} />{repoName}</Chip>
      </Tooltip>
      {job.branch && !job.observationOnly && (
        <Tooltip content={`Working branch ${job.branch}, merges into ${job.baseRef}`}>
          <Chip>{job.branch} → {job.baseRef}</Chip>
        </Tooltip>
      )}
      {job.model && (
        <Tooltip content="Model the agent is using">
          <Chip>{job.model}</Chip>
        </Tooltip>
      )}
      <Tooltip content={`Created ${formatDateTime(job.createdAt)}`}>
        <Chip>{timeAgo(job.createdAt)}</Chip>
      </Tooltip>
      {job.prUrl && (
        <Tooltip content="Open the pull request on GitHub">
          <a href={job.prUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[0.75rem] font-medium bg-muted text-primary hover:underline whitespace-nowrap">
            <ExternalLink size={10} /> PR
          </a>
        </Tooltip>
      )}
      {/* Cost / token chip */}
      {jobCostWithTokens(job) != null && (
        <CostChip job={job} onCostClick={onCostClick} />
      )}
      {/* Status chips */}
      {job.modelDowngraded && (
        <Tooltip content={`Requested ${job.requestedModel ?? "model"} but received ${job.actualModel ?? "a different model"}`}>
          <Chip className="bg-amber-500/15 text-amber-500">
            <ArrowDownCircle size={10} /> Downgraded
          </Chip>
        </Tooltip>
      )}
      {hasMergeConflict && (
        <Tooltip content="Agent's changes conflict with the target branch — manual resolution needed">
          <Chip className="bg-amber-500/15 text-amber-500">
            <AlertTriangle size={10} /> Conflict
          </Chip>
        </Tooltip>
      )}
      {(isPreparing || isActiveSetupStep(job.setupStep)) && (
        <Chip className="bg-violet-500/15 text-violet-400">
          <Loader2 size={10} className="animate-spin" />
          {setupStepLabel(job.setupStep)}
        </Chip>
      )}
    </div>
  );
}

function formatTokens(tokens: number): string {
  return tokens.toLocaleString();
}
