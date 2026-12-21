/* eslint-disable @typescript-eslint/no-explicit-any */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";

vi.mock("../../api/client", () => ({
  fetchProject: vi.fn(),
  fetchRepoSummary: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn() },
}));

import { fetchProject, fetchRepoSummary } from "../../api/client";
import { RepoOverview } from "../RepoOverview";

function summary(path: string, cost: number, jobs: number) {
  return {
    path,
    originUrl: null,
    baseBranch: "main",
    currentBranch: "main",
    platform: "github",
    recentJobs: [],
    activeJobCount: jobs,
    cost: { totalCostUsd: cost, totalJobs: jobs, totalTokens: jobs * 100 },
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchProject).mockResolvedValue({
    id: "project-1",
    name: "Payments",
    repoPaths: ["/repo/api", "/repo/web"],
  } as any);
  vi.mocked(fetchRepoSummary)
    .mockResolvedValueOnce(summary("/repo/api", 1, 1) as any)
    .mockResolvedValueOnce(summary("/repo/web", 2, 2) as any);
});

describe("RepoOverview", () => {
  it("aggregates every member repository without linking to the first implicitly", async () => {
    render(
      <MemoryRouter initialEntries={["/projects/id/project-1"]}>
        <Routes>
          <Route path="/projects/id/:projectId" element={<RepoOverview />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("$3.00")).toBeInTheDocument();
    expect(fetchRepoSummary).toHaveBeenCalledTimes(2);
    expect(fetchRepoSummary).toHaveBeenNthCalledWith(1, "/repo/api");
    expect(fetchRepoSummary).toHaveBeenNthCalledWith(2, "/repo/web");
    expect(screen.queryByRole("link", { name: "Details →" })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText("All repositories")).toHaveLength(1));
    expect(screen.queryByText("Structural Health")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
  });
  it("links View all and View cost to the repository the layout tabs open", async () => {
    render(
      <MemoryRouter initialEntries={["/projects/id/project-1"]}>
        <Routes>
          <Route path="/projects/id/:projectId" element={<Outlet context={{ tabRepoPath: "/repo/web" }} />}>
            <Route index element={<RepoOverview />} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("link", { name: "View web cost →" })).toHaveAttribute(
      "href",
      `/projects/id/project-1/repos/${encodeURIComponent("/repo/web")}/cost`,
    );
    expect(screen.getByRole("link", { name: "View all →" })).toHaveAttribute(
      "href",
      `/projects/id/project-1/repos/${encodeURIComponent("/repo/web")}/jobs`,
    );
  });
  it("guides the user to Project settings when no repositories are available", async () => {
    vi.mocked(fetchProject).mockResolvedValueOnce({
      id: "project-1",
      name: "Payments",
      repoPaths: [],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/project-1"]}>
        <Routes>
          <Route path="/projects/id/:projectId" element={<RepoOverview />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/This project has no repositories/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Project settings" })).toHaveAttribute(
      "href",
      "/projects/id/project-1/settings",
    );
  });

  it("shows parent and child lineage on recent jobs", async () => {
    vi.mocked(fetchProject).mockResolvedValueOnce({
      id: "project-1",
      name: "Payments",
      repoPaths: ["/repo/api"],
    } as any);
    vi.mocked(fetchRepoSummary).mockReset().mockResolvedValueOnce({
      ...summary("/repo/api", 1, 2),
      recentJobs: [
        { id: "child-1", title: "Fix tests", state: "running", createdAt: "2025-01-01T00:00:00Z", parentJobId: "parent-1" },
        { id: "parent-1", title: "Refactor auth", state: "review", createdAt: "2025-01-01T00:00:00Z", parentJobId: null },
      ],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/project-1"]}>
        <Routes>
          <Route path="/projects/id/:projectId" element={<RepoOverview />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Parent job:\s*Refactor auth/)).toBeInTheDocument();
    expect(screen.getByText("1 child job")).toBeInTheDocument();
  });

});

