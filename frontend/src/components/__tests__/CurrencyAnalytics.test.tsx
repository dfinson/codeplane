import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { BudgetCard } from "../analytics/BudgetCard";
import { CostEvidence } from "../CostEvidence";
import { SidecarSessionsSection } from "../MetricsPanelSections";
import { MetricViz } from "../metrics/VizTemplates";
import { RepoBreakdown } from "../analytics/RepoBreakdown";
import { MotivationBreakdown } from "../analytics/MotivationBreakdown";
import type { ScorecardResponse } from "../../api/client";
import type { UsageAmount } from "../../api/types";

const native: UsageAmount = {
  amount: "2.31", unit: "copilot_cost_unit", producer: "copilot", model: "fixture",
  job_id: "job", execution_epoch: "epoch", role: "primary", source: "native",
  verified: false, currency: null,
};

function scorecard(cost: number | null): ScorecardResponse {
  return {
    period: 7, budget: [{ sdk: "copilot", totalCostUsd: cost, jobCount: 1, premiumRequests: 0, avgCostPerJob: cost, avgDurationMs: 0 }],
    activity: { totalJobs: 1, running: 0, inReview: 0, merged: 0, prCreated: 0, discarded: 0, failed: 0, cancelled: 0 },
    quotaJson: null, costTrend: [{ date: "2026-11-19", cost, jobs: 1 }],
    dailySpendLimitUsd: 0, monthlyBudgetUsd: 0, monthSpendUsd: cost, projectedMonthEndUsd: cost,
    dailyAvgUsd: cost, daysElapsed: 1, daysInMonth: 30, pctMonthlyBudgetUsed: 0,
    avgCostPerMtok: null, modelCostMix: [], costUsage: [native],
    costPerDiffLine: null, totalDiffLines: 0, compactionCostUsd: null, compactionTokens: 0,
  };
}

describe("currency provenance analytics", () => {
  it("shows native units and estimates separately without inventing measured zero USD", () => {
    const data = { ...scorecard(null), estimatedCostUsd: 0.12 };
    const { container } = render(<BudgetCard scorecard={data} />);
    expect(screen.getAllByText("2.31 Copilot cost units")).toHaveLength(2);
    expect(screen.queryByText("\u2014")).not.toBeInTheDocument();
    expect(screen.getByText("copilot primary cost units: 2.31")).toBeInTheDocument();
    expect(screen.getByText(/Estimated API-equivalent cost: \$0.12/)).toBeInTheDocument();
    expect(container.textContent).not.toContain("$2.31");
    expect(container.textContent).not.toContain("$0.00");
  });

  it.each([0, 0.5])("preserves explicitly measured USD %s alongside native evidence", cost => {
    const { container } = render(<BudgetCard scorecard={scorecard(cost)} />);
    expect(screen.getAllByText(`$${cost.toFixed(2)}`).length).toBeGreaterThan(0);
    expect(container.textContent).not.toContain("$2.31");
    expect(screen.getByText(`$${cost.toFixed(2)} + 2.31 Copilot cost units`)).toBeInTheDocument();
    expect(screen.queryByText("\u2014")).not.toBeInTheDocument();
  });

  it("retains producer roles rather than combining native usage into a dollar total", () => {
    render(<CostEvidence usage={[native, { ...native, amount: "8", role: "scout" }]} />);
    expect(screen.getByText("copilot primary cost units: 2.31")).toBeInTheDocument();
    expect(screen.getByText("copilot scout cost units: 8")).toBeInTheDocument();
    expect(screen.queryByText("$10.31")).not.toBeInTheDocument();
  });

  it("keeps historical sidecar currency unknown", () => {
    const { container } = render(<SidecarSessionsSection sessions={[
      { sessionKind: "preflight", totalCostUsd: null, inputTokens: 10, outputTokens: 5, llmCallCount: 1, toolCallCount: 0 },
    ]} />);
    expect(container.textContent).toContain("\u2014");
    expect(container.textContent).not.toContain("$0");
  });

  it("does not turn a nullable custom currency query into a zero heatmap cell", () => {
    render(<MetricViz viz="heatmap" config={{}} data={[
      { x: "unverified", y: "USD", value: null }, { x: "verified", y: "USD", value: 0 },
    ]} />);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
    expect(screen.getByText("0")).toBeInTheDocument();
  });

  it.each([null, 0])("preserves repository cost and per-job ratio for %s currency", cost => {
    const { container } = render(<RepoBreakdown repos={[{
      repo: "/fixture", jobCount: 2, succeeded: 2, failed: 0, totalCostUsd: cost,
      totalTokens: 10, toolCalls: 1, avgDurationMs: 1, premiumRequests: 0,
    }]} />);
    if (cost == null) {
      expect(screen.getAllByText("\u2014")).toHaveLength(2);
      expect(container.textContent).not.toContain("$0.00");
    } else {
      expect(screen.getAllByText("$0.00")).toHaveLength(2);
    }
  });

  it("shows premium requests instead of a dash when a repository has no verified USD", () => {
    const premium = (amount: string, role: "primary" | "scout"): UsageAmount => ({
      amount, unit: "premium_requests", producer: "copilot", model: "m", job_id: `j-${role}`,
      execution_epoch: "e", role, source: "summary", verified: false, currency: null,
    });
    const { container } = render(<RepoBreakdown repos={[{
      repo: "/fixture", jobCount: 4, succeeded: 4, failed: 0, totalCostUsd: null,
      totalTokens: 10, toolCalls: 1, avgDurationMs: 1, premiumRequests: 6,
      costUsage: [premium("5", "primary"), premium("1", "scout")],
    }, {
      repo: "/single", jobCount: 1, succeeded: 1, failed: 0, totalCostUsd: null,
      totalTokens: 10, toolCalls: 1, avgDurationMs: 1, premiumRequests: 1,
      costUsage: [premium("1", "primary")],
    }]} />);
    expect(screen.getByText("6 premium requests")).toBeInTheDocument();
    expect(screen.getByText("1.50 premium requests")).toBeInTheDocument();
    expect(screen.getAllByText("1 premium request")).toHaveLength(2);
    expect(container.textContent).not.toContain("Unknown USD");
  });

  it("does not describe unknown motivation cost as a zero percent share", () => {
    render(<MotivationBreakdown data={{ motivation: [{
      dimension: "motivation", bucket: "context_gathering", costUsd: null,
      inputTokens: 1, outputTokens: 1, callCount: 1,
    }] }} />);
    expect(screen.getByText("(unknown share)")).toBeInTheDocument();
    expect(screen.queryByText("(0.0%)")).not.toBeInTheDocument();
  });

  it("shows verified USD for receipt-only utility roles", () => {
    const roles = ["assessment", "title", "monitor"] as const;
    render(<CostEvidence usage={roles.map(role => ({
      ...native, amount: "1.25", unit: "USD", currency: "USD", verified: true,
      role,
    }))} />);
    for (const role of roles) {
      expect(screen.getByText(`copilot ${role} verified USD: $1.25`)).toBeInTheDocument();
    }
  });
});
