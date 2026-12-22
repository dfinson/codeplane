import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchJobs: vi.fn(),
  startProjectCoordinator: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/alpha"] }] }),
}));
vi.mock("../JobDetailScreen", () => ({
  JobDetailScreen: ({ embeddedJobId }: { embeddedJobId?: string }) => <p>embedded view of {embeddedJobId}</p>,
}));
vi.mock("../OrchestratorView", () => ({
  OrchestratorView: ({ jobId }: { jobId: string }) => <p>conversation with {jobId}</p>,
}));

import { fetchJobs } from "../../api/client";
import { AgentsScreen } from "../AgentsScreen";

function renderAt(path: string) {
  renderWithQuery(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/agents/:jobId?" element={<AgentsScreen />} />
        <Route path="/projects/id/:projectId/agents/:jobId?" element={<AgentsScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.mocked(fetchJobs).mockReset();
  useStore.setState({ jobs: {}, connectionStatus: "connected" });
});

describe("AgentsScreen", () => {
  it("lists in-scope sessions with the coordinator first and live sessions before finished ones", async () => {
    vi.mocked(fetchJobs).mockResolvedValue({
      items: [
        makeJob({ id: "done", title: "Finished", state: "completed", updatedAt: "2025-03-01T00:00:00Z" }),
        makeJob({ id: "live", title: "Working", state: "running", updatedAt: "2025-01-01T00:00:00Z" }),
        makeJob({ id: "boss", title: "Foreman", role: "coordinator", state: "running", projectId: "p1" }),
        makeJob({ id: "child", title: "Child", parentJobId: "live" }),
        makeJob({ id: "other", title: "Elsewhere", repo: "/repos/zzz" }),
      ],
      cursor: null,
      hasMore: false,
    } as never);
    renderAt("/projects/id/p1/agents");

    const list = await screen.findByRole("complementary", { name: "Agent sessions" });
    await screen.findByText("Finished");
    const titles = [...list.querySelectorAll("a")].map((a) => a.textContent ?? "");
    expect(titles.map((t) => t.match(/^(Foreman|Working|Finished)/)?.[0])).toEqual(["Foreman", "Working", "Finished"]);
    expect(screen.queryByText("Child")).not.toBeInTheDocument();
    expect(screen.queryByText("Elsewhere")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Orchestrator (running)" })).toBeInTheDocument();
  });

  it("shows a load failure with Retry", async () => {
    vi.mocked(fetchJobs)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ items: [makeJob({ title: "Back online" })], cursor: null, hasMore: false } as never);
    renderAt("/agents");

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load sessions: offline");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Back online")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("opens the selected session in the pane", async () => {
    vi.mocked(fetchJobs).mockResolvedValue({ items: [makeJob()], cursor: null, hasMore: false } as never);
    renderAt("/agents/job-1");
    expect(await screen.findByText("embedded view of job-1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open full page/ })).toHaveAttribute("href", "/jobs/job-1");
  });

  it("shows a parked orchestrator as ready to talk and opens it as a conversation", async () => {
    vi.mocked(fetchJobs).mockResolvedValue({
      items: [makeJob({ id: "boss", title: "One orchestrator", role: "coordinator", state: "review", projectId: "p1" })],
      cursor: null,
      hasMore: false,
    } as never);
    renderAt("/projects/id/p1/agents/boss");

    expect(await screen.findByText("conversation with boss")).toBeInTheDocument();
    const list = screen.getByRole("complementary", { name: "Agent sessions" });
    expect(list).toHaveTextContent("Ready");
    expect(list).not.toHaveTextContent("In Review");
    expect(screen.queryByRole("link", { name: /Open full page/ })).not.toBeInTheDocument();
  });
});
