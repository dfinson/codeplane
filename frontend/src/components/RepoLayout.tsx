import { useEffect, useState, useCallback } from "react";
import { Link, Navigate, Outlet, useLocation, useNavigate, useParams } from "react-router-dom";
import { FolderGit2, ChevronLeft, ChevronRight, Plus } from "lucide-react";
import { toast } from "sonner";
import { fetchProjects } from "../api/client";
import type { ProjectResponse } from "../api/types";
import { cn } from "../lib/utils";
import { Spinner } from "./ui/spinner";
import { matchesNameFilter } from "../lib/nameFilter";
import { ProjectsOverview } from "./ProjectsOverview";
import { ViewTabBar, type ViewTabBarItem } from "./ViewTabBar";
import { pathBasename } from "../lib/paths";
import { useIsMobile } from "../hooks/useIsMobile";
import { CreateProjectDialog } from "./CreateProjectDialog";
import { Input } from "./ui/input";
import { selectClassName } from "./ui/select";

export interface RepoLayoutOutletContext {
  onProjectUpdated: (project: ProjectResponse) => void;
  onProjectCreated: (project: ProjectResponse) => void;
  /** Repository the Jobs and Cost tabs open, so in-page links agree with them. */
  tabRepoPath?: string;
}

export function RepoLayout() {
  const { projectId, repoPath } = useParams<{ projectId: string; repoPath?: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const [projects, setProjects] = useState<ProjectResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const isNarrow = useIsMobile(640);
  const [collapsed, setCollapsed] = useState(isNarrow);
  const [filterQuery, setFilterQuery] = useState("");
  const [loadFailed, setLoadFailed] = useState(false);
  const [selectedRepoPath, setSelectedRepoPath] = useState<string | undefined>(undefined);
  const [expandedProjectRepoListId, setExpandedProjectRepoListId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);

  useEffect(() => {
    if (isNarrow) setCollapsed(true);
  }, [isNarrow]);

  const loadProjects = useCallback(async () => {
    try {
      const res = await fetchProjects();
      setProjects(res.items);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
      toast.error("Failed to load Projects");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadProjects(); }, [loadProjects]);

  const onProjectUpdated = useCallback((updated: ProjectResponse) => {
    setProjects((current) => current.map((project) => project.id === updated.id ? updated : project));
  }, []);

  const onProjectCreated = useCallback((created: ProjectResponse) => {
    setProjects((current) => current.some((project) => project.id === created.id)
      ? current.map((project) => project.id === created.id ? created : project)
      : [...current, created]);
  }, []);

  const filteredProjects = projects.filter((project) => matchesNameFilter(project.name, filterQuery));
  const activeProject = projects.find((project) => project.id === projectId);
  const projectUrl = projectId ? `/projects/id/${encodeURIComponent(projectId)}` : "";
  const projectRepoPaths = activeProject?.repoPaths ?? [];
  const rememberedRepoPath = selectedRepoPath && projectRepoPaths.includes(selectedRepoPath)
    ? selectedRepoPath
    : undefined;
  // Jobs and Cost are repository-scoped routes. The tab opens the repository in
  // the URL, else the last one visited in this Project, else the first member.
  const tabRepoPath = repoPath ?? rememberedRepoPath ?? projectRepoPaths[0];
  const noReposTip = "Add a repository in Settings to view Jobs and Cost.";
  const projectTabs: ViewTabBarItem[] = [
    { id: "overview", label: "Overview" },
    { id: "board", label: "Board" },
    { id: "chats", label: "Chats" },
    { id: "jobs", label: "Jobs", disabled: !tabRepoPath, disabledTip: noReposTip },
    { id: "cost", label: "Cost", disabled: !tabRepoPath, disabledTip: noReposTip },
    { id: "settings", label: "Settings" },
  ];
  const pathname = location.pathname;
  const repoView = pathname.match(/\/repos\/[^/]+\/(jobs|cost|settings)$/)?.[1];
  const activeProjectTab = pathname === projectUrl
    ? "overview"
    : pathname.startsWith(`${projectUrl}/board`)
      ? "board"
      : pathname.startsWith(`${projectUrl}/chats`)
        ? "chats"
        : pathname.startsWith(`${projectUrl}/settings`)
          ? "settings"
          : repoView ?? "";
  const isChatRoute = Boolean(projectId) && pathname.startsWith(`${projectUrl}/chats`);
  const showRepoSelect = Boolean(repoPath) && projectRepoPaths.length > 1 && (repoView === "jobs" || repoView === "cost");

  useEffect(() => {
    if (repoPath) setSelectedRepoPath(repoPath);
  }, [repoPath]);

  if (!loading && activeProject && repoPath && !activeProject.repoPaths.includes(repoPath)) {
    return <Navigate to={`${projectUrl}/board`} replace />;
  }
  // Direct project-id routes are the canonical shell and can resolve their own
  // Project context by ID, even before the sidebar list is hydrated. Redirecting
  // here breaks the stable project route on fresh loads and when a Project is
  // returned from a direct fetch but not yet present in the global list.

  return (
    <div className="flex h-full min-h-0">
      {/* Sidebar */}
      <aside
        className={cn(
          "hidden md:flex shrink-0 border-r border-border bg-card flex-col transition-all duration-200",
          collapsed ? "w-12" : "w-56",
        )}
      >
        <div className="flex items-center justify-between px-3 py-3 border-b border-border">
          {!collapsed && (
            <Link to="/projects" className="text-sm font-semibold text-foreground hover:text-primary">
              Projects
            </Link>
          )}
          <div className={cn("flex items-center gap-1", collapsed && "flex-col")}>
            <button type="button" onClick={() => setCreateOpen(true)} aria-label="New Project"
              title="New Project" className="p-1 rounded hover:bg-accent text-muted-foreground hover:text-foreground">
              <Plus size={16} />
            </button>
            <button
              onClick={() => setCollapsed(!collapsed)}
              className="p-1 rounded hover:bg-accent text-muted-foreground hover:text-foreground transition-colors"
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            >
              {collapsed ? <ChevronRight size={14} /> : <ChevronLeft size={14} />}
            </button>
          </div>
        </div>

        <nav className="flex-1 overflow-y-auto py-1" aria-label="Project list">
          {!collapsed && !loading && projects.length > 0 && projectId && (
            <div className="px-2 pb-2">
              <Input
                type="text"
                value={filterQuery}
                onChange={(e) => setFilterQuery(e.target.value)}
                placeholder="Filter projects"
                aria-label="Filter projects"
                className="h-8"
              />
            </div>
          )}
          {loading ? (
            <div className="flex justify-center py-4">
              <Spinner className="w-4 h-4" />
            </div>
          ) : projects.length === 0 ? (
            <p className="text-xs text-muted-foreground text-center py-4 px-2">
              No Projects
            </p>
          ) : filteredProjects.length === 0 ? (
            <p className="text-xs text-muted-foreground text-center py-4 px-2">
              No matches
            </p>
          ) : (
            filteredProjects.map((project) => {
              const repoDisclosureId = `project-repos-${project.id}`;
              const repoListExpanded = expandedProjectRepoListId === project.id;
              return (
                <div key={project.id} className="px-1 py-0.5">
                  <div className="flex items-center gap-2">
                    <Link
                      to={`/projects/id/${encodeURIComponent(project.id)}`}
                      title={project.repoPaths.join(", ")}
                      aria-label={collapsed ? project.name : undefined}
                      className={cn(
                        "flex flex-1 items-center gap-2 rounded-md px-2 py-2 text-sm transition-colors",
                        project.id === projectId
                          ? "bg-accent text-foreground"
                          : "text-muted-foreground hover:text-foreground hover:bg-accent/50",
                      )}
                    >
                      <FolderGit2 size={14} className="shrink-0" />
                      {!collapsed && (
                        <>
                          <span className="flex-1 truncate">{project.name}</span>
                          {project.repoPaths.length > 1 && (
                            <span className="text-[0.6875rem] text-muted-foreground shrink-0">
                              {project.repoPaths.length} repos
                            </span>
                          )}
                        </>
                      )}
                    </Link>
                    {!collapsed && project.repoPaths.length > 0 && (
                      <button
                        type="button"
                        aria-label="Show repositories in this project"
                        aria-expanded={repoListExpanded}
                        aria-controls={repoDisclosureId}
                        className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground transition-colors"
                        onClick={() => setExpandedProjectRepoListId((current) => current === project.id ? null : project.id)}
                      >
                        {repoListExpanded ? <ChevronLeft size={12} className="rotate-[-90deg]" /> : <ChevronRight size={12} className="rotate-90" />}
                      </button>
                    )}
                  </div>
                  {!collapsed && repoListExpanded && project.repoPaths.length > 0 && (
                    <ul id={repoDisclosureId} className="mt-1 ml-6 space-y-1 text-[0.75rem] text-muted-foreground">
                      {project.repoPaths.map((path) => (
                        <li key={path}>{pathBasename(path) || path}</li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })
          )}
        </nav>

      </aside>

      {/* Main content area */}
      <div className={cn(
        "flex-1 min-w-0 md:pl-6",
        isChatRoute ? "flex flex-col min-h-0 overflow-y-auto" : "overflow-y-auto",
      )}>
        {!projectId ? <ProjectsOverview /> : (
          <div className={cn("mx-auto w-full max-w-screen-2xl", isChatRoute && "flex flex-1 min-h-0 flex-col")}>
            {activeProject && (
              <div className="mb-5 shrink-0">
                <div className="mb-3">
                  <h1 className="text-xl font-semibold">{activeProject.name}</h1>
                  <p className="text-xs text-muted-foreground">
                    {projectRepoPaths.length} {projectRepoPaths.length === 1 ? "repository" : "repositories"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <ViewTabBar
                    activeTab={activeProjectTab}
                    onTabChange={(tab) => {
                      if (tab === "jobs" || tab === "cost") {
                        if (tabRepoPath) navigate(`${projectUrl}/repos/${encodeURIComponent(tabRepoPath)}/${tab}`);
                        return;
                      }
                      navigate(tab === "overview" ? projectUrl : `${projectUrl}/${tab}`);
                    }}
                    items={projectTabs}
                    variant="inline"
                    mobileBehavior="visible"
                    className="w-fit max-w-full gap-1 rounded-lg border-0 bg-muted/50 p-1"
                    itemClassName="rounded-md border-0 mb-0 px-3 py-2 aria-[current=page]:bg-background aria-[current=page]:shadow-sm"
                    ariaLabel="Project navigation"
                  />
                  {showRepoSelect && repoPath && (
                    <select
                      aria-label="Repository"
                      value={repoPath}
                      onChange={(event) => {
                        const selectedRepo = event.target.value;
                        setSelectedRepoPath(selectedRepo);
                        navigate(`${projectUrl}/repos/${encodeURIComponent(selectedRepo)}/${repoView}`);
                      }}
                      className={cn(selectClassName, "w-full sm:w-auto sm:min-w-48")}
                    >
                      {projectRepoPaths.map((path) => (
                        <option key={path} value={path}>{pathBasename(path) || path}</option>
                      ))}
                    </select>
                  )}
                </div>
              </div>
            )}
            {loading ? (
              <div className="flex justify-center py-16"><Spinner /></div>
            ) : loadFailed ? (
              <div role="alert" className="rounded-lg border border-red-500/40 bg-card p-8 text-center">
                Project navigation could not be loaded.
              </div>
            ) : (
              <div className={cn(isChatRoute && "flex-1 min-h-0")}>
                <Outlet context={{ onProjectUpdated, onProjectCreated, tabRepoPath } satisfies RepoLayoutOutletContext} />
              </div>
            )}
          </div>
        )}
      </div>
      <CreateProjectDialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(project) => {
          onProjectCreated(project);
          setCreateOpen(false);
          navigate(`/projects/id/${encodeURIComponent(project.id)}`);
        }}
      />
    </div>
  );
}

