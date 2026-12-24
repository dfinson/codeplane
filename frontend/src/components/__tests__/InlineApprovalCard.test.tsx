import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ApprovalRequest } from "../../store";

vi.mock("../../api/client", () => ({
  resolveApproval: vi.fn().mockResolvedValue({}),
  sendOperatorMessage: vi.fn().mockResolvedValue({ seq: 1, timestamp: "" }),
  fetchJobSnapshot: vi.fn(),
  continueJob: vi.fn(),
  pauseJob: vi.fn(),
  resolveBatch: vi.fn(),
  trustJob: vi.fn(),
  downloadArtifactUrl: (id: string) => `/api/artifacts/${id}`,
  inlineArtifactUrl: (id: string) => `/api/artifacts/${id}?inline=true`,
  fetchArtifactText: vi.fn().mockResolvedValue("# Spec body"),
  fetchArtifacts: vi.fn().mockResolvedValue({ items: [] }),
  ApiError: class extends Error {},
}));

import { resolveApproval, sendOperatorMessage, fetchJobSnapshot } from "../../api/client";
import { useStore } from "../../store";
import { InlineApprovalCard } from "../CuratedFeed";

const approval: ApprovalRequest = {
  id: "dec1",
  jobId: "job-1",
  description: "Merge the release branch?",
  proposedAction: "Merge release/2.0 into main",
  requestedAt: "2025-01-01T00:00:00Z",
  resolvedAt: null,
  resolution: null,
  requiresExplicitApproval: true,
  notes: null,
};

function renderCard(onOpenSession?: () => void) {
  render(<MemoryRouter><InlineApprovalCard approval={approval} onOpenSession={onOpenSession} /></MemoryRouter>);
}

beforeEach(() => {
  vi.mocked(resolveApproval).mockClear();
  vi.mocked(sendOperatorMessage).mockClear();
});

