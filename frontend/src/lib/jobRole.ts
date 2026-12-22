import type { JobSummary } from "../store";

/** A coordinator (Foreman) orchestrates a project's work. It is not itself a work item. */
export function isCoordinator(job: Pick<JobSummary, "role">): boolean {
  return job.role === "coordinator";
}
