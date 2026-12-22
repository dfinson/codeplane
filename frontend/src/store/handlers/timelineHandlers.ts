/**
 * Timeline and plan step SSE event handlers.
 */

import type { PlanStep, ActivityTimelineActivity, ActivityTimelineStep } from "../types";
import { PLAN_STEP_STATUSES } from "../types";
import type { SSEHandler, AppState } from "./types";

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

export function handleProgressHeadline(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const jobId = payload.jobId as string;
  const headline = (payload.headline as string) || "";
  const headlinePast = (payload.headlinePast as string) || headline;
  const timestamp = (payload.timestamp as string) || new Date().toISOString();
  const summary = (payload.summary as string) || "";
  const existing = state.jobs[jobId];

  // Accumulate timeline entry
  const prevTimeline = state.timelines[jobId] ?? [];
  // Mark all remaining previous entries as inactive
  const deactivated = prevTimeline.map((e) =>
    e.active ? { ...e, active: false } : e,
  );
  const newTimeline = [
    ...deactivated,
    { headline, headlinePast, summary, timestamp, active: true },
  ];

  if (existing) {
    return {
      jobs: {
        ...state.jobs,
        [jobId]: {
          ...existing,
          progressHeadline: headline,
          progressSummary: summary,
        },
      },
      timelines: { ...state.timelines, [jobId]: newTimeline },
    };
  }
  return {
    timelines: { ...state.timelines, [jobId]: newTimeline },
  };
}

export function handleAgentPlanUpdated(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const jobId = payload.jobId as string;
  const rawSteps = (payload.steps as Array<{ label: string; status: string; summary?: string; toolCount?: number; filesWritten?: string[]; durationMs?: number }>) || [];
  const typed: PlanStep[] = rawSteps.map((s) => ({
    label: s.label,
    status: (s.status as PlanStep["status"]) || "pending",
    summary: s.summary,
    toolCount: s.toolCount,
    filesWritten: s.filesWritten,
    durationMs: s.durationMs,
  }));
  return {
    plans: { ...state.plans, [jobId]: typed },
  };
}

export function handlePlanStepUpdated(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const jobId = payload.jobId as string;
  const planStepId = payload.planStepId as string;
  const label = payload.label as string;
  if (!jobId || !planStepId || !label) return null;
  const rawStatus = payload.status as string;
  const status: PlanStep["status"] = (PLAN_STEP_STATUSES as readonly string[]).includes(rawStatus)
    ? (rawStatus as PlanStep["status"])
    : "pending";
  const summary = payload.summary as string | undefined;
  const toolCount = payload.toolCount as number | undefined;
  const filesWritten = payload.filesWritten as string[] | undefined;
  const durationMs = payload.durationMs as number | undefined;
  const order = payload.order as number | undefined;

  const existing = state.plans[jobId] ?? [];
  const idx = existing.findIndex((s) => s.planStepId === planStepId);
  const updated: PlanStep = {
    planStepId,
    label,
    status,
    order,
    summary,
    toolCount,
    filesWritten,
    durationMs,
  };

  let newPlan: PlanStep[];
  if (idx >= 0) {
    newPlan = [...existing];
    newPlan[idx] = updated;
  } else if (order === 0 && existing.length > 0) {
    // New step with order=0 that doesn't exist in current plan →
    // start of a new plan generation.  Replace the old plan.
    newPlan = [updated];
  } else {
    newPlan = [...existing, updated];
  }
  // Sections can be inserted mid-run, so keep the list in plan order.
  newPlan = newPlan
    .map((s, i) => ({ s, i }))
    .sort((a, b) => (a.s.order ?? a.i) - (b.s.order ?? b.i) || a.i - b.i)
    .map(({ s }) => s);
  return {
    plans: { ...state.plans, [jobId]: newPlan },
  };
}

