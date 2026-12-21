import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import {
  BarChart3, BookOpen, Bot, Columns3, FolderGit2, Globe, History, Inbox as InboxIcon, Layers, Plus,
  Settings, TerminalSquare, Workflow,
} from "lucide-react";
import { useStore } from "../store";
import { cn, modKey } from "../lib/utils";
import { useProjects, useUpsertProject } from "../hooks/useProjects";
import { scopedPath, useScope, type ScopedView } from "../hooks/useScope";
import { CreateProjectDialog } from "./CreateProjectDialog";
import { Spinner } from "./ui/spinner";

const VIEWS: { key: ScopedView; label: string; icon: typeof Columns3; hotkey?: string }[] = [
  { key: "board", label: "Board", icon: Columns3, hotkey: "Alt+J" },
  { key: "inbox", label: "Inbox", icon: InboxIcon, hotkey: "Alt+I" },
  { key: "agents", label: "Agents", icon: Bot, hotkey: "Alt+G" },
  { key: "history", label: "History", icon: History, hotkey: "Alt+H" },
  { key: "analytics", label: "Analytics", icon: BarChart3, hotkey: "Alt+A" },
];

export interface ScopeNavProps {
  collapsed?: boolean;
  /** Called after a link is followed, a project is created or the terminal is toggled, so the phone drawer can close. */
  onNavigate?: () => void;
  /** Open decision count per scope: key "" is all projects. */
  inboxCounts?: Record<string, number>;
  /** Project ids with an active coordinator. */
  coordinatorProjects?: ReadonlySet<string>;
}

