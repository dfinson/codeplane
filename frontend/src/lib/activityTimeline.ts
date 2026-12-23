import type { ActivityTimelineActivity } from "../store/types";

function sameTitle(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

/**
 * Steps worth listing under an activity heading: a step that only repeats the
 * heading, or the step right before it, adds nothing to the table of contents.
 */
export function distinctSteps(activity: ActivityTimelineActivity): ActivityTimelineActivity["steps"] {
  const steps: ActivityTimelineActivity["steps"] = [];
  for (const step of activity.steps) {
    if (!step.title || sameTitle(step.title, activity.label)) continue;
    const previous = steps[steps.length - 1];
    if (previous && sameTitle(previous.title, step.title)) continue;
    steps.push(step);
  }
  return steps;
}

/**
 * Heading for an activity. Work no operator request or agent plan has named yet
 * borrows the caller's fallback (the job title for the first activity) so its
 * first step stays listed instead of being promoted into the heading.
 */
export function activityHeading(activity: ActivityTimelineActivity, fallback?: string): string {
  return activity.label || fallback?.trim() || activity.steps[0]?.title || "";
}
