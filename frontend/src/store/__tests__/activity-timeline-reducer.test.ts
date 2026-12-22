import { describe, expect, it } from "vitest";
import { applyTurnSummary } from "../handlers/timelineHandlers";
import { activityHeading, distinctSteps } from "../../lib/activityTimeline";
import type { ActivityTimelineActivity } from "../types";

function fold(inputs: Parameters<typeof applyTurnSummary>[1][]): ActivityTimelineActivity[] {
  return inputs.reduce<ActivityTimelineActivity[]>((acc, input) => applyTurnSummary(acc, input), []);
}

describe("applyTurnSummary", () => {
  it("appends an unnamed summary to an unnamed latest activity", () => {
    const result = fold([
      { turnId: "t1", title: "Read the worker", activityId: "", activityLabel: "Investigate", isNewActivity: true },
      { turnId: "t2", title: "Read the runner", activityId: "" },
    ]);
    expect(result).toHaveLength(1);
    expect(result[0]!.steps.map((s) => s.turnId)).toEqual(["t1", "t2"]);
  });

  it("routes a late update to its own activity without moving the step", () => {
    const result = fold([
      { turnId: "t1", title: "Read the worker", activityId: "a1", activityLabel: "Investigate cancellation", isNewActivity: true, version: 1 },
      { turnId: "t2", title: "Patch the runner", activityId: "a2", activityLabel: "Fix cancellation", isNewActivity: true, version: 1 },
      { turnId: "t1", title: "Read worker and runner", activityId: "a1", activityStatus: "done", version: 2 },
    ]);
    expect(result.map((a) => a.activityId)).toEqual(["a1", "a2"]);
    expect(result[0]!.steps).toEqual([expect.objectContaining({ turnId: "t1", title: "Read worker and runner" })]);
    expect(result[0]!.status).toBe("done");
    expect(result[1]!.steps.map((s) => s.turnId)).toEqual(["t2"]);
  });

  it("keeps done sticky and lets only a newer version replace the label", () => {
    const result = fold([
      { turnId: "t1", title: "Run tests", activityId: "a1", activityLabel: "Verify fix", isNewActivity: true, version: 1 },
      { turnId: "t1", title: "Run tests", activityId: "a1", activityLabel: "Verify cancellation fix", activityStatus: "done", version: 3 },
      { turnId: "t2", title: "Rerun tests", activityId: "a1", activityLabel: "Verify fix", activityStatus: "active", version: 1 },
    ]);
    expect(result).toHaveLength(1);
    expect(result[0]!.label).toBe("Verify cancellation fix");
    expect(result[0]!.status).toBe("done");
    expect(result[0]!.steps.map((s) => s.turnId)).toEqual(["t1", "t2"]);
  });

  it("records a raised label version even when nothing visible changes", () => {
    const result = fold([
      { turnId: "t1", title: "Run tests", activityId: "a1", activityLabel: "Verify fix", isNewActivity: true, version: 1 },
      { turnId: "t1", title: "Run tests", activityId: "a1", activityLabel: "Verify fix", version: 3 },
      { turnId: "t1", title: "Run tests", activityId: "a1", activityLabel: "Older label", version: 2 },
    ]);
    expect(result[0]!.labelVersion).toBe(3);
    expect(result[0]!.label).toBe("Verify fix");
  });

  it("closes the previous activity when a new one opens", () => {
    const result = fold([
      { turnId: "t1", title: "Read", activityId: "a1", activityLabel: "Investigate", isNewActivity: true },
      { turnId: "t2", title: "Edit", activityId: "a2", activityLabel: "Fix", isNewActivity: true },
    ]);
    expect(result.map((a) => a.status)).toEqual(["done", "active"]);
  });
});

describe("distinctSteps", () => {
  it("hides steps that repeat the heading or the previous step", () => {
    const activity: ActivityTimelineActivity = {
      activityId: "a1",
      label: "Fix cancellation",
      status: "active",
      steps: [
        { turnId: "t1", title: "Fix cancellation", activityId: "a1" },
        { turnId: "t2", title: "Patch runner", activityId: "a1" },
        { turnId: "t3", title: "Patch runner", activityId: "a1" },
        { turnId: "t4", title: "Run tests", activityId: "a1" },
      ],
    };
    expect(distinctSteps(activity).map((s) => s.turnId)).toEqual(["t2", "t4"]);
  });
});

describe("activityHeading", () => {
  const unnamed: ActivityTimelineActivity = {
    activityId: "a1",
    label: "",
    status: "active",
    steps: [
      { turnId: "t1", title: "Inspect repo", activityId: "a1" },
      { turnId: "t2", title: "Run tests", activityId: "a1" },
    ],
  };

  it("uses the fallback for unnamed work so the first step stays listed", () => {
    const label = activityHeading(unnamed, "Render account balances");
    expect(label).toBe("Render account balances");
    expect(distinctSteps({ ...unnamed, label }).map((s) => s.turnId)).toEqual(["t1", "t2"]);
  });

  it("prefers a named label and falls back to the first step without a fallback", () => {
    expect(activityHeading({ ...unnamed, label: "Fix cancellation" }, "Job title")).toBe("Fix cancellation");
    expect(activityHeading(unnamed, "  ")).toBe("Inspect repo");
  });
});
