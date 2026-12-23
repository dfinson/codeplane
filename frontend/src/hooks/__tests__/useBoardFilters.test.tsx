import { describe, it, expect, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation } from "react-router-dom";
import { makeJob } from "../../test/factories";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/a", "/repos/b"] }] }),
}));

import { useBoardFilters } from "../useBoardFilters";

function wrapperAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

const jobs = [
  makeJob({ id: "a-old", repo: "/repos/a", title: "Alpha", createdAt: "2025-01-01T00:00:00Z" }),
  makeJob({ id: "a-new", repo: "/repos/a", title: "Beta", createdAt: "2025-02-01T00:00:00Z" }),
  makeJob({ id: "b", repo: "/repos/b", title: "Gamma" }),
  makeJob({ id: "out", repo: "/repos/elsewhere", title: "Alpha elsewhere" }),
];

describe("useBoardFilters", () => {
  it("keeps only in-scope jobs matching the repo and query, sorted", async () => {
    const { result } = renderHook(() => useBoardFilters(), {
      wrapper: wrapperAt("/projects/id/p1/board?repo=%2Frepos%2Fa&sort=oldest"),
    });
    await waitFor(() => expect(result.current.repo).toBe("/repos/a"));
    expect(result.current.process(jobs).map((j) => j.id)).toEqual(["a-old", "a-new"]);
  });

  it("ignores a repo filter outside the project instead of emptying the board", async () => {
    const { result } = renderHook(() => useBoardFilters(), {
      wrapper: wrapperAt("/projects/id/p1/board?repo=%2Frepos%2Felsewhere&q=alpha"),
    });
    await waitFor(() => expect(result.current.scope.status).toBe("ready"));
    expect(result.current.repo).toBeNull();
    expect(result.current.process(jobs).map((j) => j.id)).toEqual(["a-old"]);
  });

  it("scopes jobs by their projectId, keeping jobs whose repository left the project", async () => {
    const owned = [
      makeJob({ id: "removed-repo", projectId: "p1", repo: "/repos/removed" }),
      makeJob({ id: "moved-away", projectId: "p2", repo: "/repos/a" }),
    ];
    const { result } = renderHook(() => useBoardFilters(), { wrapper: wrapperAt("/projects/id/p1/history") });
    await waitFor(() => expect(result.current.scope.status).toBe("ready"));
    expect(result.current.inScopeOnly(owned).map((j) => j.id)).toEqual(["removed-repo"]);
  });

  it("keeps the orchestrator off the board in every scope", async () => {
    const withForeman = [...jobs, makeJob({ id: "foreman", repo: "/repos/a", title: "Foreman", role: "coordinator" })];
    for (const path of ["/", "/projects/id/p1/board"]) {
      const { result } = renderHook(() => useBoardFilters(), { wrapper: wrapperAt(path) });
      await waitFor(() => expect(result.current.scope.status).toBe("ready"));
      expect(result.current.process(withForeman).map((j) => j.id)).not.toContain("foreman");
    }
  });

  it("writes filters to the URL without dropping the others", async () => {
    const { result } = renderHook(() => ({ filters: useBoardFilters(), location: useLocation() }), {
      wrapper: wrapperAt("/?q=fix&inspect=job-1"),
    });
    act(() => result.current.filters.setSort("alpha"));
    expect(new URLSearchParams(result.current.location.search).toString()).toBe("q=fix&inspect=job-1&sort=alpha");
    act(() => result.current.filters.setQuery(""));
    expect(new URLSearchParams(result.current.location.search).toString()).toBe("inspect=job-1&sort=alpha");
  });
});
