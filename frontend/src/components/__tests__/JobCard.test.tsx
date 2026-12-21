import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";
import { JobCard } from "../JobCard";

function LiveCard({ onOpen = () => {} }: { onOpen?: (id: string) => void }) {
  const job = useStore((s) => s.jobs["job-1"]);
  return job ? <JobCard job={job} onOpen={onOpen} /> : null;
}

const dispatch = (kind: string, payload: Record<string, unknown>) =>
  act(() => useStore.getState().dispatchSSEEvent(kind, payload));

beforeEach(() => {
  useStore.setState({ jobs: { "job-1": makeJob({ state: "waiting_for_approval" }) }, approvals: {} });
});

describe("JobCard decision banner", () => {
  it("appears when a decision is requested and clears when it is resolved", () => {
    render(<LiveCard />);
    expect(screen.queryByText(/Needs your decision/)).not.toBeInTheDocument();

    dispatch("permission.requested", { approvalId: "a-1", jobId: "job-1", description: "Run rm -rf build" });
    expect(screen.getByText(/Needs your decision/)).toBeInTheDocument();
    expect(screen.getByText("Run rm -rf build")).toBeInTheDocument();

    dispatch("permission.resolved", { approvalId: "a-1", jobId: "job-1", resolution: "approved", timestamp: "2025-01-01T00:01:00Z" });
    expect(screen.queryByText(/Needs your decision/)).not.toBeInTheDocument();
  });

  it("clears a stale REST count once the decision resolves", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "waiting_for_approval", openDecisionCount: 1 }) } });
    render(<LiveCard />);
    expect(screen.getByText(/open the session to answer/)).toBeInTheDocument();

    dispatch("permission.resolved", { approvalId: "a-9", jobId: "job-1", resolution: "approved", timestamp: "2025-01-01T00:01:00Z" });
    expect(screen.queryByText(/Needs your decision/)).not.toBeInTheDocument();
  });

  it("opens the job through the hoisted callback", () => {
    const onOpen = vi.fn();
    render(<LiveCard onOpen={onOpen} />);
    fireEvent.click(screen.getByRole("button", { name: /Job: Fix the build/ }));
    expect(onOpen).toHaveBeenCalledWith("job-1");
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
