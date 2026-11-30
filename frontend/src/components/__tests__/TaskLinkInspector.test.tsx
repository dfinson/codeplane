import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import type { TaskLinkInspection, TaskLinkResponse } from "../../api/types";
import { useStore } from "../../store";

vi.mock("../../api/client", () => ({
  fetchTaskLinkInspection: vi.fn(),
  fetchProjectTaskLinks: vi.fn(),
  startTaskLink: vi.fn(),
}));

import { fetchProjectTaskLinks, fetchTaskLinkInspection } from "../../api/client";
import { TaskLinkInspector } from "../TaskLinkInspector";

const now = "2026-11-16T10:00:00Z";

function link(id: string, dependsOn: string[], extra: Partial<TaskLinkResponse> = {}): TaskLinkResponse {
  return {
    id, projectId: "project-1", repoPath: "/repo", storyNodeId: `story-${id}`, dependsOn, chainRootId: "root",
    state: "ready", jobId: null, trackerLinkId: null, trackerTicketRef: null, promptOverride: null, epicId: null,
    outputRoutes: [], createdAt: now, updatedAt: now, ...extra,
  };
}

function inspection(task: TaskLinkResponse): TaskLinkInspection {
  return {
    task, prompt: `Prompt for ${task.id}`, promptSource: "stored_override", dependencies: [], canStart: false,
    disabledReason: null, pendingApprovalIds: [], requiresChainApproval: false, sdk: "copilot", model: null,
    preset: "supervised", mode: "standard", recipeRevisionId: null,
  };
}

// Diamond: root -> (left, right) -> join, plus an unrelated chain member that must be excluded.
const links = [
  link("join", ["left", "right"]),
  link("right", ["root"], { createdAt: "2026-11-16T10:02:00Z" }),
  link("left", ["root"], { createdAt: "2026-11-16T10:01:00Z", state: "running", jobId: "left-job" }),
  link("root", [], { state: "completed" }),
  link("other", [], { chainRootId: "other" }),
];

function renderInspector(taskId: string) {
  return render(<MemoryRouter initialEntries={[`/projects/id/project-1/board/task/${taskId}`]}><Routes>
    <Route path="/projects/id/:projectId/board/task/:taskLinkId" element={<InspectorFromParams />} />
  </Routes></MemoryRouter>);
}

function InspectorFromParams() {
  const { projectId, taskLinkId } = useParams();
  return <TaskLinkInspector projectId={projectId!} taskId={taskLinkId!} />;
}

beforeEach(() => {
  vi.resetAllMocks();
  useStore.setState({ taskLinkInspections: {}, taskLinkVersions: {}, connectionStatus: "connected" });
  vi.mocked(fetchProjectTaskLinks).mockResolvedValue({ items: links });
  vi.mocked(fetchTaskLinkInspection).mockImplementation(async (_project, taskId) =>
    inspection(links.find((value) => value.id === taskId)!));
});

it("orders the whole chain by dependency level and marks the inspected task", async () => {
  renderInspector("left");
  const chain = await screen.findByRole("region", { name: "Task chain" });
  const items = within(chain).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    expect.stringContaining("story-root"),
    expect.stringContaining("story-left (this task)"),
    expect.stringContaining("story-right"),
    expect.stringContaining("story-join"),
  ]);
  expect(items[0]).toHaveTextContent("Level 1");
  expect(items[1]).toHaveAttribute("aria-current", "step");
  expect(items[3]).toHaveTextContent("Level 3");
  expect(within(chain).queryByText("story-other")).not.toBeInTheDocument();
  expect(within(items[1]!).getByRole("link", { name: "Open Job" })).toHaveAttribute("href", "/jobs/left-job");
  expect(within(chain).getByText(/4 tasks share chain root story-root/)).toBeInTheDocument();
});

it("lists the tasks the inspected task unblocks and navigates to them", async () => {
  renderInspector("root");
  const unblocks = await screen.findByRole("region", { name: "Unblocks" });
  expect(within(unblocks).getAllByRole("link").map((value) => value.textContent)).toEqual(["story-right", "story-left"]);
  fireEvent.click(within(unblocks).getByRole("link", { name: "story-left" }));
  await screen.findByText("Prompt for left");
  expect(fetchTaskLinkInspection).toHaveBeenLastCalledWith("project-1", "left");
});

it("says when a task stands alone and nothing waits on it", async () => {
  vi.mocked(fetchTaskLinkInspection).mockResolvedValue(inspection(links[4]!));
  renderInspector("other");
  const chain = await screen.findByRole("region", { name: "Task chain" });
  expect(chain).toHaveTextContent("This task is not part of a multi-task chain.");
  expect(screen.getByRole("region", { name: "Unblocks" })).toHaveTextContent("No task waits on this one.");
});

it("reports a chain read failure without hiding the inspection", async () => {
  vi.mocked(fetchProjectTaskLinks).mockRejectedValue(new Error("chain offline"));
  renderInspector("left");
  expect(await screen.findByText(/Unable to read the task chain: Error: chain offline/)).toBeInTheDocument();
  expect(screen.getByText("Prompt for left")).toBeInTheDocument();
});

it("keeps Start usable while a live task-link update refetches in the background", async () => {
  const startable = { ...inspection(links[3]!), canStart: true };
  let resolveRefetch: (value: TaskLinkInspection) => void = () => {};
  vi.mocked(fetchTaskLinkInspection)
    .mockResolvedValueOnce(startable)
    .mockImplementationOnce(() => new Promise((resolve) => { resolveRefetch = resolve; }));
  renderInspector("root");
  const start = await screen.findByRole("button", { name: "Start inspected task" });
  await waitFor(() => expect(start).toBeEnabled());
  act(() => useStore.setState({ taskLinkVersions: { "project-1": 1 } }));
  await waitFor(() => expect(fetchTaskLinkInspection).toHaveBeenCalledTimes(2));
  expect(start).toBeEnabled();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  await act(async () => resolveRefetch(startable));
});

it("shows loading again for an explicit eligibility refresh", async () => {
  vi.mocked(fetchTaskLinkInspection)
    .mockResolvedValueOnce({ ...inspection(links[3]!), canStart: true })
    .mockImplementationOnce(() => new Promise(() => {}));
  renderInspector("root");
  await waitFor(() => expect(screen.getByRole("button", { name: "Start inspected task" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Refresh eligibility" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Reading exact task and Start eligibility");
  expect(screen.getByRole("button", { name: "Start inspected task" })).toBeDisabled();
});
