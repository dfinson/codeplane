import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { renderWithQuery } from "../../test/renderWithQuery";
import { GLOBAL_PROJECT_ID } from "../../lib/jobRole";

vi.mock("../../api/client", () => ({
  fetchJobs: vi.fn().mockResolvedValue({ items: [], cursor: null, hasMore: false }),
  startProjectCoordinator: vi.fn(),
  startGlobalOrchestrator: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [] }),
}));
vi.mock("../OrchestratorView", () => ({
  OrchestratorView: ({ jobId }: { jobId: string }) => <p>conversation {jobId}</p>,
}));

import { OrchestratorLauncher } from "../OrchestratorLauncher";

function renderAt(path: string) {
  renderWithQuery(
    <MemoryRouter initialEntries={[path]}>
      <OrchestratorLauncher />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useStore.setState({
    jobs: { boss: makeJob({ id: "boss", role: "coordinator", state: "running", projectId: GLOBAL_PROJECT_ID }) },
    terminalDrawerOpen: false,
    connectionStatus: "connected",
  });
});

describe("OrchestratorLauncher", () => {
  it("opens the scope's orchestrator conversation in a panel", async () => {
    renderAt("/");
    fireEvent.click(screen.getByRole("button", { name: /Open the CodePlane orchestrator/ }));
    expect(await screen.findByText("conversation boss")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open as a full page" })).toHaveAttribute("href", "/chat/boss");
  });

  it("is hidden on the full-page chat", () => {
    renderAt("/chat");
    expect(screen.queryByRole("button", { name: /Open the/ })).not.toBeInTheDocument();
  });

  it("is hidden on a job detail page", () => {
    renderAt("/jobs/job-1");
    expect(screen.queryByRole("button", { name: /Open the/ })).not.toBeInTheDocument();
  });
});
