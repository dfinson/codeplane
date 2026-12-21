import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { ModelComparisonRow } from "../../api/client-analytics";
import type { UsageAmount } from "../../api/types";
import { fetchModelComparison, fetchYield } from "../../api/client";
import { RepoCost } from "../RepoCost";

vi.mock("../../api/client", () => ({
  fetchModelComparison: vi.fn(),
  fetchYield: vi.fn(),
}));

function model(name: string, cost: number | null): ModelComparisonRow {
  return {
    model: name, sdk: "copilot", jobCount: 2, totalCostUsd: cost,
    avgCost: cost == null ? null : cost / 2, avgDurationMs: 100,
    premiumRequests: 2, merged: 0, prCreated: 0, discarded: 0, failed: 0,
    avgVerifyTurns: null, verifyJobCount: 0, avgDiffLines: 0, cacheHitRate: 0,
    costPerJob: null, costPerMinute: null, costPerTurn: null,
    costPerToolCall: null, costPerDiffLine: null,
  };
}

function units(modelName: string, amount: string, role: UsageAmount["role"] = "primary"): UsageAmount {
  return {
    amount, unit: "copilot_cost_unit", producer: "copilot", model: modelName,
    job_id: `job-${amount}`, execution_epoch: "epoch", role, source: "native",
    verified: false, currency: null,
  };
}

function card(label: string) {
  return screen.getByText(label).closest(".rounded-lg") as HTMLElement;
}

function renderCost(models: ModelComparisonRow[], costUsage: UsageAmount[] = []) {
  vi.mocked(fetchModelComparison).mockResolvedValue({ period: 30, repo: "repo", models, costUsage });
  render(
    <MemoryRouter initialEntries={["/projects/id/project-1/repos/repo/cost"]}>
      <Routes>
        <Route path="/projects/id/:projectId/repos/:repoPath/cost" element={<RepoCost />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchYield).mockResolvedValue({
    period: 30, categories: [], costPerMergeUsd: null, totalCostUsd: null, totalJobs: 0,
  });
});

describe("RepoCost currency evidence", () => {
  it.each([false, true])("keeps unknown rows without discarding a verified subtotal: %s", async (mixed) => {
    renderCost([model("unreported", null), ...(mixed ? [model("verified", 4)] : [])]);
    const row = await screen.findByRole("row", { name: /unreported/ });
    expect(within(row).getAllByText("\u2014")).toHaveLength(2);
    const dashes = screen.getAllByText("\u2014");
    expect(dashes).toHaveLength(mixed ? 2 : 4);
    for (const dash of dashes) expect(dash).toHaveAttribute("title", "No verified USD reported");
    expect(screen.queryByText("Not reported")).not.toBeInTheDocument();
    expect(screen.queryByText("$0")).not.toBeInTheDocument();
    if (mixed) {
      expect(within(screen.getByRole("row", { name: /^verified / })).getByText("$4.00")).toBeInTheDocument();
      expect(card("Cost (30d)")).toHaveTextContent("$4.00");
      expect(card("Cost per job")).toHaveTextContent("$1.00");
    }
  });

  it.each([false, true])("keeps the subtotal and all-job rate invariant to model grouping: %s", async (split) => {
    const known = { ...model("known", 4), jobCount: 1, avgCost: 4 };
    renderCost(split
      ? [known, { ...model("unknown", null), jobCount: 1 }]
      : [{ ...known, jobCount: 2 }]);
    await screen.findByRole("row", { name: /^known / });
    expect(card("Cost (30d)")).toHaveTextContent("$4.00");
    expect(card("Cost per job")).toHaveTextContent("$2.00");
    expect(within(screen.getByRole("row", { name: /^known / })).getAllByText("$4.00")).toHaveLength(2);
  });

  it.each([0, 4])("preserves measured costs and averages for %s USD", async (cost) => {
    renderCost([model("verified", cost)]);
    const row = await screen.findByRole("row", { name: /^verified / });
    expect(within(row).getAllByText(cost === 0 ? "$0" : "$4.00")).toHaveLength(cost === 0 ? 2 : 1);
    expect(screen.getAllByText(cost === 0 ? "$0" : "$2.00")).toHaveLength(cost === 0 ? 4 : 2);
    expect(screen.queryByText("\u2014")).not.toBeInTheDocument();
  });

  it("shows native Copilot cost units instead of a placeholder when USD is not reported", async () => {
    const nativeUsage = [units("native", "3"), units("native", "1", "scout")];
    renderCost(
      [{ ...model("native", null), costUsage: nativeUsage }, { ...model("plain", null), jobCount: 2, costUsage: [] }],
      nativeUsage,
    );
    const row = await screen.findByRole("row", { name: /^native / });
    expect(within(row).getByText("4.00 Copilot cost units")).toBeInTheDocument();
    expect(within(row).getByText("2.00 Copilot cost units")).toBeInTheDocument();
    expect(card("Cost (30d)")).toHaveTextContent("4.00 Copilot cost units");
    expect(card("Cost per job")).toHaveTextContent("1.00 Copilot cost units");
    expect(within(screen.getByRole("row", { name: /^plain / })).getAllByText("\u2014")).toHaveLength(2);
    expect(screen.queryByText("Not reported")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("$4");
    expect(fetchModelComparison).toHaveBeenCalledWith(30, "repo", { includeUsage: true });
  });

  it("uses each row's own usage so one model on two SDKs is not double counted", async () => {
    // Event usage carries the event's model, which a row must not use to claim usage.
    renderCost([
      { ...model("shared", null), sdk: "copilot", costUsage: [units("other-scout-model", "3")] },
      { ...model("shared", null), sdk: "claude", costUsage: [] },
    ]);
    const rows = await screen.findAllByRole("row", { name: /^shared / });
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("3.00 Copilot cost units")).toBeInTheDocument();
    expect(within(rows[1]!).getAllByText("\u2014")).toHaveLength(2);
  });

  it("shows native units on yield rows that have no verified USD", async () => {
    vi.mocked(fetchYield).mockResolvedValue({
      period: 30, costPerMergeUsd: null, totalCostUsd: null, totalJobs: 1,
      categories: [{
        category: "merged", jobCount: 1, totalCostUsd: null, avgCostUsd: null, pctOfTotal: null,
        costUsage: [units("native", "2.5")],
      }],
    });
    renderCost([model("native", null)]);
    const label = await screen.findByText("merged");
    expect(label.parentElement).toHaveTextContent("2.50 Copilot cost units");
  });

  it("labels empty summary cards in words instead of a bare dash", async () => {
    renderCost([]);
    expect(await screen.findAllByText("No jobs")).toHaveLength(2);
    expect(screen.queryByText("Not reported")).not.toBeInTheDocument();
    expect(screen.queryByText("\u2014")).not.toBeInTheDocument();
    expect(screen.queryByText("-")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
  });
});