export function handleTurnSummary(state: AppState, payload: Record<string, unknown>, getFresh: () => AppState): Partial<AppState> | null {
  const jobId = payload.jobId as string;
  const turnId = payload.turnId as string;
  const title = payload.title as string;
  const activityId = payload.activityId as string;
  const activityLabel = payload.activityLabel as string | undefined;
  const activityStatus = (payload.activityStatus as "active" | "done") || "active";
  const isNewActivity = payload.isNewActivity as boolean;
  const planItemId = (payload.planItemId as string | null) ?? null;
  const replacesTurnId = (payload.replacesTurnId as string | null) ?? null;

  // Read FRESH state (not the captured `state` from the top of dispatchSSEEvent)
  // because two SSE connections (global + job-scoped) may deliver the same event
  // in back-to-back macrotasks, and the captured `state` would be stale for the
  // second delivery.
  const freshTimeline = getFresh().activityTimelines[jobId] ?? { activities: [] };

  // Handle merge: replacesTurnId means this step supersedes a previous one.
  // Replace the old step's turnId and title so clicking scrolls to the current turn.
  if (replacesTurnId) {
    const hasOld = freshTimeline.activities.some((a) =>
      a.steps.some((s) => s.turnId === replacesTurnId),
    );
    if (hasOld) {
      const activities = freshTimeline.activities.map((a) => ({
        ...a,
        steps: a.steps.map((s) =>
          s.turnId === replacesTurnId ? { ...s, turnId, title } : s,
        ),
      }));
      return {
        activityTimelines: {
          ...state.activityTimelines,
          [jobId]: { activities },
        },
      };
    }
    // If old step not found, fall through to normal add logic
  }

  const activities = applyTurnSummary(freshTimeline.activities, {
    turnId,
    title,
    activityId,
    activityLabel,
    activityStatus,
    isNewActivity,
    planItemId,
    version: payload.version as number | null | undefined,
  });
  if (activities === freshTimeline.activities) return null;
  return {
    activityTimelines: {
      ...state.activityTimelines,
      [jobId]: { activities },
    },
  };
}

export interface TurnSummaryInput {
  turnId: string;
  title: string;
  activityId: string;
  activityLabel?: string | null;
  activityStatus?: "active" | "done" | null;
  isNewActivity?: boolean | null;
  planItemId?: string | null;
  version?: number | null;
}

/**
 * Fold one turn summary into the timeline. Live SSE and snapshot hydration
 * share this so both produce the same table of contents.
 *
 * - A step belongs to the activity named by its activityId, wherever that
 *   activity sits, so late updates never land on the wrong heading.
 * - A step already shown keeps its position and takes the newer title.
 * - "done" is final: an older live update for another step cannot reopen it.
 * - The label from the highest summary version wins, so a refined label is
 *   not replaced by a later step's live label.
 */
