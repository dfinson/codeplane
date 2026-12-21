import { describe, expect, it } from "vitest";
import { quotaUsedPercent } from "./quota";

describe("quotaUsedPercent", () => {
  it("reads current resource-keyed Copilot quota and ignores unlimited resources", () => {
    const quota = JSON.stringify({
      chat: { is_unlimited: true, remaining_percentage: 0 },
      premium_interactions: { is_unlimited: false, remaining_percentage: 12, used_requests: 264, entitlement_requests: 300 },
      completions: { is_unlimited: false, remaining_percentage: 70 },
    });
    expect(quotaUsedPercent(quota)).toBe(88);
  });

  it("returns null when every resource is unlimited", () => {
    expect(quotaUsedPercent(JSON.stringify({ chat: { is_unlimited: true, remaining_percentage: 100 } }))).toBeNull();
  });

  it("keeps legacy snapshot shapes", () => {
    expect(quotaUsedPercent(JSON.stringify({ snapshots: [{ percentage_used: 10 }, { percentage_used: 85 }] }))).toBe(85);
    expect(quotaUsedPercent(JSON.stringify([{ used: 45, total: 50 }]))).toBe(90);
  });

  it("returns null for malformed input", () => {
    expect(quotaUsedPercent("not json")).toBeNull();
    expect(quotaUsedPercent(null)).toBeNull();
  });
});
