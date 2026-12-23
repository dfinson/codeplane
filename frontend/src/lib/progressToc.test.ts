import { describe, expect, it } from "vitest";
import { buildProgressToc } from "./progressToc";
import type { ActivityTimelineActivity, ActivityTimelineStep, PlanStep } from "../store/types";

function turn(turnId: string, title: string, planItemId?: string): ActivityTimelineStep {
  return { turnId, title, activityId: "a1", planItemId };
}

function activity(steps: ActivityTimelineStep[], extra: Partial<ActivityTimelineActivity> = {}): ActivityTimelineActivity {
  return { activityId: "a1", label: "Working", status: "active", steps, ...extra };
}

const plan: PlanStep[] = [
  { planStepId: "p1", label: "Read the code", status: "done" },
  { planStepId: "p2", label: "Fix the bug", status: "active" },
  { planStepId: "p3", label: "Write tests", status: "pending" },
];

describe("buildProgressToc", () => {
  it("files turns under their plan sections and keeps unfiled turns with the previous turn", () => {
    const toc = buildProgressToc(plan, [
      activity([turn("t1", "Open parser", "p1"), turn("t2", "Edit parser", "p2"), turn("t3", "Run linter")]),
    ]);
    expect(toc.sections.map((s) => [s.id, s.turnIds])).toEqual([
      ["p1", ["t1"]],
      ["p2", ["t2", "t3"]],
      ["p3", []],
    ]);
    expect(toc.current?.id).toBe("p2");
    expect([toc.done, toc.total]).toEqual([1, 3]);
  });

  it("orders sections by the sidecar's order and hides skipped sections from the count", () => {
    const toc = buildProgressToc(
      [
        { planStepId: "p1", label: "A", status: "done", order: 0 },
        { planStepId: "p3", label: "C", status: "pending", order: 2 },
        { planStepId: "p2", label: "B", status: "active", order: 1 },
        { planStepId: "p4", label: "Dropped", status: "skipped", order: 3 },
      ],
      [],
    );
    expect(toc.sections.map((s) => s.label)).toEqual(["A", "B", "C"]);
    expect(toc.total).toBe(3);
  });

  it("settles a finished job: active takes the outcome, unstarted sections drop out", () => {
    const filed = [activity([turn("t1", "Open parser", "p1")])];
    const review = buildProgressToc(plan, filed, "review");
    expect(review.sections.map((s) => s.status)).toEqual(["done", "done"]);
    expect([review.done, review.total]).toEqual([2, 2]);
    const failed = buildProgressToc(plan, filed, "failed");
    expect(failed.sections.map((s) => s.status)).toEqual(["done", "failed"]);
  });

  it("keeps a successful job's whole plan when no turn was ever filed against it", () => {
    const unfiled = [activity([turn("t1", "Open parser"), turn("t2", "Edit parser")])];
    const review = buildProgressToc(plan, unfiled, "review");
    expect(review.sections.filter((s) => !s.unplanned).map((s) => s.status)).toEqual(["done", "done", "done"]);
    expect([review.done, review.total]).toEqual([3, 3]);
    expect(buildProgressToc(plan, unfiled, "failed").sections.map((s) => s.status)).toEqual(["done", "failed", "done"]);
  });

  it("lists a finished job's never-filed turns apart instead of crediting the first step", () => {
    const unfiled = [activity([turn("t1", "Open parser"), turn("t2", "Run tests")])];
    const review = buildProgressToc(plan, unfiled, "review");
    expect(review.sections.map((s) => [s.id, s.turnIds])).toEqual([
      ["p1", []],
      ["p2", []],
      ["p3", []],
      ["unplanned", ["t1", "t2"]],
    ]);
    expect([review.done, review.total]).toEqual([3, 3]);
    expect(review.current?.id).toBe("p3");
    const running = buildProgressToc(plan, unfiled, "running");
    expect(running.sections.map((s) => s.turnIds)).toEqual([[], ["t1", "t2"], []]);
  });

  it("counts a pending section that received turns as done once the job finishes", () => {
    const turns = [activity([turn("t1", "Add test", "p3")])];
    expect(buildProgressToc(plan, turns, "review").sections.map((s) => s.status)).toEqual(["done", "done", "done"]);
    expect(buildProgressToc(plan, turns, "running").sections.map((s) => s.status)).toEqual([
      "done",
      "active",
      "pending",
    ]);
  });

  it("drops turns that repeat the section heading", () => {
    const toc = buildProgressToc(plan, [activity([turn("t1", "Fix the bug", "p2"), turn("t2", "Patch null check", "p2")])]);
    expect(toc.sections[1]!.turnIds).toEqual(["t1", "t2"]);
    expect(toc.sections[1]!.turns.map((t) => t.title)).toEqual(["Patch null check"]);
  });

  it("falls back to activity groupings when there is no plan", () => {
    const toc = buildProgressToc(
      [],
      [
        activity([turn("t1", "Look around")], { activityId: "a1", label: "Explore", status: "done" }),
        activity([turn("t2", "Change it")], { activityId: "a2", label: "Implement", status: "active" }),
      ],
    );
    expect(toc.sections.map((s) => [s.id, s.status])).toEqual([
      ["a1", "done"],
      ["a2", "active"],
    ]);
    expect(toc.current?.id).toBe("a2");
  });
});
