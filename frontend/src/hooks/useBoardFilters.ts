import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import type { JobSummary } from "../store";
import { isCoordinator } from "../lib/jobRole";
import { inScope, useScope } from "./useScope";

export type SortKey = "newest" | "oldest" | "updated" | "alpha";

export const SORT_OPTIONS: { key: SortKey; label: string }[] = [
  { key: "newest", label: "Newest" },
  { key: "oldest", label: "Oldest" },
  { key: "updated", label: "Recently Updated" },
  { key: "alpha", label: "A → Z" },
];

const SORT_KEYS = new Set<string>(SORT_OPTIONS.map((o) => o.key));

export function sortJobs<T extends Pick<JobSummary, "createdAt" | "updatedAt" | "title" | "id">>(jobs: T[], sort: SortKey): T[] {
  const copy = [...jobs];
  switch (sort) {
    case "newest":
      return copy.sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime());
    case "oldest":
      return copy.sort((a, b) => new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime());
    case "updated":
      return copy.sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime());
    case "alpha":
      return copy.sort((a, b) => (a.title ?? a.id).localeCompare(b.title ?? b.id));
  }
}

export function matchesQuery(job: Pick<JobSummary, "title" | "id" | "repo" | "branch" | "prompt">, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return (job.title ?? "").toLowerCase().includes(q)
    || job.id.toLowerCase().includes(q)
    || (job.repo ?? "").toLowerCase().includes(q)
    || (job.branch ?? "").toLowerCase().includes(q)
    || job.prompt.toLowerCase().includes(q);
}

/**
 * Board filter state lives in the URL (`q`, `sort`, `repo`) so it survives
 * reloads, deep links and switching between the desktop board and phone list.
 */
export function useBoardFilters() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  const query = params.get("q") ?? "";
  const rawSort = params.get("sort");
  const sort: SortKey = rawSort && SORT_KEYS.has(rawSort) ? (rawSort as SortKey) : "newest";
  const rawRepo = params.get("repo");
  // A repo outside the scope is ignored rather than producing an empty board.
  const repo = rawRepo && (!scope.projectId || scope.repoPaths.includes(rawRepo)) ? rawRepo : null;

  const factory = params.get("view") === "factory";
  const workflow = params.get("workflow");
  const update = useCallback((key: "q" | "sort" | "repo" | "view" | "workflow", value: string | null) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      if (value) next.set(key, value);
      else next.delete(key);
      return next;
    }, { replace: true });
  }, [setParams]);

  // Coordinators orchestrate the work on the board; they live in Agents, not in a board column.
  const inScopeOnly = useCallback(<T extends JobSummary>(jobs: T[]): T[] =>
    jobs.filter((j) => !isCoordinator(j) && inScope(j, scope) && (!repo || j.repo === repo)), [scope, repo]);

  const process = useCallback(<T extends JobSummary>(jobs: T[]): T[] => sortJobs(
    inScopeOnly(jobs).filter((j) => matchesQuery(j, query)),
    sort,
  ), [inScopeOnly, query, sort]);

  return useMemo(() => ({
    scope,
    query,
    sort,
    repo,
    factory,
    workflow,
    setFactory: (enabled: boolean) => update("view", enabled ? "factory" : null),
    setWorkflow: (key: string) => update("workflow", key),
    setQuery: (q: string) => update("q", q || null),
    setSort: (s: SortKey) => update("sort", s === "newest" ? null : s),
    setRepo: (r: string | null) => update("repo", r),
    process,
    inScopeOnly,
  }), [scope, query, sort, repo, factory, workflow, update, process, inScopeOnly]);
}
