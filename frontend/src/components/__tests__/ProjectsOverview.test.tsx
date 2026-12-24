/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { renderWithQuery } from "../../test/renderWithQuery";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("../../api/client", () => ({
  fetchProjectsSummary: vi.fn(),
  createProject: vi.fn(),
  registerRepo: vi.fn(),
  createRepo: vi.fn(),
  unregisterRepo: vi.fn(),
  browseDirectories: vi.fn(),
  pickFolder: vi.fn(),
}));

import { fetchProjectsSummary, createProject, browseDirectories, pickFolder } from "../../api/client";
import { ProjectsOverview } from "../ProjectsOverview";

function makeSummary(overrides: Partial<any> = {}) {
  return {
    id: "proj-1",
    name: "My Project",
    repoPaths: ["/repos/my-project"],
    activeJobCount: 0,
    awaitingInputCount: 0,
    failedCount: 0,
    lastActivityAt: null,
    ...overrides,
  };
}

beforeEach(() => {
  vi.mocked(fetchProjectsSummary).mockReset();
  vi.mocked(createProject).mockReset();
  vi.mocked(pickFolder).mockReset();
  vi.mocked(pickFolder).mockResolvedValue({ path: "/home/user/new-repo", isGitRepo: true });
  vi.mocked(browseDirectories).mockReset();
  vi.mocked(browseDirectories).mockResolvedValue({
    current: "/home/user",
    parent: null,
    items: [{ name: "new-repo", path: "/home/user/new-repo", isGitRepo: true }],
  });
});

describe("ProjectsOverview", () => {
  it("renders a card for a zero-job project with a 'No jobs yet' affordance", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [makeSummary()],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("My Project")).toBeInTheDocument());
    expect(screen.getByText("No jobs yet")).toBeInTheDocument();
  });

  it("renders a card per project with bucketed counts", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [
        makeSummary({ id: "proj-1", name: "Alpha", activeJobCount: 2, awaitingInputCount: 1, failedCount: 3 }),
        makeSummary({ id: "proj-2", name: "Beta" }),
      ],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());
    expect(screen.getByText("Beta")).toBeInTheDocument();
    const alphaCard = screen.getByRole("button", { name: "Open Alpha" }).closest("article");
    expect(alphaCard).not.toBeNull();
    expect(within(alphaCard!).getByText("2 active")).toBeInTheDocument();
    expect(within(alphaCard!).getByText("1 awaiting review or input")).toBeInTheDocument();
    expect(within(alphaCard!).getByText("3 failed")).toBeInTheDocument();
  });

  it("opens a Project card on its board", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [makeSummary()],
    } as any);

    renderWithQuery(
      <MemoryRouter initialEntries={["/projects"]}>
        <Routes>
          <Route path="/projects" element={<ProjectsOverview />} />
          <Route path="/projects/id/:projectId/board" element={<div>Project board</div>} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /My Project/i }));
    expect(await screen.findByText("Project board")).toBeInTheDocument();
  });

  it("fetches the summary exactly once on mount, not per project (batch call)", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [makeSummary({ id: "proj-1" }), makeSummary({ id: "proj-2" }), makeSummary({ id: "proj-3" })],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(fetchProjectsSummary).toHaveBeenCalledTimes(1));
  });

  it("refreshes counts automatically and retains data if a later refresh fails", async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(fetchProjectsSummary)
        .mockResolvedValueOnce({ items: [makeSummary({ name: "Alpha", failedCount: 1 })] })
        .mockResolvedValueOnce({ items: [makeSummary({ name: "Alpha", failedCount: 2 })] })
        .mockRejectedValueOnce(new Error("offline"));
      renderWithQuery(<MemoryRouter><ProjectsOverview /></MemoryRouter>);
      await act(async () => {});
      expect(screen.getByRole("button", { name: "1 failed" })).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
      expect(screen.getByRole("button", { name: "2 failed" })).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
      expect(screen.getByRole("button", { name: "2 failed" })).toBeInTheDocument();
      expect(screen.getByRole("alert")).toHaveTextContent("Displayed counts may be out of date");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows an empty state when there are no projects", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({ items: [] } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("No Projects registered")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: /New Project/i })).toBeInTheDocument();
  });

  it("shows an error state with Retry instead of the empty state when loading fails", async () => {
    vi.mocked(fetchProjectsSummary).mockRejectedValueOnce(new Error("boom"));

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Could not load Projects")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("No Projects registered")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry/i })).toBeInTheDocument();
  });

  it("retries the load and renders projects after a failed load", async () => {
    vi.mocked(fetchProjectsSummary)
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce({ items: [makeSummary({ id: "proj-1", name: "Alpha" })] } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Retry/i }));

    expect(await screen.findByText("Alpha")).toBeInTheDocument();
    expect(screen.queryByText("Could not load Projects")).not.toBeInTheDocument();
    expect(fetchProjectsSummary).toHaveBeenCalledTimes(2);
  });

  it("opens the Create Project dialog and creates a project from the empty-state CTA", async () => {
    vi.mocked(fetchProjectsSummary)
      .mockResolvedValueOnce({ items: [] } as any)
      .mockResolvedValueOnce({ items: [makeSummary({ id: "proj-1", name: "New Project" })] } as any);
    vi.mocked(createProject).mockResolvedValueOnce({
      id: "proj-1",
      name: "New Project",
      repoPaths: ["/home/user/new-repo"],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("No Projects registered")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /New Project/i }));

    fireEvent.click(await screen.findByRole("button", { name: "Add existing folder…" }));
    await screen.findByText("/home/user/new-repo");
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "New Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    await waitFor(() =>
      expect(createProject).toHaveBeenCalledWith({
        name: "New Project",
        repoPaths: ["/home/user/new-repo"],
      }),
    );
  });

  it("shows a persistent New Project action in the header when projects already exist", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [makeSummary({ id: "proj-1", name: "Alpha" })],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: /New Project/i })).toBeInTheDocument();
  });

  it("filters cards by a partial, case-insensitive name match", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [
        makeSummary({ id: "proj-1", name: "Alpha" }),
        makeSummary({ id: "proj-2", name: "Beta" }),
      ],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());
    expect(screen.getByText("Beta")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Filter projects"), { target: { value: "alp" } });

    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.queryByText("Beta")).not.toBeInTheDocument();
  });

  it("shows a no-matches empty state when the filter matches nothing", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [makeSummary({ id: "proj-1", name: "Alpha" })],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Filter projects"), { target: { value: "zzz" } });

    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
    expect(screen.getByText('No Projects match "zzz"')).toBeInTheDocument();
  });

  it("shows separate project attention totals and filters cards by status", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [
        makeSummary({ id: "proj-1", name: "Alpha", awaitingInputCount: 2, failedCount: 1 }),
        makeSummary({ id: "proj-2", name: "Beta", activeJobCount: 3, awaitingInputCount: 0, failedCount: 3 }),
      ],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "2 awaiting review or input" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "4 failed" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "3 active" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "4 failed" }));
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText("Beta")).toBeInTheDocument();
  });

  it("filters the overview to projects that need a response", async () => {
    vi.mocked(fetchProjectsSummary).mockResolvedValueOnce({
      items: [
        makeSummary({ id: "proj-1", name: "Alpha", awaitingInputCount: 1 }),
        makeSummary({ id: "proj-2", name: "Beta", awaitingInputCount: 0 }),
      ],
    } as any);

    renderWithQuery(
      <MemoryRouter>
        <ProjectsOverview />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Alpha")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "1 awaiting review or input" }));
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.queryByText("Beta")).not.toBeInTheDocument();
  });
});

