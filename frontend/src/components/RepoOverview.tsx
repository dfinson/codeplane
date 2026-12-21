import { useEffect, useMemo, useState } from "react";
import { sumKnown } from "../lib/currency";
import { costLabel } from "../lib/jobCost";
import { useParams, Link, Navigate, useOutletContext } from "react-router-dom";
import type { RepoLayoutOutletContext } from "./RepoLayout";
import {
  Activity, DollarSign,
  Briefcase,
} from "lucide-react";
import { toast } from "sonner";
import { fetchRepoSummary, fetchProject } from "../api/client";
import type { RepoSummaryResponse } from "../api/types";
import type { ProjectResponse } from "../api/types";
import { Spinner } from "./ui/spinner";
import { JobLineage, type LineageJob } from "./JobLineage";
import { cn } from "../lib/utils";
import { pathBasename } from "../lib/paths";
import { timeAgo, formatDateTime } from "../lib/time";

function StatBadge({ icon: Icon, label, value, className }: {
  icon: React.ComponentType<{ size?: string | number; className?: string }>;
  label: string;
  value: string | number;
  className?: string;
}) {
  return (
    <div className={cn("flex items-center gap-1.5 text-xs text-muted-foreground", className)}>
      <Icon size={12} className="shrink-0" />
      <span>{label}:</span>
      <span className="font-medium text-foreground">{value}</span>
    </div>
  );
}

function stateColor(state: string): string {
  switch (state) {
    case "running":
    case "preparing":
      return "text-blue-400";
    case "completed":
      return "text-green-400";
    case "failed":
    case "error":
      return "text-red-400";
    case "paused":
      return "text-yellow-400";
    default:
      return "text-muted-foreground";
  }
}

function formatCost(usd: number): string {
  if (usd === 0) return "$0.00";
  if (usd < 0.01) return "<$0.01";
  return `$${usd.toFixed(2)}`;
}

