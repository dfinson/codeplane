import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { JobSummary } from "../../store";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn().mockResolvedValue({ items: [] }),
}));
vi.mock("../../hooks/useJobCardProps", () => ({
  useJobCardProps: () => ({ onOpen: () => {}, identityOf: () => ({ project: null, repo: null }), decisionOf: () => undefined }),
}));
vi.mock("../JobCard", () => ({
  JobCard: ({ job }: { job: JobSummary }) => <article>{job.title}</article>,
}));

import { MobileJobList } from "../MobileJobList";

function renderList() {
  return renderWithQuery(
    <MemoryRouter initialEntries={["/"]}>
      <MobileJobList />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useStore.setState({ jobs: { waiting: makeJob({ id: "waiting", title: "Needs sign-off", state: "review" }) } });
});

describe("MobileJobList", () => {
  it("opens on the first tab that has jobs instead of an empty In Progress tab", () => {
    renderList();

    expect(screen.getByRole("button", { name: "Awaiting Input, 1 job" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Needs sign-off")).toBeInTheDocument();
  });

  it("shows a count on every tab that has jobs, like the desktop columns", () => {
    useStore.setState({
      jobs: {
        waiting: makeJob({ id: "waiting", title: "Needs sign-off", state: "review" }),
        a: makeJob({ id: "a", title: "Broke A", state: "failed" }),
        b: makeJob({ id: "b", title: "Broke B", state: "failed" }),
      },
    });
    renderList();

    expect(screen.getByRole("button", { name: "In Progress" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Awaiting Input, 1 job" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Failed, 2 jobs" })).toBeInTheDocument();
  });

  it("keeps the tab the user picks when other tabs fill up", () => {
    renderList();

    fireEvent.click(screen.getByRole("button", { name: "In Progress" }));
    expect(screen.getByText("No jobs running")).toBeInTheDocument();

    act(() => useStore.setState({ jobs: { broken: makeJob({ id: "broken", title: "Broke", state: "failed" }) } }));
    expect(screen.getByRole("button", { name: "In Progress" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("No jobs running")).toBeInTheDocument();
  });
});
