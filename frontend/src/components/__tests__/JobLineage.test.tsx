import { describe, it, expect, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useStore } from "../../store";
import type { JobSummary } from "../../store";
import { JobLineage } from "../JobLineage";

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1", repo: "/repos/app", prompt: "p", state: "running", sessionCount: 1, baseRef: "main",
    worktreePath: null, branch: null, createdAt: "2025-01-01T00:00:00Z", updatedAt: "2025-01-01T00:00:00Z",
    completedAt: null, prUrl: null, ...overrides,
  };
}

beforeEach(() => useStore.setState({ jobs: {} }));

describe("JobLineage", () => {
  it("shows the parent title from the store and counts loaded children", () => {
    const parent = makeJob({ id: "parent", title: "Plan the migration" });
    const child = makeJob({ id: "child", parentJobId: "parent" });
    const sibling = makeJob({ id: "child-2", parentJobId: "parent" });
    useStore.setState({ jobs: { parent, child, "child-2": sibling } });

    const { rerender } = render(<MemoryRouter><JobLineage jobId="child" parentJobId="parent" linkParent /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("Parent job: Plan the migration");
    expect(screen.getByRole("link", { name: "Plan the migration" })).toHaveAttribute("href", "/jobs/parent");

    rerender(<MemoryRouter><JobLineage jobId="parent" /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("2 child jobs");
  });

  it("resolves lineage from caller-loaded jobs without double counting store children", () => {
    useStore.setState({ jobs: { a: makeJob({ id: "a", parentJobId: "root" }) } });
    const related = [
      { id: "root", title: "Board parent" },
      { id: "a", parentJobId: "root" },
      { id: "b", parentJobId: "root" },
    ];
    const { rerender } = render(<MemoryRouter><JobLineage jobId="root" related={related} /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("2 child jobs");

    rerender(<MemoryRouter><JobLineage jobId="b" parentJobId="root" related={related} /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("Parent job: Board parent");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("falls back to the parent id and renders nothing for standalone jobs", () => {
    const { rerender } = render(<MemoryRouter><JobLineage jobId="x" parentJobId="missing-parent" /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("Parent job: missing-parent");

    rerender(<MemoryRouter><JobLineage jobId="x" /></MemoryRouter>);
    expect(screen.queryByTestId("job-lineage")).not.toBeInTheDocument();
  });
});