/** Stable Project overview aggregated across every member repository. */
export function RepoOverview() {
  const { projectId } = useParams<{ projectId: string }>();
  const layoutContext = useOutletContext<RepoLayoutOutletContext | null>();

  const [loading, setLoading] = useState(true);
  const [summary, setSummary] = useState<RepoSummaryResponse | null>(null);
  const [project, setProject] = useState<ProjectResponse | null>(null);
  const [error, setError] = useState(false);
  const [notFound, setNotFound] = useState(false);
  const [failedRepoCount, setFailedRepoCount] = useState(0);
  const lineageJobs = useMemo<LineageJob[]>(
    () => summary?.recentJobs.map((job) => ({ id: job.id, title: job.title, parentJobId: job.parentJobId })) ?? [],
    [summary],
  );

  useEffect(() => {
    if (!projectId) return;
    let ignore = false;
    setLoading(true);
    setError(false);
    setNotFound(false);
    fetchProject(projectId)
      .then((proj) => {
        if (ignore) return;
        setProject(proj);
        if (proj.repoPaths.length === 0) {
          setSummary(null);
          setFailedRepoCount(0);
          setLoading(false);
          return;
        }
        return Promise.allSettled(proj.repoPaths.map((repoPath) => fetchRepoSummary(repoPath)))
          .then((results) => {
            if (ignore) return;
            const summaries = results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
            const failures = results.length - summaries.length;
            setFailedRepoCount(failures);
            if (summaries.length === 0) {
              setError(true);
              toast.error("Failed to load repository summaries");
              return;
            }
            setSummary({
              path: proj.id,
              originUrl: null,
              baseBranch: null,
              currentBranch: null,
              platform: null,
              recentJobs: summaries
                .flatMap((item) => item.recentJobs)
                .sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime())
                .slice(0, 10),
              activeJobCount: summaries.reduce((total, item) => total + item.activeJobCount, 0),
              cost: {
                totalCostUsd: sumKnown(summaries.map(item => item.cost.totalCostUsd)),
                totalJobs: summaries.reduce((total, item) => total + item.cost.totalJobs, 0),
                totalTokens: summaries.reduce((total, item) => total + item.cost.totalTokens, 0),
                costUsage: summaries.flatMap((item) => item.cost.costUsage ?? []),
              },
            });
            if (failures > 0) toast.error(`${failures} repository summaries could not be loaded`);
          })
          .finally(() => { if (!ignore) setLoading(false); });
      })
      .catch((err: unknown) => {
        if (ignore) return;
        const status = (err as { status?: number } | null)?.status;
        if (status === 404) {
          setNotFound(true);
        } else {
          setError(true);
          toast.error("Failed to load Project");
        }
        setLoading(false);
      });
    return () => { ignore = true; };
  }, [projectId]);

  if (notFound) {
    return <Navigate to="/projects" replace />;
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !project) {
    return (
      <div className="flex items-center justify-center h-64 text-muted-foreground">
        <p>{error ? "Failed to load Project" : "Project not found"}</p>
      </div>
    );
  }

  const projectUrl = `/projects/id/${encodeURIComponent(project.id)}`;
  const layoutRepo = layoutContext?.tabRepoPath;
  const linkRepo = layoutRepo && project.repoPaths.includes(layoutRepo) ? layoutRepo : project.repoPaths[0];
  const jobsUrl = linkRepo ? `${projectUrl}/repos/${encodeURIComponent(linkRepo)}/jobs` : `${projectUrl}/board`;
  const costUrl = linkRepo ? `${projectUrl}/repos/${encodeURIComponent(linkRepo)}/cost` : `${projectUrl}/settings`;
  const knownCost = summary?.cost.totalCostUsd;
  const costText = summary
    ? costLabel(knownCost == null ? null : formatCost(knownCost), summary.cost.costUsage, { allRoles: true })
    : null;

  return (
    <div className="space-y-5">
      <div className="space-y-1">
        {summary && (
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            {summary.activeJobCount > 0 && (
              <span className="flex items-center gap-1 text-blue-400">
                <Activity size={12} />
                {summary.activeJobCount} active
              </span>
            )}
            {failedRepoCount > 0 && (
              <Link to={`${projectUrl}/settings`} className="text-amber-500 hover:underline">
                {failedRepoCount} unavailable
              </Link>
            )}
          </div>
        )}
        <div className="flex flex-wrap gap-1.5">
          {project.repoPaths.map((path) => (
            <span key={path} className="rounded-full bg-muted px-2 py-0.5 text-xs font-mono">{pathBasename(path) || path}</span>
          ))}
        </div>
      </div>

      {!summary ? (
        <div className="rounded-lg border border-border bg-card p-8 text-center text-sm text-muted-foreground">
          <p>This project has no repositories. Add one in Project settings.</p>
          <Link
            to={`${projectUrl}/settings`}
            className="mt-3 inline-flex text-xs text-primary hover:underline"
          >
            Open Project settings
          </Link>
        </div>
      ) : (
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">

        {/* Recent Jobs */}
        <div className="rounded-lg border border-border bg-card p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-sm font-semibold flex items-center gap-2">
              <Briefcase size={14} className="text-muted-foreground" />
              Recent Jobs
            </span>
            <Link
              to={jobsUrl}
              className="text-xs text-muted-foreground hover:text-foreground transition-colors"
            >
              View all →
            </Link>
          </div>
          {summary.recentJobs.length === 0 ? (
            <div className="py-3 text-center text-xs text-muted-foreground">
              <p>No jobs yet</p>
              <Link to={`${projectUrl}/board`} className="mt-1 inline-flex text-primary hover:underline">
                Plan work on the Board
              </Link>
            </div>
          ) : (
            <div className="space-y-1">
              {summary.recentJobs.map((job) => (
                <Link
                  key={job.id}
                  to={`/jobs/${job.id}`}
                  className="flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-accent transition-colors group"
                >
                  <span className={cn("w-1.5 h-1.5 rounded-full shrink-0", {
                    "bg-blue-400": job.state === "running" || job.state === "preparing",
                    "bg-green-400": job.state === "completed",
                    "bg-red-400": job.state === "failed" || job.state === "error",
                    "bg-yellow-400": job.state === "paused",
                    "bg-muted-foreground": !["running", "preparing", "completed", "failed", "error", "paused"].includes(job.state),
                  })} />
                  <span className="flex-1 min-w-0 text-xs text-foreground/90">
                    <span className="block truncate">{job.title || job.id.slice(0, 8)}</span>
                    <JobLineage jobId={job.id} parentJobId={job.parentJobId} related={lineageJobs} />
                  </span>
                  <span className={cn("text-xs", stateColor(job.state))}>
                    {job.state}
                  </span>
                  {(() => {
                    const label = costLabel(job.totalCostUsd != null && job.totalCostUsd > 0 ? formatCost(job.totalCostUsd) : null, job.costUsage);
                    return label ? <span className="text-xs text-muted-foreground">{label}</span> : null;
                  })()}
                  <time dateTime={job.createdAt} title={formatDateTime(job.createdAt)} className="text-xs text-muted-foreground">
                    {timeAgo(job.createdAt)}
                  </time>
                </Link>
              ))}
            </div>
          )}
        </div>

        {/* Cost */}
        <div className="rounded-lg border border-border bg-card p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-sm font-semibold flex items-center gap-2">
              <DollarSign size={14} className="text-muted-foreground" />
              Cost (7d)
            </span>
            <span className="text-xs text-muted-foreground">
              {failedRepoCount > 0
                ? `${project.repoPaths.length - failedRepoCount} of ${project.repoPaths.length} repositories`
                : "All repositories"}
            </span>
          </div>
          <div className="space-y-2">
            {costText == null ? (
              <p className="text-sm text-muted-foreground">
                {summary.cost.totalJobs === 0 ? "No jobs in the last 7 days" : "No verified cost reported for these jobs"}
              </p>
            ) : (
              <div className="text-2xl font-bold text-foreground">{costText}</div>
            )}
            <div className="flex items-center gap-4">
              <StatBadge icon={Briefcase} label="Jobs" value={summary.cost.totalJobs} />
              <StatBadge icon={Activity} label="Tokens" value={summary.cost.totalTokens.toLocaleString()} />
            </div>
            <Link to={costUrl} className="inline-flex text-xs text-muted-foreground hover:text-foreground transition-colors">
              {linkRepo && project.repoPaths.length > 1 ? `View ${pathBasename(linkRepo)} cost →` : "View cost →"}
            </Link>
          </div>
        </div>

      </div>
      )}
    </div>
  );
}
