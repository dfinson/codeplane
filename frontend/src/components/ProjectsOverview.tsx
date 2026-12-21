import { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { useNavigate, useOutletContext } from "react-router-dom";
import { FolderGit2, PlayCircle, Clock, AlertTriangle, Plus, RotateCw } from "lucide-react";
import { toast } from "sonner";
import { fetchProjectsSummary } from "../api/client";
import type { ProjectSummaryResponse } from "../api/types";
import { Spinner } from "./ui/spinner";
import { Button } from "./ui/button";
import { pathBasename } from "../lib/paths";
import { matchesNameFilter } from "../lib/nameFilter";
import { cn } from "../lib/utils";
import { CreateProjectDialog } from "./CreateProjectDialog";
import type { RepoLayoutOutletContext } from "./RepoLayout";
import { Input } from "./ui/input";
import { formatDateTime, timeAgo } from "../lib/time";

function projectDisplayName(project: ProjectSummaryResponse): string {
  return project.name || pathBasename(project.repoPaths[0] ?? "") || project.id;
}

function ProjectCard({ project, onOpen }: { project: ProjectSummaryResponse; onOpen: () => void }) {
  const hasJobs = project.activeJobCount > 0 || project.awaitingInputCount > 0 || project.failedCount > 0;
  const displayName = projectDisplayName(project);
  return (
    <article className="text-left rounded-lg border border-border bg-card p-4 space-y-3 hover:bg-accent/50 transition-colors">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={onOpen}
          aria-label={`Open ${displayName}`}
          className="min-w-0 text-sm font-semibold flex items-center gap-2 truncate hover:text-primary transition-colors"
        >
          <FolderGit2 size={14} className="text-muted-foreground shrink-0" />
          <span className="truncate">{displayName}</span>
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
        <span className="flex items-center gap-1">
          <PlayCircle size={12} className="text-blue-400" />
          <span>{project.activeJobCount} active</span>
        </span>
        <span className="flex items-center gap-1">
          <Clock size={12} className="text-yellow-400" />
          <span>{project.awaitingInputCount} awaiting review or input</span>
        </span>
        <span className="flex items-center gap-1">
          <AlertTriangle size={12} className="text-red-400" />
          <span>{project.failedCount} failed</span>
        </span>
      </div>

      {!hasJobs && !project.lastActivityAt ? (
        <p className="text-xs text-muted-foreground">No jobs yet</p>
      ) : project.lastActivityAt ? (
        <p className="text-xs text-muted-foreground">
          Last activity{" "}
          <time dateTime={project.lastActivityAt} title={formatDateTime(project.lastActivityAt)}>
            {timeAgo(project.lastActivityAt)}
          </time>
        </p>
      ) : null}
    </article>
  );
}

export function ProjectsOverview() {
  const navigate = useNavigate();
  const layoutContext = useOutletContext<RepoLayoutOutletContext | null>();
  const [loading, setLoading] = useState(true);
  const [projects, setProjects] = useState<ProjectSummaryResponse[]>([]);
  const [filterQuery, setFilterQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "respond" | "failed">("all");
  const [createOpen, setCreateOpen] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const requestId = useRef(0);

  const attentionSummary = useMemo(() => projects.reduce(
    (summary, project) => ({
      active: summary.active + project.activeJobCount,
      respond: summary.respond + project.awaitingInputCount,
      failed: summary.failed + project.failedCount,
    }),
    { active: 0, respond: 0, failed: 0 },
  ), [projects]);

  const load = useCallback(async (background = false) => {
    const currentRequest = ++requestId.current;
    if (!background) {
      setLoading(true);
      setLoadFailed(false);
    }
    try {
      const res = await fetchProjectsSummary();
      if (currentRequest !== requestId.current) return;
      setProjects(res.items);
      setLoadFailed(false);
    } catch {
      if (currentRequest !== requestId.current) return;
      setLoadFailed(true);
      if (!background) toast.error("Failed to load Projects overview");
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { void load(true); }, 30000);
    return () => { window.clearInterval(timer); requestId.current += 1; };
  }, [load]);

  function openProject(project: ProjectSummaryResponse) {
    navigate(`/projects/id/${encodeURIComponent(project.id)}`);
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <Spinner size="lg" />
      </div>
    );
  }

  if (loadFailed && projects.length === 0) {
    return (
      <div role="alert" className="flex items-center justify-center h-64 text-muted-foreground">
        <div className="text-center space-y-3">
          <AlertTriangle size={32} className="mx-auto text-red-400" />
          <p className="text-sm">Could not load Projects</p>
          <Button variant="outline" onClick={() => { void load(); }}>
            <RotateCw size={14} />
            Retry
          </Button>
        </div>
      </div>
    );
  }

  if (projects.length === 0) {
    return (
      <div className="flex items-center justify-center h-64 text-muted-foreground">
        <div className="text-center space-y-3">
          <FolderGit2 size={32} className="mx-auto opacity-50" />
          <p className="text-sm">No Projects registered</p>
          <Button onClick={() => setCreateOpen(true)}>
            <Plus size={14} />
            New Project
          </Button>
        </div>
        <CreateProjectDialog
          open={createOpen}
          onClose={() => setCreateOpen(false)}
          onCreated={(project) => {
            layoutContext?.onProjectCreated(project);
            setProjects((current) => [...current, {
              ...project,
              activeJobCount: 0,
              awaitingInputCount: 0,
              failedCount: 0,
              lastActivityAt: null,
            }]);
            navigate(`/projects/id/${encodeURIComponent(project.id)}`);
          }}
        />
      </div>
    );
  }

  const filteredProjects = projects.filter((project) => {
    const matchesName = matchesNameFilter(projectDisplayName(project), filterQuery);
    const matchesStatus =
      statusFilter === "all"
        || (statusFilter === "active" && project.activeJobCount > 0)
        || (statusFilter === "respond" && project.awaitingInputCount > 0)
        || (statusFilter === "failed" && project.failedCount > 0);
    return matchesName && matchesStatus;
  });

  return (
    <div className="max-w-screen-2xl mx-auto space-y-4">
      {loadFailed && (
        <div role="alert" className="rounded-lg border border-destructive/40 p-3 text-sm">
          Could not refresh Projects. Displayed counts may be out of date.{" "}
          <Button size="sm" variant="outline" onClick={() => { void load(true); }}>Retry</Button>
        </div>
      )}
      <div className="flex items-center gap-3">
        <h1 className="text-xl font-semibold text-foreground">Projects</h1>
        <div className="flex-1" />
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus size={14} />
          New Project
        </Button>
      </div>
      <div className="flex flex-wrap gap-2" aria-label="Project attention summary">
        <button
          type="button"
          onClick={() => setStatusFilter("respond")}
          aria-pressed={statusFilter === "respond"}
          className={cn(
            "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors",
            statusFilter === "respond"
              ? "border-yellow-500/50 bg-yellow-500/15 text-yellow-400"
              : "border-border bg-card text-muted-foreground hover:text-yellow-400",
          )}
        >
          <Clock size={12} />
          {attentionSummary.respond} awaiting review or input
        </button>
        <button
          type="button"
          onClick={() => setStatusFilter("failed")}
          aria-pressed={statusFilter === "failed"}
          className={cn(
            "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors",
            statusFilter === "failed"
              ? "border-red-500/50 bg-red-500/15 text-red-400"
              : "border-border bg-card text-muted-foreground hover:text-red-400",
          )}
        >
          <AlertTriangle size={12} />
          {attentionSummary.failed} failed
        </button>
        <button
          type="button"
          onClick={() => setStatusFilter("active")}
          aria-pressed={statusFilter === "active"}
          className={cn(
            "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors",
            statusFilter === "active"
              ? "border-blue-500/50 bg-blue-500/15 text-blue-400"
              : "border-border bg-card text-muted-foreground hover:text-blue-400",
          )}
        >
          <PlayCircle size={12} />
          {attentionSummary.active} active
        </button>
        {statusFilter !== "all" && (
          <button
            type="button"
            onClick={() => setStatusFilter("all")}
            className="rounded-full px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
          >
            Show all
          </button>
        )}
      </div>
      <Input
        type="text"
        value={filterQuery}
        onChange={(e) => setFilterQuery(e.target.value)}
        placeholder="Filter projects"
        aria-label="Filter projects"
        className="max-w-sm"
      />
      {filteredProjects.length === 0 ? (
        <div className="flex items-center justify-center h-32 text-muted-foreground">
          <p className="text-sm">
            {filterQuery.trim()
              ? <>No Projects match &quot;{filterQuery.trim()}&quot;</>
              : statusFilter === "respond"
                ? "No Projects are awaiting review or input"
                : statusFilter === "failed"
                  ? "No Projects have failed jobs"
                  : statusFilter === "active"
                    ? "No Projects have active jobs"
                    : "No Projects to show"}
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {filteredProjects.map((project) => (
            <ProjectCard key={project.id} project={project} onOpen={() => openProject(project)} />
          ))}
        </div>
      )}
      <CreateProjectDialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(project) => {
          layoutContext?.onProjectCreated(project);
          setProjects((current) => [...current, {
            ...project,
            activeJobCount: 0,
            awaitingInputCount: 0,
            failedCount: 0,
            lastActivityAt: null,
          }]);
          navigate(`/projects/id/${encodeURIComponent(project.id)}`);
        }}
      />
    </div>
  );
}

