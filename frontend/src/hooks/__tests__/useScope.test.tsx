import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("../../api/client", () => ({ fetchProjects: vi.fn() }));

import { fetchProjects } from "../../api/client";
import { inScope, newJobPath, useScope } from "../useScope";

function wrapperAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

const project = { id: "p 1", name: "One", repoPaths: ["/repos/a", "/repos/b"] };

beforeEach(() => {
  vi.mocked(fetchProjects).mockReset();
});

describe("useScope", () => {
  it("is ready in the global scope without waiting for projects", () => {
    vi.mocked(fetchProjects).mockReturnValue(new Promise(() => {}));
    const { result } = renderHook(() => useScope(), { wrapper: wrapperAt("/history") });
    expect(result.current).toMatchObject({ projectId: null, status: "ready", view: "history", repoPaths: [] });
  });

  it("is loading until the project list arrives, then exposes the project's repos", async () => {
    let resolve: (value: unknown) => void = () => {};
    vi.mocked(fetchProjects).mockReturnValue(new Promise((r) => { resolve = r; }) as never);
    const { result } = renderHook(() => useScope(), { wrapper: wrapperAt("/projects/id/p%201/agents/job-1") });

    expect(result.current).toMatchObject({ projectId: "p 1", status: "loading", view: "agents", repoPaths: [] });
    resolve({ items: [project] });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.repoPaths).toEqual(["/repos/a", "/repos/b"]);
  });

  it("reports an unknown project as missing and a failed read as error", async () => {
    vi.mocked(fetchProjects).mockResolvedValue({ items: [project] } as never);
    const missing = renderHook(() => useScope(), { wrapper: wrapperAt("/projects/id/nope/board") });
    await waitFor(() => expect(missing.result.current.status).toBe("missing"));

    vi.mocked(fetchProjects).mockRejectedValue(new Error("down"));
    const failed = renderHook(() => useScope(), { wrapper: wrapperAt("/projects/id/p%201/board") });
    await waitFor(() => expect(failed.result.current.status).toBe("error"));
    expect(failed.result.current.repoPaths).toEqual([]);
  });
});

describe("newJobPath and inScope", () => {
  it("prefills the project and only a settled repository", () => {
    expect(newJobPath({ projectId: null, repoPaths: [] })).toBe("/jobs/new");
    expect(newJobPath({ projectId: "p1", repoPaths: ["/a", "/b"] })).toBe("/jobs/new?projectId=p1");
    expect(newJobPath({ projectId: "p1", repoPaths: ["/a"] })).toBe("/jobs/new?projectId=p1&repo=%2Fa");
    expect(newJobPath({ projectId: "p1", repoPaths: ["/a", "/b"] }, "/b")).toBe("/jobs/new?projectId=p1&repo=%2Fb");
  });

  it("limits a project scope to its repositories", () => {
    expect(inScope({ repo: "/x" }, { projectId: null, repoPaths: [] })).toBe(true);
    expect(inScope({ repo: "/a" }, { projectId: "p1", repoPaths: ["/a"] })).toBe(true);
    expect(inScope({ repo: "/x" }, { projectId: "p1", repoPaths: ["/a"] })).toBe(false);
    expect(inScope({ repo: null }, { projectId: "p1", repoPaths: ["/a"] })).toBe(false);
  });

  it("uses the job's persisted project, not current repository membership", () => {
    // Repository removed from p1: the job still belongs to p1.
    expect(inScope({ projectId: "p1", repo: "/gone" }, { projectId: "p1", repoPaths: ["/a"] })).toBe(true);
    // Repository moved to p2: the old p1 job must not appear on p2.
    expect(inScope({ projectId: "p1", repo: "/a" }, { projectId: "p2", repoPaths: ["/a"] })).toBe(false);
  });
});
