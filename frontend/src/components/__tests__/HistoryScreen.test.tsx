/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render as rtlRender, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useStore } from "../../store";
import type { JobSummary } from "../../store";

vi.mock("../../api/client", () => ({
  fetchJobs: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/test", "/repos/other"] }] }),
}));

function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

import { fetchJobs } from "../../api/client";
import { HistoryScreen } from "../HistoryScreen";

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1",
    repo: "/repos/test",
    prompt: "Original archived task",
    state: "completed",
    sessionCount: 1, role: "worker", openDecisionCount: 0,
    baseRef: "main",
    worktreePath: null,
    branch: "fix/archived-task",
    createdAt: "2025-01-01T00:00:00Z",
    updatedAt: "2025-01-01T00:00:00Z",
    completedAt: "2025-01-02T00:00:00Z",
    archivedAt: "2025-01-03T00:00:00Z",
    resolution: "merged",
    prUrl: null,
    ...overrides,
  };
}

beforeEach(() => {
  vi.mocked(fetchJobs).mockReset();
  useStore.setState({
    jobs: {},
    approvals: {},
    logs: {},
    transcript: {},
    diffs: {},
  });
});

describe("HistoryScreen", () => {
  it("loads archived jobs on mount", async () => {
    vi.mocked(fetchJobs).mockResolvedValueOnce({ items: [makeJob()], cursor: null, hasMore: false } as any);

    render(
      <MemoryRouter>
        <HistoryScreen />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(fetchJobs).toHaveBeenCalledWith({ state: "review,completed,failed,canceled", limit: 100, archived: true });
    });
  });

  it("asks the server for the project and repo in scope", async () => {
    vi.mocked(fetchJobs).mockResolvedValue({ items: [], cursor: null, hasMore: false } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/p1/history?repo=%2Frepos%2Ftest"]}>
        <HistoryScreen />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(fetchJobs).toHaveBeenLastCalledWith({
        state: "review,completed,failed,canceled", limit: 100, archived: true, projectId: "p1", repo: "/repos/test",
      });
    });
  });

  it("does not render an unarchive action for archived jobs", async () => {
    vi.mocked(fetchJobs).mockResolvedValueOnce({ items: [makeJob()], cursor: null, hasMore: false } as any);

    render(
      <MemoryRouter>
        <HistoryScreen />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Original archived task")).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /unarchive/i })).not.toBeInTheDocument();
  });
});

describe("HistoryScreen paging and lineage", () => {
  it("requests the same terminal states when loading more history", async () => {
    vi.mocked(fetchJobs)
      .mockResolvedValueOnce({ items: [makeJob()], cursor: "next-page", hasMore: true } as any)
      .mockResolvedValueOnce({ items: [makeJob({ id: "job-2", prompt: "Older archived task" })], cursor: null, hasMore: false } as any);

    render(
      <MemoryRouter>
        <HistoryScreen />
      </MemoryRouter>,
    );

    const button = await screen.findByRole("button", { name: "Load more" });
    await act(async () => { fireEvent.click(button); });

    expect(fetchJobs).toHaveBeenLastCalledWith({ state: "review,completed,failed,canceled", limit: 50, cursor: "next-page", archived: true });
    expect(await screen.findByText("Older archived task")).toBeInTheDocument();
  });

  it("ignores a second Load more click while the first page is loading", async () => {
    let resolvePage: (value: any) => void = () => {};
    vi.mocked(fetchJobs)
      .mockResolvedValueOnce({ items: [makeJob()], cursor: "next-page", hasMore: true } as any)
      .mockImplementationOnce(() => new Promise((resolve) => { resolvePage = resolve; }));

    render(
      <MemoryRouter>
        <HistoryScreen />
      </MemoryRouter>,
    );

    const button = await screen.findByRole("button", { name: "Load more" });
    fireEvent.click(button);
    fireEvent.click(button);

    expect(fetchJobs).toHaveBeenCalledTimes(2);
    expect(await screen.findByRole("button", { name: "Loading..." })).toBeDisabled();

    await act(async () => { resolvePage({ items: [], cursor: null, hasMore: false }); });
    expect(fetchJobs).toHaveBeenCalledTimes(2);
  });

  it("renders only a window of rows when history is long", async () => {
    const descriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight");
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      get(this: HTMLElement) { return this.tagName === "MAIN" ? 600 : 96; },
    });
    try {
      const items = Array.from({ length: 300 }, (_, i) => makeJob({ id: `job-${i}`, prompt: `Archived task ${i}` }));
      vi.mocked(fetchJobs).mockResolvedValueOnce({ items, cursor: null, hasMore: false } as any);

      render(
        <MemoryRouter>
          <main>
            <HistoryScreen />
          </main>
        </MemoryRouter>,
      );

      await waitFor(() => expect(screen.getAllByText(/^Archived task \d+$/).length).toBeGreaterThan(0));
      const rendered = screen.getAllByText(/^Archived task \d+$/).length;
      expect(rendered).toBeLessThan(50);
      expect(screen.queryByText("Archived task 299")).not.toBeInTheDocument();
    } finally {
      if (descriptor) Object.defineProperty(HTMLElement.prototype, "offsetHeight", descriptor);
    }
  });

  it("shows the parent job of an archived child job", async () => {
    vi.mocked(fetchJobs).mockResolvedValueOnce({
      items: [makeJob(), makeJob({ id: "job-child", prompt: "Child task", parentJobId: "job-1", title: "Child title" })],
      cursor: null,
      hasMore: false,
    } as any);

    render(
      <MemoryRouter>
        <HistoryScreen />
      </MemoryRouter>,
    );

    const lineage = await screen.findAllByTestId("job-lineage");
    expect(lineage.map((node) => node.textContent)).toEqual(expect.arrayContaining([expect.stringMatching(/^1 child job started from this job/), expect.stringMatching(/^Parent job:/)]));
  });
});
