import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useStore } from "../../store";
import type { JobSummary } from "../../store";
import { JobLineage } from "../JobLineage";

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1", repo: "/repos/app", prompt: "p", state: "running", sessionCount: 1, role: "worker", openDecisionCount: 0, baseRef: "main",
    worktreePath: null, branch: null, createdAt: "2025-01-01T00:00:00Z", updatedAt: "2025-01-01T00:00:00Z",
    completedAt: null, prUrl: null, ...overrides,
  };
}

beforeEach(() => useStore.setState({ jobs: {} }));
afterEach(() => vi.unstubAllGlobals());

describe("JobLineage", () => {
  it("shows the parent title from the store and counts loaded children", () => {
    const parent = makeJob({ id: "parent", title: "Plan the migration" });
    const child = makeJob({ id: "child", parentJobId: "parent" });
    const sibling = makeJob({ id: "child-2", parentJobId: "parent" });
    useStore.setState({ jobs: { parent, child, "child-2": sibling } });

    const { rerender } = render(<MemoryRouter><JobLineage jobId="child" parentJobId="parent" interactive /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("Parent job: Plan the migration");
    expect(screen.getByRole("link", { name: "Plan the migration" })).toHaveAttribute("href", "/jobs/parent");

    rerender(<MemoryRouter><JobLineage jobId="parent" /></MemoryRouter>);
    expect(screen.getByTestId("job-lineage")).toHaveTextContent("2 child jobs");
  });

  it("explains the child count to keyboard users on focus", async () => {
    useStore.setState({ jobs: { parent: makeJob({ id: "parent" }), child: makeJob({ id: "child", parentJobId: "parent" }) } });
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
    render(<MemoryRouter><JobLineage jobId="parent" interactive /></MemoryRouter>);

    const badge = screen.getByText("1 child job");
    expect(badge).toHaveAttribute("tabindex", "0");
    act(() => badge.focus());
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Child jobs started from this job that are loaded in this view");
  });

  it("adds no focus stop or link inside an interactive row and keeps the hint in the accessible name", () => {
    useStore.setState({ jobs: { parent: makeJob({ id: "parent" }), child: makeJob({ id: "child", parentJobId: "parent" }) } });
    const { container } = render(
      <MemoryRouter>
        <button type="button"><JobLineage jobId="parent" /></button>
        <button type="button"><JobLineage jobId="child" parentJobId="parent" /></button>
      </MemoryRouter>,
    );

    expect(container.querySelector("button [tabindex]")).toBeNull();
    expect(container.querySelector("button a")).toBeNull();
    expect(screen.getByRole("button", { name: /1 child job started from this job and loaded in this view/ })).toBeInTheDocument();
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