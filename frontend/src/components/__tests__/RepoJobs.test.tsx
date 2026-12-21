/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("../../api/client", () => ({
  fetchAnalyticsJobs: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn() },
}));

import { fetchAnalyticsJobs } from "../../api/client";
import { RepoJobs } from "../RepoJobs";

describe("RepoJobs", () => {
  it("links each child row to its parent job and counts children", async () => {
    vi.mocked(fetchAnalyticsJobs).mockResolvedValue({
      jobs: [
        { job_id: "child-1", title: "Fix tests", status: "running", parent_job_id: "parent-1" },
        { job_id: "parent-1", title: "Refactor auth", status: "review", parent_job_id: null },
      ],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/p1/repos/%2Frepo%2Fapi/jobs"]}>
        <Routes>
          <Route path="/projects/id/:projectId/repos/:repoPath/jobs" element={<RepoJobs />} />
        </Routes>
      </MemoryRouter>,
    );

    const lineageLinks = await screen.findAllByRole("link", { name: "Refactor auth" });
    expect(lineageLinks.some((link) => link.closest("[data-testid='job-lineage']"))).toBe(true);
    expect(lineageLinks.every((link) => link.getAttribute("href") === "/jobs/parent-1")).toBe(true);
    expect(screen.getByText("1 child job")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
  });
});