export function applyTurnSummary(
  activities: ActivityTimelineActivity[],
  input: TurnSummaryInput,
): ActivityTimelineActivity[] {
  const { turnId, title } = input;
  if (!turnId) return activities;
  const version = input.version ?? 0;
  const label = input.activityLabel || "";
  const status = input.activityStatus === "done" ? "done" : "active";
  const planItemId = input.planItemId ?? null;

  // A summary without an activity ID continues the latest activity, which may
  // itself have an empty ID, so it is matched by position rather than by ID.
  const continuesLatest = !input.activityId && activities.length > 0 && !input.isNewActivity;
  const index = continuesLatest
    ? activities.length - 1
    : input.activityId
      ? activities.findIndex((a) => a.activityId === input.activityId)
      : -1;
  const activityId = continuesLatest ? activities[index]!.activityId : input.activityId;

  if (index >= 0) {
    const current = activities[index]!;
    const stepIndex = current.steps.findIndex((s) => s.turnId === turnId);
    let steps = current.steps;
    if (stepIndex >= 0) {
      if (title && steps[stepIndex]!.title !== title) {
        steps = steps.map((s, i) => (i === stepIndex ? { ...s, title } : s));
      }
    } else if (title) {
      steps = [...steps, { turnId, title, activityId, planItemId }];
    }
    const takeLabel = Boolean(label) && version >= (current.labelVersion ?? 0);
    const nextStatus = current.status === "done" ? "done" : status;
    const next: ActivityTimelineActivity = {
      ...current,
      steps,
      label: takeLabel ? label : current.label,
      labelVersion: takeLabel ? version : current.labelVersion,
      status: nextStatus,
      planItemId: current.planItemId ?? planItemId,
    };
    if (
      next.steps === current.steps &&
      next.label === current.label &&
      next.labelVersion === current.labelVersion &&
      next.status === current.status &&
      next.planItemId === current.planItemId
    ) {
      return activities;
    }
    return activities.map((a, i) => (i === index ? next : a));
  }

  if (!title && !label) return activities;
  const closed = activities.map((a, i) =>
    i === activities.length - 1 && a.status !== "done" ? { ...a, status: "done" as const } : a,
  );
  return [
    ...closed,
    {
      activityId,
      label,
      labelVersion: version,
      status,
      steps: title ? [{ turnId, title, activityId, planItemId }] : [],
      planItemId,
    },
  ];
}
export function handleStepEntriesReassigned(state: AppState, payload: Record<string, unknown>, getFresh: () => AppState): Partial<AppState> | null {
  // Classifier moved a turn to a different plan item — update planItemId
  const jobId = payload.jobId as string;
  const turnId = payload.turnId as string;
  const newStepId = payload.newStepId as string;

  const freshTimeline = getFresh().activityTimelines[jobId];
  if (!freshTimeline) return null;

  let changed = false;
  const activities = freshTimeline.activities.map((a) => ({
    ...a,
    steps: a.steps.map((s) => {
      if (s.turnId === turnId && s.planItemId !== newStepId) {
        changed = true;
        return { ...s, planItemId: newStepId };
      }
      return s;
    }),
  }));

  if (!changed) return null;
  return {
    activityTimelines: {
      ...state.activityTimelines,
      [jobId]: { activities },
    },
  };
}

const ACTION_PRIORITY: Record<string, number> = { allow: 1, transform: 2, warn: 2, escalate: 3, deny: 4 };

export function handleActionClassified(_state: AppState, payload: Record<string, unknown>, getFresh: () => AppState): Partial<AppState> | null {
  const jobId = payload.jobId as string;
  const recommendedAction = payload.recommendedAction as string | undefined;
  if (!jobId || !recommendedAction) return null;

  const freshTimeline = getFresh().activityTimelines[jobId];
  if (!freshTimeline || freshTimeline.activities.length === 0) return null;

  // Update the last step (current turn) with the highest-severity recommendation
  const activities = freshTimeline.activities.map((a, ai) => {
    if (ai !== freshTimeline.activities.length - 1) return a;
    const steps = a.steps.map((s, si) => {
      if (si !== a.steps.length - 1) return s;
      const currentPriority = ACTION_PRIORITY[s.recommendedAction ?? ""] ?? 0;
      const newPriority = ACTION_PRIORITY[recommendedAction] ?? 0;
      if (newPriority > currentPriority) {
        return { ...s, recommendedAction: recommendedAction as ActivityTimelineStep["recommendedAction"] };
      }
      return s;
    });
    return { ...a, steps };
  });

  return {
    activityTimelines: {
      ...getFresh().activityTimelines,
      [jobId]: { activities },
    },
  };
}

export const timelineHandlers: Record<string, SSEHandler> = {
  "progress.headline": handleProgressHeadline,
  "plan.updated": handleAgentPlanUpdated,
  "plan.step_updated": handlePlanStepUpdated,
  "turn.summary": handleTurnSummary,
  "step.entries_reassigned": handleStepEntriesReassigned,
  "action.classified": handleActionClassified,
};