describe("InlineApprovalCard", () => {
  it("approves without messaging the session", async () => {
    renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(resolveApproval).toHaveBeenCalledWith("dec1", "approved", undefined));
    expect(sendOperatorMessage).not.toHaveBeenCalled();
  });

  it("rejects with a note that reaches the agent", async () => {
    renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    fireEvent.change(screen.getByLabelText("What the agent should do instead"), { target: { value: "Open a PR instead" } });
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(sendOperatorMessage).toHaveBeenCalledWith("job-1", "Open a PR instead"));
    expect(resolveApproval).toHaveBeenCalledWith("dec1", "rejected", "Open a PR instead");
  });

  it("asks a question by holding the action and sending it to the agent", async () => {
    renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Ask a question" }));
    const send = screen.getByRole("button", { name: "Send question" });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Your question for the agent"), { target: { value: "Did CI pass?" } });
    fireEvent.click(send);
    await waitFor(() => expect(sendOperatorMessage).toHaveBeenCalled());
    const message = vi.mocked(sendOperatorMessage).mock.calls[0]?.[1] ?? "";
    expect(message).toContain("Did CI pass?");
    expect(message).toContain("Merge the release branch?");
    expect(resolveApproval).toHaveBeenCalledWith("dec1", "rejected", message);
  });

  it("states a structured action's outcome once and keeps the decision note", () => {
    const proposedAction = JSON.stringify({
      kind: "policy_action", reason_code: "incomplete_evidence", reason_text: "Stopped.", decision_id: "d1",
      fields: { command: "git push origin main", context: "Native tool: powershell; permission kind: shell", arguments: JSON.stringify({ command: "git push origin main" }) },
    });
    const resolved: ApprovalRequest = { ...approval, proposedAction, resolvedAt: "2025-01-01T00:01:00Z", resolution: "approved", notes: "Ship it" };
    render(<MemoryRouter><InlineApprovalCard approval={resolved} /></MemoryRouter>);
    expect(screen.getAllByText(/^approved$/i)).toHaveLength(1);
    expect(screen.getByText(/Ship it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Why it/)).not.toBeInTheDocument();
  });

  it("shows the sidecar's plain-English reason the policy stopped the action", () => {
    const proposedAction = JSON.stringify({
      kind: "policy_action", reason_code: "incomplete_evidence", reason_text: "Stopped.", decision_id: "d1",
      fields: { command: "git push origin main", context: "Native tool: powershell; permission kind: shell", arguments: JSON.stringify({ command: "git push origin main" }) },
    });
    const pending: ApprovalRequest = { ...approval, proposedAction, stopReason: "Pushing to main is on the project's list of actions a person must approve." };
    render(<MemoryRouter><InlineApprovalCard approval={pending} /></MemoryRouter>);
    expect(screen.getByText("Why it stopped:")).toBeInTheDocument();
    expect(screen.getByText("Pushing to main is on the project's list of actions a person must approve.")).toBeInTheDocument();
  });

  it("leads with the sidecar's summary of a tool request", () => {
    const summarized: ApprovalRequest = { ...approval, summary: "Pushes the current branch to origin so the PR can be opened." };
    render(<MemoryRouter><InlineApprovalCard approval={summarized} /></MemoryRouter>);
    expect(screen.getByText("Pushes the current branch to origin so the PR can be opened.")).toBeInTheDocument();
  });

  it("keeps the outcome row for a free-text action that has no status badge", () => {
    const resolved: ApprovalRequest = { ...approval, resolvedAt: "2025-01-01T00:01:00Z", resolution: "rejected" };
    render(<MemoryRouter><InlineApprovalCard approval={resolved} /></MemoryRouter>);
    expect(screen.getByText("Rejected")).toBeInTheDocument();
  });

  it("shows a request CodePlane retired itself as withdrawn, not rejected", () => {
    const proposedAction = JSON.stringify({
      kind: "policy_action", reason_code: "incomplete_evidence", reason_text: "Stopped.", decision_id: "d1",
      fields: { command: "npm install", context: "Native tool: powershell; permission kind: shell", arguments: JSON.stringify({ command: "npm install" }) },
    });
    const retired: ApprovalRequest = {
      ...approval, proposedAction, resolvedAt: "2025-01-01T00:01:00Z", resolution: "rejected", resolvedBy: "runtime",
      notes: "Withdrawn when the session resumed after a server restart.",
    };
    render(<MemoryRouter><InlineApprovalCard approval={retired} /></MemoryRouter>);
    expect(screen.getByText("withdrawn")).toBeInTheDocument();
    expect(screen.queryByText(/^rejected$/i)).not.toBeInTheDocument();
  });

  it("answers an agent question through the decision only, with its evidence shown", async () => {
    const question: ApprovalRequest = {
      ...approval, id: "q1", proposedAction: null, requiresExplicitApproval: false,
      kind: "question", question: "Use Postgres or SQLite?", recommendation: "SQLite",
      alternatives: ["Postgres"], links: [{ label: "Spec render", url: "/api/artifacts/a1" }], specNote: "Keep it local.",
    };
    render(<MemoryRouter><InlineApprovalCard approval={question} /></MemoryRouter>);
    expect(screen.getByText("Use Postgres or SQLite?")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Spec render" })).toHaveAttribute("href", "/api/artifacts/a1");
    expect(screen.queryByRole("button", { name: "Ask a question" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Answer differently" }));
    const send = screen.getByRole("button", { name: "Send answer" });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Your answer for the agent"), { target: { value: "Postgres" } });
    fireEvent.click(send);
    await waitFor(() => expect(resolveApproval).toHaveBeenCalledWith("q1", "rejected", "Postgres"));
    expect(sendOperatorMessage).not.toHaveBeenCalled();
  });

  it("opens a Markdown artifact link from the agent in the artifact viewer", async () => {
    const question: ApprovalRequest = {
      ...approval, id: "q2", proposedAction: null, requiresExplicitApproval: false,
      kind: "question", question: "Does the spec cover retries?",
      links: [{ label: "spec.md", url: "/api/artifacts/a2" }, { label: "data.bin", url: "/api/artifacts/a3" }],
    };
    render(<MemoryRouter><InlineApprovalCard approval={question} /></MemoryRouter>);
    expect(screen.getByRole("link", { name: "data.bin" })).toHaveAttribute("download");
    const spec = screen.getByRole("link", { name: "spec.md" });
    expect(fireEvent.click(spec)).toBe(false);
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("heading", { name: "Spec body" })).toBeInTheDocument();
  });

  it("offers the session only as a fallback when asked to", () => {
    const open = vi.fn();
    renderCard(open);
    fireEvent.click(screen.getByRole("button", { name: "Open session" }));
    expect(open).toHaveBeenCalled();
  });

  it("loads a plan before it can be approved", async () => {
    useStore.setState({ plans: {} });
    let deliver: (value: unknown) => void = () => {};
    vi.mocked(fetchJobSnapshot).mockReturnValueOnce(new Promise((resolve) => { deliver = resolve; }) as never);
    const plan: ApprovalRequest = { ...approval, id: "plan1", proposedAction: "execute_plan" };
    render(<MemoryRouter><InlineApprovalCard approval={plan} /></MemoryRouter>);
    expect(screen.getByRole("button", { name: "Approve plan" })).toBeDisabled();
    expect(fetchJobSnapshot).toHaveBeenCalledWith("job-1");
    deliver({
      job: { id: "job-1", state: "waiting_for_approval", title: "Plan job" },
      logs: [], transcript: [], diff: [], approvals: [], timeline: [],
      steps: [{ planStepId: "s1", label: "Write the migration", status: "pending" }],
    });
    expect(await screen.findByText("Write the migration")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve plan" })).toBeEnabled();
  });

  it("keeps a plan unapprovable when it cannot be loaded", async () => {
    useStore.setState({ plans: {} });
    vi.mocked(fetchJobSnapshot).mockRejectedValueOnce(new Error("down"));
    const plan: ApprovalRequest = { ...approval, id: "plan2", jobId: "job-2", proposedAction: "execute_plan" };
    render(<MemoryRouter><InlineApprovalCard approval={plan} /></MemoryRouter>);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve plan" })).toBeDisabled();
  });
});
