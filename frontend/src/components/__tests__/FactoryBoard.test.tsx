import { beforeEach, describe, it, expect, vi } from "vitest";
import { act, fireEvent, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beginJobRead, useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { renderWithQuery } from "../../test/renderWithQuery";
import { KanbanBoard } from "../KanbanBoard";
import { MobileJobList } from "../MobileJobList";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn().mockResolvedValue({ items: [] }),
}));
vi.mock("../../hooks/useJobCardProps", () => ({
  useJobCardProps: () => ({ onOpen: () => {}, identityOf: () => ({ project: null, repo: null }), decisionOf: () => undefined }),
}));

const factory = { sourceId: "one", sourceName: "Kit", workflowId: "ship", workflowName: "Ship",
  phases: ["design", "build", "review"], phase: "review", revision: "rev", inferred: false };
const waiting = makeJob({ id: "one", title: "Waiting", state: "waiting_for_approval", openDecisionCount: 1, factory });

beforeEach(() => useStore.setState({ jobs: {
  one: waiting,
  two: makeJob({ id: "two", title: "Ordinary", state: "failed" }),
  three: makeJob({ id: "three", title: "Uncertain", state: "running", factory: { ...factory, phase: null } }),
  four: makeJob({ id: "four", title: "Different", state: "running", factory: { ...factory, workflowId: "fix", workflowName: "Fix" } }),
  five: makeJob({ id: "five", title: "Archived", state: "running", archivedAt: "2026-01-01" }),
} }));

describe.each([KanbanBoard, MobileJobList])("Factory view", (Board) => {
  it("moves only the phase on live repair, keeps other jobs and plans, rejects stale hydration", () => {
    renderWithQuery(<MemoryRouter initialEntries={["/?workflow=one:ship"]}>
      <Board inProgressPrepend={<span>Plan</span>} inProgressPrependCount={1} />
    </MemoryRouter>);
    fireEvent.click(screen.getByRole("button", {name: "Factory"}));
    expect(screen.getByRole("combobox", {name: "Factory workflow"})).toBeInTheDocument();
    expect(within(screen.getByRole("region", {name: "review"})).getByText("Waiting")).toBeInTheDocument();
    const read = beginJobRead();
    act(() => {
      useStore.getState().dispatchSSEEvent("factory.phase", {jobId: "one", factory: {...factory, phase: "build"}});
      useStore.getState().upsertJobs([waiting], read);
    });
    expect(within(screen.getByRole("region", {name: "build"})).getByText("Waiting")).toBeInTheDocument();
    expect(useStore.getState().jobs.one).toMatchObject({state: "waiting_for_approval", openDecisionCount: 1});
    for (const title of ["Ordinary", "Different", "Uncertain", "Plan"]) expect(screen.getByText(title)).toBeInTheDocument();
    expect(screen.queryByText("Archived")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", {name: "Standard"}));
    expect(screen.getByText("Plan")).toBeInTheDocument();
  });
});
