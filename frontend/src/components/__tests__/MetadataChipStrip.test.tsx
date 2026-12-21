import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { JobSummary } from "../../store";
import { MetadataChipStrip } from "../MetadataChipStrip";
import type { UsageAmount } from "../../api/types";

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1",
    repo: "/home/user/repos/my-project",
    prompt: "Fix the authentication bug",
    state: "running",
    sessionCount: 1, role: "worker", openDecisionCount: 0,
    baseRef: "main",
    worktreePath: "/repos/test",
    branch: "fix/auth-bug",
    createdAt: new Date(Date.now() - 120_000).toISOString(),
    updatedAt: new Date().toISOString(),
    completedAt: null,
    prUrl: null,
    ...overrides,
  };
}

function renderStrip(job: JobSummary) {
  return render(<MemoryRouter><MetadataChipStrip job={job} hasMergeConflict={false} /></MemoryRouter>);
}

describe("MetadataChipStrip cost", () => {
  it("withholds unqualified historical cost and shows tokens only", () => {
    const { container } = renderStrip(makeJob({ totalCostUsd: 2.31, totalTokens: 116678, sdk: "codeplane" }));
    expect(container.textContent).not.toContain("2.31");
    expect(screen.getByText("117k tok")).toBeInTheDocument();
  });

  it("shows a failed job's reason once, not as a truncated chip", () => {
    const { container } = renderStrip(makeJob({ state: "failed", failureReason: "Agent session crashed while applying patch" }));
    expect(container.textContent).not.toContain("Failed:");
  });

  it("retains native units and verified USD without conversion", () => {
    const native: UsageAmount = {
      amount: "2.31", unit: "copilot_cost_unit", producer: "copilot", role: "primary",
      verified: false, currency: null, model: "fixture", job_id: "job-1", execution_epoch: "epoch",
      source: "assistant.usage",
    };
    const usd: UsageAmount = {
      ...native, amount: "0.12", unit: "USD", producer: "claude", verified: true, currency: "USD",
    };
    const { container } = renderStrip(makeJob({ totalCostUsd: 2.43, totalTokens: 116678, sdk: "codeplane", costUsage: [native, usd] }));
    expect(screen.getByText("2.31 Copilot cost units + $0.12 · 117k tok")).toBeInTheDocument();
    expect(container.textContent).not.toContain("$2.43");
    expect(container.textContent).not.toContain("$2.31");
    fireEvent.mouseEnter(screen.getByRole("button", { name: "View cost breakdown" }));
    expect(screen.getByRole("tooltip")).toHaveTextContent("Cost2.31 Copilot cost units + $0.12");
    expect(screen.getByRole("tooltip")).not.toHaveTextContent("2.43");
  });

  it("preserves verified zero USD and does not infer a currency from the provider name", () => {
    const usd: UsageAmount = {
      amount: "0", unit: "USD", producer: "claude", role: "primary",
      verified: true, currency: "USD", model: null, job_id: "job-1", execution_epoch: "epoch",
      source: "native-response",
    };
    const { rerender } = renderStrip(makeJob({ totalCostUsd: 0, costUsage: [usd] }));
    expect(screen.getByText("$0.00")).toBeInTheDocument();
    rerender(<MemoryRouter>
      <MetadataChipStrip job={makeJob({ totalCostUsd: 2.31, sdk: "claude", costUsage: [] })} hasMergeConflict={false} />
    </MemoryRouter>);
    expect(screen.queryByRole("button", { name: "View cost breakdown" })).not.toBeInTheDocument();
    expect(screen.queryByText(/2\.31/)).not.toBeInTheDocument();
  });

  it("shows the captured Copilot cost unit without any dollars", () => {
    const { container } = renderStrip(makeJob({
      sdk: "codeplane", totalCostUsd: 2.31, totalTokens: 116678,
      costUsage: [{
        amount: "2.31", unit: "copilot_cost_unit", verified: false, currency: null, producer: "copilot",
        model: null, job_id: "job-1", execution_epoch: "epoch", role: "primary", source: "native-response",
      }],
    }));
    expect(screen.getByText("2.31 Copilot cost units · 117k tok")).toBeInTheDocument();
    expect(container.textContent).not.toContain("$");
  });
});