/** Scope list plus scoped view links, shared by the desktop sidebar and the phone drawer. */
export function ScopeNav({ collapsed, onNavigate, inboxCounts, coordinatorProjects }: ScopeNavProps) {
  const scope = useScope();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { data: projects, isLoading, isError } = useProjects();
  const upsertProject = useUpsertProject();
  const [createOpen, setCreateOpen] = useState(false);
  const toggleTerminalDrawer = useStore((s) => s.toggleTerminalDrawer);
  const terminalDrawerOpen = useStore((s) => s.terminalDrawerOpen);
  const sessionCount = useStore((s) => Object.keys(s.terminalSessions).length);
  // Switching scope keeps the current view. Non-scoped pages land on the board.
  const view = scope.view ?? "board";
  const followed = () => onNavigate?.();
  const isActive = (path: string) => pathname === path || pathname.startsWith(`${path}/`);
  const rowClass = (active: boolean) => cn(
    "w-full flex items-center gap-2 rounded-md px-2 py-2 text-sm transition-colors text-left",
    active ? "bg-accent text-foreground" : "text-muted-foreground hover:text-foreground hover:bg-accent/50",
  );
  const inboxCount = inboxCounts?.[scope.projectId ?? ""] ?? 0;

  return (
    <div className="flex flex-col gap-4">
      <nav aria-label="Views" className="flex flex-col gap-0.5">
        {VIEWS.map(({ key, label, icon: Icon, hotkey }) => (
          <Link
            key={key}
            to={scopedPath(scope.projectId, key)}
            className={rowClass(scope.view === key)}
            aria-current={scope.view === key ? "page" : undefined}
            onClick={followed}
            title={collapsed ? label : hotkey}
          >
            <Icon size={15} className="shrink-0" />
            {!collapsed && <span className="flex-1">{label}</span>}
            {!collapsed && key === "inbox" && inboxCount > 0 && (
              <span className="rounded-full bg-amber-500/20 px-1.5 text-[0.6875rem] font-semibold text-amber-400">{inboxCount}</span>
            )}
          </Link>
        ))}
      </nav>

      <div className="flex flex-col gap-0.5" aria-label="Projects" role="group">
        {!collapsed && (
          <div className="flex items-center justify-between px-2 pb-1">
            <span className="text-[0.6875rem] font-semibold uppercase tracking-wide text-muted-foreground/70">Projects</span>
            <button type="button" onClick={() => setCreateOpen(true)} aria-label="New Project" title="New Project"
              className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
              <Plus size={14} />
            </button>
          </div>
        )}
        <Link
          to={scopedPath(null, view)}
          className={rowClass(!scope.projectId && scope.view !== null)}
          aria-current={!scope.projectId && scope.view !== null ? "page" : undefined}
          onClick={followed}
          title={collapsed ? "All projects" : undefined}
        >
          <Globe size={14} className="shrink-0" />
          {!collapsed && <span className="flex-1">All projects</span>}
          {!collapsed && (inboxCounts?.[""] ?? 0) > 0 && scope.projectId && (
            <span className="text-[0.6875rem] text-amber-400/80">{inboxCounts?.[""]}</span>
          )}
        </Link>
        {isLoading ? (
          <div className="flex justify-center py-3"><Spinner className="h-4 w-4" /></div>
        ) : isError ? (
          !collapsed && <p role="alert" className="px-2 py-2 text-xs text-red-400">Projects could not be loaded.</p>
        ) : (projects ?? []).map((p) => {
          const active = scope.projectId === p.id;
          const count = inboxCounts?.[p.id] ?? 0;
          return (
            <div key={p.id} className={cn(rowClass(active), "group pr-1")}>
              <Link
                to={scopedPath(p.id, view)}
                className="flex flex-1 items-center gap-2 min-w-0 text-left"
                aria-current={active ? "page" : undefined}
                onClick={followed}
                title={collapsed ? p.name : p.repoPaths.join(", ")}
                aria-label={collapsed ? p.name : undefined}
              >
                <span className="relative shrink-0">
                  <FolderGit2 size={14} />
                  {coordinatorProjects?.has(p.id) && (
                    <span title="Coordinator running" className="absolute -right-1 -top-1 h-2 w-2 rounded-full border border-card bg-emerald-400" />
                  )}
                </span>
                {!collapsed && (
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="truncate">{p.name}</span>
                    <span className="text-[0.6875rem] text-muted-foreground/70">
                      {p.repoPaths.length} {p.repoPaths.length === 1 ? "repo" : "repos"}
                    </span>
                  </span>
                )}
              </Link>
              {!collapsed && count > 0 && (
                <span className="text-[0.6875rem] text-amber-400/80">{count}</span>
              )}
              {!collapsed && (
                <Link
                  to={`/projects/id/${encodeURIComponent(p.id)}/settings`}
                  aria-label={`${p.name} settings`}
                  className="rounded p-1 text-muted-foreground/60 hover:text-foreground md:opacity-0 md:group-hover:opacity-100 focus-visible:opacity-100"
                  onClick={followed}
                >
                  <Settings size={13} />
                </Link>
              )}
            </div>
          );
        })}
      </div>

      {!collapsed && (
        <div className="flex flex-col gap-0.5 border-t border-border pt-3">
          <button type="button" className={rowClass(terminalDrawerOpen)} onClick={() => { toggleTerminalDrawer(); followed(); }} title={`${modKey}+\``}>
            <TerminalSquare size={14} className="shrink-0" />
            <span className="flex-1">Terminal</span>
            {sessionCount > 0 && <span className="rounded bg-muted px-1.5 text-xs text-muted-foreground">{sessionCount}</span>}
          </button>
          <Link to="/settings/profiles" className={rowClass(isActive("/settings/profiles"))} onClick={followed}>
            <Layers size={14} className="shrink-0" />Profiles
          </Link>
          <Link to="/workflows" className={rowClass(isActive("/workflows"))} onClick={followed}>
            <Workflow size={14} className="shrink-0" />Workflows
          </Link>
          <Link to="/settings" className={rowClass(pathname === "/settings")} onClick={followed} title={`${modKey}+,`}>
            <Settings size={14} className="shrink-0" />Settings
          </Link>
          <a href="https://dfinson.github.io/codeplane" target="_blank" rel="noreferrer" className={rowClass(false)}
            aria-label="Documentation (opens in new tab)" onClick={followed}>
            <BookOpen size={14} className="shrink-0" />Documentation
          </a>
        </div>
      )}

      <CreateProjectDialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(project) => {
          upsertProject(project);
          setCreateOpen(false);
          navigate(scopedPath(project.id, "board"));
          followed();
        }}
      />
    </div>
  );
}
