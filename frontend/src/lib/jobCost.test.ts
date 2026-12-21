import { describe, expect, it } from "vitest";
import type { UsageAmount } from "../api/types";
import { costLabel } from "./jobCost";

function usage(role: string, unit: string, amount: string, currency: string | null = null): UsageAmount {
  return {
    amount, unit, currency, verified: true, producer: "copilot", model: null,
    job_id: "job-1", execution_epoch: "epoch", role, source: "native-response",
  } as UsageAmount;
}

describe("costLabel", () => {
  it("never lets scout USD stand in for a missing primary USD subtotal", () => {
    const items = [usage("scout", "USD", "0.40", "USD"), usage("scout", "copilot_cost_unit", "2")];
    expect(costLabel(null, items, { allRoles: true })).toBe("2.00 Copilot cost units");
  });

  it("falls back to primary verified USD and adds all-role native units", () => {
    const items = [
      usage("primary", "USD", "1.25", "USD"),
      usage("scout", "USD", "0.40", "USD"),
      usage("scout", "premium_requests", "3"),
    ];
    expect(costLabel(null, items, { allRoles: true })).toBe("$1.25 + 3 premium requests");
  });

  it("keeps a caller-supplied USD subtotal and adds only native units", () => {
    const items = [usage("scout", "USD", "0.40", "USD"), usage("primary", "copilot_cost_unit", "1.5")];
    expect(costLabel("$0.00", items, { allRoles: true })).toBe("$0.00 + 1.50 Copilot cost units");
  });
});
