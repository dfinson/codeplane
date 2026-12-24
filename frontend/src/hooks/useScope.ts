import { useMemo } from "react";
import { useLocation } from "react-router-dom";
import type { ProjectResponse } from "../api/types";
import { useProjects } from "./useProjects";

/** Views that exist in both the global scope and every Project scope. */
export const SCOPED_VIEWS = ["chat", "board", "inbox", "agents", "history", "analytics"] as const;
export type ScopedView = (typeof SCOPED_VIEWS)[number];

const PROJECT_PATH = /^\/projects\/id\/([^/]+)(?:\/([^/]+))?/;

/** Path of a view in a scope. `null` is the global scope. */
export function scopedPath(projectId: string | null, view: ScopedView): string {
  if (!projectId) return view === "board" ? "/" : `/${view}`;
  return `/projects/id/${encodeURIComponent(projectId)}/${view}`;
}

function viewOf(pathname: string): ScopedView | null {
  if (pathname === "/") return "board";
  const project = pathname.match(PROJECT_PATH);
  const segment = project ? project[2] : pathname.split("/")[1];
  return (SCOPED_VIEWS as readonly string[]).includes(segment ?? "") ? (segment as ScopedView) : null;
}

export interface Scope {
  /** Selected Project id, or null for all projects. */
  projectId: string | null;
  project: ProjectResponse | undefined;
  /** Repository paths in scope. Empty in the global scope (no restriction). */
  repoPaths: string[];
  view: ScopedView | null;
  /**
   * Whether `repoPaths` can be trusted. A project scope is `loading` until the
   * project list arrives, `error` when it failed and `missing` when the id is
   * unknown; in each case `repoPaths` is empty and must not filter anything.
   */
  status: "ready" | "loading" | "error" | "missing";
}

/**
 * Reads the scope from the pathname rather than route params so the shell,
 * which renders outside `<Routes>`, sees the same scope as the screens.
 */
export function useScope(): Scope {
  const { pathname } = useLocation();
  const { data: projects, isError } = useProjects();
  return useMemo(() => {
    const raw = pathname.match(PROJECT_PATH)?.[1];
    const projectId = raw ? decodeURIComponent(raw) : null;
    const project = projectId ? projects?.find((p) => p.id === projectId) : undefined;
    const status: Scope["status"] = !projectId || project ? "ready"
      : projects ? "missing"
      : isError ? "error"
      : "loading";
    return { projectId, project, repoPaths: project?.repoPaths ?? [], view: viewOf(pathname), status };
  }, [pathname, projects, isError]);
}

/**
 * New Job URL for a scope. The repository is prefilled only when the scope
 * settles it: a repo filter is active, or the project has exactly one repo.
 */
export function newJobPath(scope: Pick<Scope, "projectId" | "repoPaths">, repo?: string | null): string {
  if (!scope.projectId) return repo ? `/jobs/new?repo=${encodeURIComponent(repo)}` : "/jobs/new";
  const params = new URLSearchParams({ projectId: scope.projectId });
  const settled = repo ?? (scope.repoPaths.length === 1 ? scope.repoPaths[0] : null);
  if (settled) params.set("repo", settled);
  return `/jobs/new?${params.toString()}`;
}

/**
 * True when a job belongs to the scope (always true globally). Ownership is the
 * job's persisted `projectId`, so a job stays with its project after its
 * repository is removed or moved. Current repository membership is used only
 * for a job snapshot that does not carry a `projectId`.
 */
export function inScope(
  job: { projectId?: string | null; repo?: string | null },
  scope: Pick<Scope, "projectId" | "repoPaths">,
): boolean {
  if (!scope.projectId) return true;
  if (job.projectId) return job.projectId === scope.projectId;
  return !!job.repo && scope.repoPaths.includes(job.repo);
}
