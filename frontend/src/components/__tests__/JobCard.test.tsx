import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { JobCard } from "../JobCard";
import type { ApprovalQuestion } from "../../lib/policyAction";

function LiveCard({ onOpen = () => {}, decision }: { onOpen?: (id: string) => void; decision?: ApprovalQuestion }) {
  const job = useStore((s) => s.jobs["job-1"]);
  return job ? <JobCard job={job} onOpen={onOpen} decision={decision} /> : null;
}

const dispatch = (kind: string, payload: Record<string, unknown>) =>
  act(() => useStore.getState().dispatchSSEEvent(kind, payload));

beforeEach(() => {
  useStore.setState({ jobs: { "job-1": makeJob({ state: "waiting_for_approval" }) }, approvals: {} });
});

describe("JobCard decision banner", () => {
  it("asks the decision's question when requested and clears when it is resolved", () => {
    render(<LiveCard />);
    expect(screen.queryByText("Remove the build folder?")).not.toBeInTheDocument();

    dispatch("permission.requested", { approvalId: "a-1", jobId: "job-1", description: "Remove the build folder?" });
    expect(screen.getByText("Remove the build folder?")).toBeInTheDocument();
    expect(screen.queryByText("Needs your decision")).not.toBeInTheDocument();

    dispatch("permission.resolved", { approvalId: "a-1", jobId: "job-1", resolution: "approved", timestamp: "2025-01-01T00:01:00Z" });
    expect(screen.queryByText("Remove the build folder?")).not.toBeInTheDocument();
  });

  it("names the command a policy-stopped decision would run, not its kind", () => {
    render(<LiveCard />);
    const proposedAction = JSON.stringify({
      kind: "policy_action",
      reason_code: "incomplete_evidence",
      reason_text: "Not enough evidence.",
      fields: { command: "npm install --save-dev vitest", context: "Native tool: powershell; permission kind: shell" },
    });
    dispatch("permission.requested", { approvalId: "a-2", jobId: "job-1", description: "Not enough evidence.", proposedAction });
    expect(screen.getByText("npm install --save-dev vitest")).toBeInTheDocument();
    expect(screen.queryByText(/shell command/)).not.toBeInTheDocument();
    expect(screen.queryByText(/\(\d+\)/)).not.toBeInTheDocument();
  });

  it("clears a stale REST count once the decision resolves", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "waiting_for_approval", openDecisionCount: 1 }) } });
    render(<LiveCard />);
    expect(screen.getByText("Needs your decision")).toBeInTheDocument();
    expect(screen.queryByText(/open the session/)).not.toBeInTheDocument();

    dispatch("permission.resolved", { approvalId: "a-9", jobId: "job-1", resolution: "approved", timestamp: "2025-01-01T00:01:00Z" });
    expect(screen.queryByText(/Needs your decision/)).not.toBeInTheDocument();
  });

  it("names the inbox decision after a reload, before the session's events arrive", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "waiting_for_approval", openDecisionCount: 1 }) } });
    const decision: ApprovalQuestion = { kind: "read", verb: "Read", target: "src/format.ts", text: "Read src/format.ts?" };
    render(<LiveCard decision={decision} />);
    expect(screen.getByText("src/format.ts")).toBeInTheDocument();
    expect(screen.queryByText("Needs your decision")).not.toBeInTheDocument();
  });

  it("opens the job through the hoisted callback", () => {
    const onOpen = vi.fn();
    render(<LiveCard onOpen={onOpen} />);
    fireEvent.click(screen.getByRole("button", { name: /Job: Fix the build/ }));
    expect(onOpen).toHaveBeenCalledWith("job-1");
  });
});

describe("JobCard progress headline", () => {
  const preview = { progressHeadline: "Locate Money.split", progressSummary: "Reading the allocation code" };

  it.each(["running", "waiting_for_approval"] as const)("shows the current step while %s", (state) => {
    useStore.setState({ jobs: { "job-1": makeJob({ state, ...preview }) } });
    render(<LiveCard />);
    expect(screen.getByText("Locate Money.split")).toBeInTheDocument();
    expect(screen.getByText("Reading the allocation code")).toBeInTheDocument();
  });

  it.each(["review", "failed", "completed", "canceled"] as const)("hides the last step once %s", (state) => {
    useStore.setState({ jobs: { "job-1": makeJob({ state, ...preview }) } });
    render(<LiveCard />);
    expect(screen.queryByText("Locate Money.split")).not.toBeInTheDocument();
    expect(screen.queryByText("Reading the allocation code")).not.toBeInTheDocument();
  });
});

describe("JobCard PR badge", () => {
  const pr = { prUrl: "https://github.com/o/r/pull/42" };

  it.each([
    [{ prState: "OPEN", prChecks: "failure", prReviewDecision: null }, "#42 checks failing"],
    [{ prState: "OPEN", prChecks: "success", prReviewDecision: "CHANGES_REQUESTED" }, "#42 changes requested"],
    [{ prState: "OPEN", prChecks: "success", prReviewDecision: "APPROVED" }, "#42 checks pass"],
    [{ prState: "OPEN", prChecks: "pending", prReviewDecision: null }, "#42 checks running"],
    [{ prState: "MERGED", prChecks: "success", prReviewDecision: "APPROVED" }, "#42 merged"],
    [{ prState: "CLOSED", prChecks: null, prReviewDecision: null }, "#42 closed"],
  ])("renders the poller's %o as %s", (status, label) => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "review", ...pr }) } });
    render(<LiveCard />);
    dispatch("job.pr_status_changed", { jobId: "job-1", ...status });
    expect(screen.getByText(label)).toBeInTheDocument();
  });
});
