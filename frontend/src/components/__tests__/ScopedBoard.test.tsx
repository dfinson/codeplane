import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import type { TaskLinkResponse } from "../../api/types";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchOpenTaskLinks: vi.fn(),
  startTaskLink: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/a", "/repos/b"] }] }),
}));
vi.mock("../DashboardScreen", () => ({
  DashboardScreen: ({ plannedCards, plannedCount }: { plannedCards: ReactNode; plannedCount: number }) => (
    <section aria-label="board" data-count={plannedCount}>{plannedCards}</section>
  ),
}));
vi.mock("../TaskLinkCard", () => ({
  TaskLinkCard: ({ taskLink }: { taskLink: TaskLinkResponse }) => <article>{taskLink.promptOverride}</article>,
}));
vi.mock("../TaskLinkInspector", () => ({ TaskLinkInspector: () => <p>inspector</p> }));

import { fetchOpenTaskLinks } from "../../api/client";
import { ScopedBoard } from "../ScopedBoard";

function taskLink(id: string, repoPath: string, prompt: string): TaskLinkResponse {
  return { id, projectId: "p1", repoPath, storyNodeId: null, promptOverride: prompt } as TaskLinkResponse;
}

function LocationProbe() {
  const { pathname, search } = useLocation();
  return <output aria-label="location">{pathname + search}</output>;
}

function renderAt(path: string) {
  return renderWithQuery(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/" element={<ScopedBoard />} />
        <Route path="/projects/id/:projectId/board" element={<ScopedBoard />} />
        <Route path="/projects/id/:projectId/board/task/:taskLinkId" element={<ScopedBoard />} />
      </Routes>
      <LocationProbe />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.mocked(fetchOpenTaskLinks).mockReset();
});

describe("ScopedBoard", () => {
  it("applies the repo and search filters to planned cards", async () => {
    vi.mocked(fetchOpenTaskLinks).mockResolvedValue({
      items: [taskLink("t1", "/repos/a", "Write docs"), taskLink("t2", "/repos/a", "Fix login"), taskLink("t3", "/repos/b", "Write tests")],
    } as never);
    renderAt("/projects/id/p1/board?repo=%2Frepos%2Fa&q=write");

    expect(await screen.findByText("Write docs")).toBeInTheDocument();
    expect(screen.queryByText("Fix login")).not.toBeInTheDocument();
    expect(screen.queryByText("Write tests")).not.toBeInTheDocument();
    expect(screen.getByLabelText("board")).toHaveAttribute("data-count", "1");
    expect(fetchOpenTaskLinks).toHaveBeenCalledWith("p1");
  });

  it("shows an error with Retry when planned tasks fail to load", async () => {
    vi.mocked(fetchOpenTaskLinks)
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValueOnce({ items: [taskLink("t1", "/repos/a", "Recovered")] } as never);
    renderAt("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("Planned tasks could not be loaded.");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Recovered")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the board filters when the task inspector closes", async () => {
    vi.mocked(fetchOpenTaskLinks).mockResolvedValue({ items: [] } as never);
    renderAt("/projects/id/p1/board/task/t1?q=docs&sort=alpha");

    fireEvent.click(await screen.findByRole("button", { name: "Close" }));
    await waitFor(() =>
      expect(screen.getByLabelText("location")).toHaveTextContent("/projects/id/p1/board?q=docs&sort=alpha"),
    );
  });
});
