/**
 * SSE event handler lookup table.
 *
 * Individual handlers are split into group files under ./handlers/.
 * This module re-assembles them into the single lookup table consumed
 * by the store's SSE dispatcher.
 */

export type { SSEHandler } from "./handlers/types";
export { enrichJob } from "./handlers/jobHandlers";
export { mergeTrackerOperations } from "./handlers/miscHandlers";

import type { SSEHandler } from "./handlers/types";
import type { JobSummary } from "./types";
import { jobHandlers } from "./handlers/jobHandlers";
import { transcriptHandlers } from "./handlers/transcriptHandlers";
import { timelineHandlers } from "./handlers/timelineHandlers";
import { approvalHandlers } from "./handlers/approvalHandlers";
import { miscHandlers } from "./handlers/miscHandlers";
import { orchestrationHandlers } from "./handlers/orchestrationHandlers";

// ---------------------------------------------------------------------------
// Lookup table
// ---------------------------------------------------------------------------

export const sseHandlers: Record<string, SSEHandler> = {
  "factory.phase": (state, payload) => {
    const id = payload.jobId;
    if (typeof id !== "string" || !state.jobs[id]) return null;
    const factory = payload.factory as JobSummary["factory"];
    if (!factory || !Array.isArray(factory.phases)) return null;
    return { jobs: { ...state.jobs, [id]: { ...state.jobs[id], factory } } };
  },
  "recipe.updated": (state, payload) => {
    const jobId = payload.jobId;
    if (typeof jobId !== "string") return null;
    return { recipeVersions: { ...state.recipeVersions, [jobId]: (state.recipeVersions[jobId] ?? 0) + 1 } };
  },
  ...jobHandlers,
  ...transcriptHandlers,
  ...timelineHandlers,
  ...approvalHandlers,
  ...miscHandlers,
  ...orchestrationHandlers,
};
