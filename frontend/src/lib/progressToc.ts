import type { ActivityTimelineActivity, ActivityTimelineStep, PlanStep } from "../store/types";
import { activityHeading, distinctSteps } from "./activityTimeline";

export type ProgressSectionStatus = "done" | "active" | "pending" | "failed";

export interface ProgressTurn {
  turnId: string;
  title: string;
  recommendedAction?: ActivityTimelineStep["recommendedAction"];
}

export interface ProgressSection {
  id: string;
  label: string;
  status: ProgressSectionStatus;
  /** Every turn filed under this section, in order. */
  turnIds: string[];
  /** Turns worth listing beneath the heading (repeats of the heading are dropped). */
  turns: ProgressTurn[];
}

export interface ProgressToc {
  sections: ProgressSection[];
  done: number;
  total: number;
  /** The section the agent is working in, or the last one it finished. */
  current: ProgressSection | null;
}

const SUCCEEDED_STATES = new Set(["review", "completed", "archived"]);
const STOPPED_STATES = new Set(["failed", "canceled"]);

function sameTitle(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

function listedTurns(label: string, steps: ActivityTimelineStep[]): ProgressTurn[] {
  const turns: ProgressTurn[] = [];
  for (const step of steps) {
    if (!step.title || sameTitle(step.title, label)) continue;
    const previous = turns[turns.length - 1];
    if (previous && sameTitle(previous.title, step.title)) continue;
    turns.push({ turnId: step.turnId, title: step.title, recommendedAction: step.recommendedAction });
  }
  return turns;
}

function settle(status: ProgressSectionStatus, jobState?: string): ProgressSectionStatus {
  if (status !== "active" || !jobState) return status;
  if (SUCCEEDED_STATES.has(jobState)) return "done";
  if (STOPPED_STATES.has(jobState)) return "failed";
  return status;
}

function fromPlan(planSteps: PlanStep[], activities: ActivityTimelineActivity[], jobState?: string): ProgressSection[] {
  const ordered = planSteps
    .map((step, i) => ({ step, i }))
    .filter(({ step }) => step.status !== "skipped")
    .sort((a, b) => (a.step.order ?? a.i) - (b.step.order ?? b.i) || a.i - b.i)
    .map(({ step }) => step);

  const byId = new Map<string, ActivityTimelineStep[]>();
  for (const step of ordered) byId.set(step.planStepId ?? step.label, []);

  // Turns the sidecar has not filed yet stay with the turn before them, so
  // nothing disappears from the table of contents while classification runs.
  const fallbackId =
    ordered.find((s) => s.status === "active")?.planStepId ?? ordered[0]?.planStepId ?? ordered[0]?.label;
  let previousId: string | undefined;
  let classified = false;
  for (const activity of activities) {
    for (const turn of activity.steps) {
      const own = turn.planItemId ?? activity.planItemId ?? undefined;
      const filed = !!own && byId.has(own);
      classified ||= filed;
      const id = filed ? own : previousId ?? fallbackId;
      if (!id) continue;
      byId.get(id)?.push(turn);
      previousId = id;
    }
  }

  const succeeded = !!jobState && SUCCEEDED_STATES.has(jobState);
  const finished = succeeded || (!!jobState && STOPPED_STATES.has(jobState));
  const sections = ordered.map((step) => {
    const id = step.planStepId ?? step.label;
    const turns = byId.get(id) ?? [];
    // A finished job's sections that saw work count as done. When no turn was
    // ever filed against the plan there is no evidence of what was skipped, so
    // a successful job keeps its whole plan as done.
    const ran = turns.length > 0 || (succeeded && !classified);
    const status = finished && step.status === "pending" && ran ? "done" : step.status;
    return {
      id,
      label: step.label,
      status: settle(status === "skipped" ? "pending" : status, jobState),
      turnIds: turns.map((t) => t.turnId),
      turns: listedTurns(step.label, turns),
    };
  });
  return finished ? sections.filter((s) => s.status !== "pending") : sections;
}

function fromActivities(
  activities: ActivityTimelineActivity[],
  jobState?: string,
  fallbackLabel?: string,
): ProgressSection[] {
  return activities.map((activity, i) => {
    const label = activityHeading(activity, i === 0 ? fallbackLabel : undefined);
    return {
      id: activity.activityId,
      label,
      status: settle(activity.status, jobState),
      turnIds: activity.steps.map((s) => s.turnId),
      turns: distinctSteps({ ...activity, label }).map((s) => ({
        turnId: s.turnId,
        title: s.title,
        recommendedAction: s.recommendedAction,
      })),
    };
  });
}

/**
 * One table of contents for a job. Sections come from the plan when there is
 * one, otherwise from the activity groupings; turns are filed under the
 * section they belong to as the sidecar classifies them.
 */
export function buildProgressToc(
  planSteps: PlanStep[],
  activities: ActivityTimelineActivity[],
  jobState?: string,
  fallbackLabel?: string,
): ProgressToc {
  const hasPlan = planSteps.some((s) => s.status !== "skipped");
  const sections = hasPlan
    ? fromPlan(planSteps, activities, jobState)
    : fromActivities(activities, jobState, fallbackLabel);
  const done = sections.filter((s) => s.status === "done").length;
  const current =
    sections.find((s) => s.status === "active") ??
    [...sections].reverse().find((s) => s.status === "done" || s.status === "failed") ??
    sections[0] ??
    null;
  return { sections, done, total: sections.length, current };
}
