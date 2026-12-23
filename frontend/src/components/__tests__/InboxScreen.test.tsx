import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { InboxItem } from "../../api/types";
import { useStore } from "../../store";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchInbox: vi.fn(),
  resumeJob: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/a"] }] }),
}));
vi.mock("../CuratedFeed", () => ({ InlineApprovalCard: () => <p>approval card</p> }));

import { fetchInbox } from "../../api/client";
import { InboxScreen } from "../InboxScreen";

function item(overrides: Partial<InboxItem>): InboxItem {
  return { id: "i", kind: "decision", title: "Item", createdAt: "2025-01-01T00:00:00Z", ...overrides } as InboxItem;
}

function renderAt(path: string) {
  renderWithQuery(<MemoryRouter initialEntries={[path]}><InboxScreen /></MemoryRouter>);
}

beforeEach(() => {
  vi.mocked(fetchInbox).mockReset();
  useStore.setState({ approvals: {} });
});

describe("InboxScreen", () => {
  it("reads the project's inbox and groups items oldest first", async () => {
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [
        item({ id: "d2", title: "Newer decision", createdAt: "2025-02-01T00:00:00Z" }),
        item({ id: "d1", title: "Older decision", createdAt: "2025-01-01T00:00:00Z" }),
        item({ id: "f", title: "Orchestrator asks", fromCoordinator: true }),
        item({ id: "pr", kind: "checks_failed", title: "Checks failed", prUrl: "https://example.test/pr/1" }),
        item({ id: "x", kind: "interrupted", title: "Interrupted run" }),
        item({ id: "o", kind: "failed", title: "Failed: Coordinator", fromCoordinator: true }),
      ],
    } as never);
    renderAt("/projects/id/p1/inbox");

    expect(await screen.findByText("Decisions")).toBeInTheDocument();
    expect(screen.getAllByText("2 to answer").length).toBeGreaterThan(0);
    expect(fetchInbox).toHaveBeenCalledWith("p1");
    const decisions = screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(decisions.indexOf("Older decision")).toBeLessThan(decisions.indexOf("Newer decision"));
    expect(screen.getByText("Orchestrator requests")).toBeInTheDocument();
    expect(screen.getByText("1 to answer")).toBeInTheDocument();
    expect(screen.getByText("1 need you")).toBeInTheDocument();
    expect(screen.getByText("2 jobs")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\(\d+\)/);
    expect(screen.getByText("Orchestrator")).toBeInTheDocument();
    expect(screen.getByText("6 items, oldest first within each group")).toBeInTheDocument();
  });

  it("answers a decision in place when the store holds it", async () => {
    useStore.setState({ approvals: { dec1: { id: "dec1" } as never } });
    vi.mocked(fetchInbox).mockResolvedValue({ items: [item({ id: "d", decisionId: "dec1", jobId: "job-1" })] } as never);
    renderAt("/inbox");

    expect(await screen.findByText("approval card")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open session" })).not.toBeInTheDocument();
  });

  it("answers a policy decision in place without loading the session", async () => {
    const detail = JSON.stringify({
      kind: "policy_action",
      reason_code: "incomplete_evidence",
      reason_text: "The safety check could not gather enough evidence to clear this action on its own.",
      fields: { command: "git push", context: "Native tool: powershell; permission kind: shell" },
    });
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [item({ id: "d", decisionId: "dec2", jobId: "job-1", title: "The safety check could not gather enough evidence to clear this action on its own.", detail })],
    } as never);
    renderAt("/inbox");

    expect(await screen.findByRole("heading", { name: "Run git push?" })).toBeInTheDocument();
    expect(screen.getByText("approval card")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open session" })).not.toBeInTheDocument();
  });

  it("answers any decision in place, not only policy actions", async () => {
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [item({ id: "d", decisionId: "dec3", jobId: "job-1", title: "Merge the release branch?", detail: "Merge release/2.0 into main" })],
    } as never);
    renderAt("/inbox");

    expect(await screen.findByText("approval card")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open session" })).not.toBeInTheDocument();
  });

  it("sends a workflow gate to its session instead of answering it in place", async () => {
    useStore.setState({ approvals: { gate1: { id: "gate1" } as never } });
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [item({
        id: "g", decisionId: "gate1", jobId: "job-1", decisionKind: "workflow_gate", title: "Approve the spec?",
        detail: JSON.stringify({ recipe_run_id: "run-1", input_checksum: "abc123", proposed_action: "Publish the spec" }),
      })],
    } as never);
    renderAt("/inbox");

    expect(await screen.findByRole("button", { name: "Open session" })).toBeInTheDocument();
    expect(screen.queryByText("approval card")).not.toBeInTheDocument();
    expect(screen.getByText(/Workflow gate: open the session/)).toBeInTheDocument();
    expect(screen.getByText("Publish the spec")).toBeInTheDocument();
    expect(screen.queryByText(/input_checksum/)).not.toBeInTheDocument();
  });

  it("names the job once when the heading already names it", async () => {
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [
        item({ id: "f", kind: "failed", jobId: "job-1", jobTitle: "Fix Money.split", title: "Failed: Fix Money.split" }),
        item({ id: "t", kind: "tracker_delivery", jobId: "job-2", jobTitle: "Sync ledger", title: "Tracker comment on LED-4: failed" }),
      ],
    } as never);
    renderAt("/inbox");

    expect(await screen.findByRole("heading", { name: "Failed: Fix Money.split" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Fix Money.split" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sync ledger" })).toBeInTheDocument();
  });

  it("shows an empty state, and a failure with Retry", async () => {
    vi.mocked(fetchInbox).mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce({ items: [] } as never);
    renderAt("/inbox");

    expect(await screen.findByRole("alert")).toHaveTextContent("Inbox read failed: down");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Nothing needs you right now.")).toBeInTheDocument();
  });
});
