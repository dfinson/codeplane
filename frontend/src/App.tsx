import { Component, type ReactNode, Suspense, useCallback, useEffect, useState } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { Routes, Route, Navigate, Link, useNavigate, useLocation, useParams } from "react-router-dom";
import { Search, ExternalLink, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { modKey } from "./lib/utils";
import { CommandPalette } from "./components/CommandPalette";
import { NavMenuSlideout } from "./components/NavMenuSlideout";
import { useSSE } from "./hooks/useSSE";
import { useStore } from "./store";
import { ScopeNav } from "./components/ScopeNav";
import { JobInspector } from "./components/JobInspector";
import { useProjects } from "./hooks/useProjects";
import { newJobPath, scopedPath, useScope } from "./hooks/useScope";
import { useShellIndicators } from "./hooks/useShellIndicators";
import { ConnectionStatusIndicator } from "./components/ConnectionStatusIndicator";
import { Spinner } from "./components/ui/spinner";
import { lazyRetry } from "./lib/lazyRetry";

const JobDetailScreen = lazyRetry(() =>
  import("./components/JobDetailScreen").then((module) => ({ default: module.JobDetailScreen })),
);
const JobCreationScreen = lazyRetry(() =>
  import("./components/JobCreationScreen").then((module) => ({ default: module.JobCreationScreen })),
);
const WorkflowEditor = lazyRetry(() =>
  import("./components/RecipeDefinitionEditor").then((module) => ({ default: module.RecipeDefinitionEditor })),
);
const SettingsScreen = lazyRetry(() =>
  import("./components/SettingsScreen").then((module) => ({ default: module.SettingsScreen })),
);
const HistoryScreen = lazyRetry(() =>
  import("./components/HistoryScreen").then((module) => ({ default: module.HistoryScreen })),
);
const AnalyticsScreen = lazyRetry(() =>
  import("./components/AnalyticsScreen").then((module) => ({ default: module.AnalyticsScreen })),
);
const RepoSettings = lazyRetry(() =>
  import("./components/RepoSettings").then((module) => ({ default: module.RepoSettings })),
);
const ProjectsOverview = lazyRetry(() =>
  import("./components/ProjectsOverview").then((module) => ({ default: module.ProjectsOverview })),
);
const InboxScreen = lazyRetry(() =>
  import("./components/InboxScreen").then((module) => ({ default: module.InboxScreen })),
);
const AgentsScreen = lazyRetry(() =>
  import("./components/AgentsScreen").then((module) => ({ default: module.AgentsScreen })),
);
const ProfilesScreen = lazyRetry(() =>
  import("./components/ProfilesScreen").then((module) => ({ default: module.ProfilesScreen })),
);
const ScopedBoard = lazyRetry(() =>
  import("./components/ScopedBoard").then((module) => ({ default: module.ScopedBoard })),
);
/* SharedJobView disabled — read-only view not useful yet
const SharedJobView = lazyRetry(() =>
  import("./components/SharedJobView").then((module) => ({ default: module.SharedJobView })),
);
*/
const TerminalDrawer = lazyRetry(() =>
  import("./components/TerminalDrawer").then((module) => ({ default: module.TerminalDrawer })),
);

/* ------------------------------------------------------------------ */
/* Error boundary                                                      */
/* ------------------------------------------------------------------ */

class ErrorBoundary extends Component<
  { children: ReactNode },
  { error: Error | null }
> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  private isChunkError(error: Error): boolean {
    const msg = error.message || "";
    return /loading.*chunk|dynamic.*import|failed to fetch/i.test(msg);
  }
  render() {
    if (this.state.error) {
      const isChunk = this.isChunkError(this.state.error);
      return (
        <div className="p-8 max-w-2xl mx-auto">
          <p className="text-lg font-semibold text-red-400 mb-2">
            {isChunk ? "A network error occurred loading the page" : "Something went wrong"}
          </p>
          {!isChunk && (
            <pre className="text-xs text-muted-foreground whitespace-pre-wrap bg-card rounded-lg p-4 border border-border overflow-auto">
              {this.state.error.message}{"\n"}{this.state.error.stack}
            </pre>
          )}
          <button
            onClick={() => isChunk ? window.location.reload() : this.setState({ error: null })}
            className="mt-4 px-4 py-2 bg-primary text-primary-foreground rounded-md text-sm font-medium hover:bg-primary/90"
          >
            {isChunk ? "Reload page" : "Try again"}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function RouteFallback() {
  return (
    <div className="flex items-center justify-center py-20">
      <Spinner size="lg" />
    </div>
  );
}

function NotFoundScreen() {
  return (
    <div className="flex flex-col items-center gap-3 py-16 text-center">
      <h1 className="text-lg font-semibold text-foreground">Page not found</h1>
      <p className="text-sm text-muted-foreground">This address doesn't match any CodePlane page.</p>
      <Link to="/" className="text-sm text-primary hover:underline">Go to Jobs</Link>
    </div>
  );
}

const LEGACY_SUFFIX: Record<string, { view: string; repoFilter?: boolean }> = {
  "": { view: "board" },
  board: { view: "board" },
  chats: { view: "agents" },
  settings: { view: "settings" },
  jobs: { view: "history", repoFilter: true },
  cost: { view: "analytics", repoFilter: true },
};

/**
 * Resolves a legacy `/projects/:repoPath[/...]` URL (repo path as routing key)
 * to the owning Project's scoped view so old bookmarks keep working. Former
 * repo-keyed screens (jobs, cost) become the project view filtered by `?repo=`.
 */
function LegacyRepoRedirect({ suffix }: { suffix: keyof typeof LEGACY_SUFFIX }) {
  const { repoPath } = useParams<{ repoPath: string }>();
  const decoded = repoPath ?? "";
  const { data: projects, isError } = useProjects();
  if (!decoded || isError) return <Navigate to="/projects" replace />;
  if (!projects) return <RouteFallback />;
  const project = projects.find((p) => p.repoPaths.includes(decoded));
  if (!project) return <Navigate to="/projects" replace />;
  const mapping = LEGACY_SUFFIX[suffix] ?? { view: "board" };
  const query = mapping.repoFilter ? `?repo=${encodeURIComponent(decoded)}` : "";
  return <Navigate to={`/projects/id/${encodeURIComponent(project.id)}/${mapping.view}${query}`} replace />;
}

/** Redirects within a project: `/projects/id/:projectId[/...]` to a scoped view, keeping `?repo=`. */
function ProjectRedirect({ view, repoFromPath }: { view: string; repoFromPath?: boolean }) {
  const { projectId, repoPath } = useParams<{ projectId: string; repoPath?: string }>();
  const { search } = useLocation();
  const params = new URLSearchParams(search);
  if (repoFromPath && repoPath) params.set("repo", repoPath);
  const query = params.toString();
  return <Navigate to={`/projects/id/${encodeURIComponent(projectId ?? "")}/${view}${query ? `?${query}` : ""}`} replace />;
}

function ParamRedirect({ to }: { to: (params: Record<string, string | undefined>) => string }) {
  const params = useParams();
  const { search } = useLocation();
  return <Navigate to={`${to(params)}${search}`} replace />;
}

const SIDEBAR_KEY = "codeplane.sidebarCollapsed";

function useSidebarCollapsed(): [boolean, () => void] {
  const [collapsed, setCollapsed] = useState(() => {
    const stored = typeof window !== "undefined" ? window.localStorage.getItem(SIDEBAR_KEY) : null;
    if (stored != null) return stored === "1";
    return typeof window !== "undefined" && !window.matchMedia?.("(min-width: 1024px)").matches;
  });
  const toggle = useCallback(() => {
    setCollapsed((v) => {
      window.localStorage.setItem(SIDEBAR_KEY, v ? "0" : "1");
      return !v;
    });
  }, []);
  return [collapsed, toggle];
}

/* ------------------------------------------------------------------ */
/* App                                                                 */
/* ------------------------------------------------------------------ */

export function App() {
  useSSE();
  const navigate = useNavigate();
  const location = useLocation();
  const scope = useScope();
  const isJobDetail = /^\/jobs\/[^/]+$/.test(location.pathname) && location.pathname !== "/jobs/new";
  const jobId = isJobDetail ? location.pathname.split("/")[2] : null;
  const jobTitle = useStore((s) => jobId ? s.jobs[jobId]?.title : null);
  const toggleTerminalDrawer = useStore((s) => s.toggleTerminalDrawer);
  const terminalDrawerOpen = useStore((s) => s.terminalDrawerOpen);
  const initSdksAndModels = useStore((s) => s.initSdksAndModels);
  const [sidebarCollapsed, toggleSidebar] = useSidebarCollapsed();
  const { inboxCounts, coordinatorProjects } = useShellIndicators();

  useEffect(() => {
    initSdksAndModels();
  }, [initSdksAndModels]);

  // Global keyboard shortcuts
  useHotkeys(
    "ctrl+`",
    () => {
      if (!terminalDrawerOpen) {
        toggleTerminalDrawer();
      } else {
        const active = document.activeElement;
        const terminalEl = document.querySelector(".xterm-helper-textarea, .xterm canvas");
        const focusedInTerminal = terminalEl && (active === terminalEl || terminalEl.contains(active));
        if (focusedInTerminal) {
          toggleTerminalDrawer();
        } else {
          (terminalEl as HTMLElement | null)?.focus();
        }
      }
    },
    { enableOnFormTags: true, preventDefault: true, useKey: true },
    [terminalDrawerOpen, toggleTerminalDrawer],
  );
  // View hotkeys stay in the current scope, so Alt+I inside a project opens that project's inbox.
  useHotkeys("alt+j", () => navigate(scopedPath(scope.projectId, "board")), { preventDefault: true }, [scope.projectId]);
  useHotkeys("alt+i", () => navigate(scopedPath(scope.projectId, "inbox")), { preventDefault: true }, [scope.projectId]);
  useHotkeys("alt+g", () => navigate(scopedPath(scope.projectId, "agents")), { preventDefault: true }, [scope.projectId]);
  useHotkeys("alt+a", () => navigate(scopedPath(scope.projectId, "analytics")), { preventDefault: true }, [scope.projectId]);
  useHotkeys("alt+h", () => navigate(scopedPath(scope.projectId, "history")), { preventDefault: true }, [scope.projectId]);
  useHotkeys("alt+n", () => navigate(newJobPath(scope)), { preventDefault: true }, [scope]);
  useHotkeys("alt+r", () => navigate("/projects"), { preventDefault: true });
  useHotkeys("ctrl+comma,meta+comma", () => navigate("/settings"), {
    enableOnFormTags: true,
    preventDefault: true,
  });

  return (
    <div className="flex flex-col h-[100dvh] overflow-x-hidden">
      <header className={`flex items-center justify-between px-4 h-12 shrink-0 border-b border-border bg-card ${isJobDetail ? "hidden" : ""}`}>
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!sidebarCollapsed}
            className="hidden md:flex rounded-md p-1.5 text-muted-foreground hover:text-foreground hover:bg-accent transition-colors"
          >
            {sidebarCollapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </button>
          <Link to="/" className="no-underline flex items-center gap-3.5 hover:opacity-80 transition-opacity">
            <img src="/mark.png" alt="" className="h-8 w-8 object-contain brightness-110 drop-shadow-[0_0_3px_rgba(255,255,255,0.08)]" />
            <span className="font-semibold text-white/95 tracking-tight leading-none">
              CodePlane
            </span>
          </Link>
          {scope.projectId && (
            <span className="md:hidden flex items-center gap-1.5 min-w-0 text-sm text-muted-foreground">
              <span className="text-muted-foreground/60">/</span>
              <span className="truncate max-w-[9rem] text-foreground/90">{scope.project?.name ?? "Project"}</span>
            </span>
          )}
        </div>

        {isJobDetail && jobTitle ? (
          <div className="hidden md:flex items-center gap-2 flex-1 min-w-0 mx-4">
            <span className="text-muted-foreground/60">/</span>
            <span className="text-sm font-medium text-foreground/90 truncate max-w-[20rem]">{jobTitle}</span>
          </div>
        ) : (
          <button
            onClick={() => window.dispatchEvent(new CustomEvent("open-command-palette"))}
            aria-label="Search or navigate"
            className="hidden md:flex md:w-72 lg:w-96 items-center justify-between gap-3 rounded-lg border border-border bg-background/70 px-4 py-2 text-sm text-muted-foreground shadow-sm transition-colors hover:text-foreground hover:bg-accent"
          >
            <span className="flex items-center gap-2">
              <Search size={14} />
              <span>Search or navigate...</span>
            </span>
            <kbd className="rounded border border-border px-1.5 py-0.5 font-mono text-xs">{modKey}+K</kbd>
          </button>
        )}

        <div className="flex items-center gap-1">
          <a
            href="https://dfinson.github.io/codeplane"
            target="_blank"
            rel="noreferrer"
            className="hidden md:flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-sm text-muted-foreground hover:text-foreground hover:bg-accent transition-colors"
          >
            <span>Docs</span>
            <ExternalLink size={13} />
          </a>
          <ConnectionStatusIndicator />
          <NavMenuSlideout inboxCounts={inboxCounts} coordinatorProjects={coordinatorProjects} />
        </div>
      </header>

      <div className="flex flex-1 min-h-0">
        {!isJobDetail && (
          <aside
            aria-label="Primary"
            className={`hidden md:flex flex-col shrink-0 border-r border-border bg-card overflow-y-auto transition-[width] duration-150 ${sidebarCollapsed ? "w-12" : "w-56"}`}
          >
            <ScopeNav collapsed={sidebarCollapsed} inboxCounts={inboxCounts} coordinatorProjects={coordinatorProjects} />
          </aside>
        )}

        <main className={`flex-1 min-w-0 ${isJobDetail ? "p-0 md:px-0 md:py-0 overflow-y-auto md:overflow-hidden md:flex md:flex-col" : "p-3 sm:p-4 md:p-6 overflow-y-auto"} ${terminalDrawerOpen ? "min-h-0" : ""}`}>
          <ErrorBoundary>
            <Suspense fallback={<RouteFallback />}>
              <Routes>
                {/* Global scope */}
                <Route path="/" element={<ScopedBoard />} />
                <Route path="/inbox" element={<InboxScreen />} />
                <Route path="/agents" element={<AgentsScreen />} />
                <Route path="/agents/:jobId" element={<AgentsScreen />} />
                <Route path="/history" element={<HistoryScreen />} />
                <Route path="/analytics" element={<AnalyticsScreen />} />

                {/* Project scope: the same screens, filtered to the project's repositories */}
                <Route path="/projects" element={<ProjectsOverview />} />
                <Route path="/projects/id/:projectId" element={<ProjectRedirect view="board" />} />
                <Route path="/projects/id/:projectId/board" element={<ScopedBoard />} />
                <Route path="/projects/id/:projectId/board/task/:taskLinkId" element={<ScopedBoard />} />
                <Route path="/projects/id/:projectId/inbox" element={<InboxScreen />} />
                <Route path="/projects/id/:projectId/agents" element={<AgentsScreen />} />
                <Route path="/projects/id/:projectId/agents/:jobId" element={<AgentsScreen />} />
                <Route path="/projects/id/:projectId/history" element={<HistoryScreen />} />
                <Route path="/projects/id/:projectId/analytics" element={<AnalyticsScreen />} />
                <Route path="/projects/id/:projectId/settings" element={<RepoSettings />} />
                <Route path="/projects/id/:projectId/repos/:repoPath/settings" element={<RepoSettings />} />
                <Route path="/projects/id/:projectId/repos/:repoPath/jobs" element={<ProjectRedirect view="history" repoFromPath />} />
                <Route path="/projects/id/:projectId/repos/:repoPath/cost" element={<ProjectRedirect view="analytics" repoFromPath />} />
                <Route path="/projects/id/:projectId/chats/*" element={<ProjectRedirect view="agents" />} />
                {/* Legacy repo-path-keyed URLs resolve to the owning project's view. */}
                <Route path="/projects/:repoPath" element={<LegacyRepoRedirect suffix="" />} />
                <Route path="/projects/:repoPath/board" element={<LegacyRepoRedirect suffix="board" />} />
                <Route path="/projects/:repoPath/chats" element={<LegacyRepoRedirect suffix="chats" />} />
                <Route path="/projects/:repoPath/settings" element={<LegacyRepoRedirect suffix="settings" />} />
                <Route path="/projects/:repoPath/jobs" element={<LegacyRepoRedirect suffix="jobs" />} />
                <Route path="/projects/:repoPath/cost" element={<LegacyRepoRedirect suffix="cost" />} />

                <Route path="/jobs/new" element={<JobCreationScreen />} />
                <Route path="/jobs/:jobId" element={<JobDetailScreen />} />
                <Route path="/workflows/:definitionId?" element={<WorkflowEditor />} />
                <Route path="/recipes/:definitionId?" element={<ParamRedirect to={(p) => `/workflows${p.definitionId ? `/${encodeURIComponent(p.definitionId)}` : ""}`} />} />
                <Route path="/chats/*" element={<Navigate to="/agents" replace />} />
                <Route path="/settings" element={<SettingsScreen />} />
                <Route path="/settings/profiles" element={<ProfilesScreen />} />
                <Route path="*" element={<NotFoundScreen />} />
                {/* Share disabled — read-only view not useful yet
                <Route path="/shared/:token" element={<SharedJobView />} />
                */}
              </Routes>
            </Suspense>
          </ErrorBoundary>
        </main>
      </div>

      {!isJobDetail && <JobInspector />}
      <Suspense fallback={null}>
        <TerminalDrawer />
      </Suspense>
      <CommandPalette />
    </div>
  );
}