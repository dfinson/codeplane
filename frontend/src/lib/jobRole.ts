import type { JobSummary } from "../store";

/** A coordinator (Foreman) orchestrates a project's work. It is not itself a work item. */
export function isCoordinator(job: Pick<JobSummary, "role">): boolean {
  return job.role === "coordinator";
}

/** Hidden project that owns the app-level orchestrator (backend GLOBAL_PROJECT_ID). */
export const GLOBAL_PROJECT_ID = "codeplane-global";

export function isGlobalOrchestrator(job: Pick<JobSummary, "role" | "projectId">): boolean {
  return isCoordinator(job) && job.projectId === GLOBAL_PROJECT_ID;
}

/** Where an orchestrator lives: Chat, never the job page or the Agents list. */
export function orchestratorPath(job: Pick<JobSummary, "id" | "projectId">): string {
  const chat = job.projectId && job.projectId !== GLOBAL_PROJECT_ID
    ? `/projects/id/${encodeURIComponent(job.projectId)}/chat`
    : "/chat";
  return `${chat}/${encodeURIComponent(job.id)}`;
}

export type Presence = "working" | "needs_you" | "ready" | "interrupted" | "ended";

/**
 * A coordinator is a persistent conversation, not a unit of work. The runtime
 * parks it in `review` between turns, which means "ready for your next
 * message", never "changes to review". Map job states to conversational presence.
 */
export function coordinatorPresence(state: string): Presence {
  switch (state) {
    case "waiting_for_approval": return "needs_you";
    case "review": return "ready";
    case "failed": return "interrupted";
    case "completed":
    case "canceled": return "ended";
    default: return "working";
  }
}
