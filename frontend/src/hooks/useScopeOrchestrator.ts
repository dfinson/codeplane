import { useStore } from "../store";
import { GLOBAL_PROJECT_ID, isCoordinator } from "../lib/jobRole";

/** The scope's orchestrator; a restarted one supersedes the older session. */
export function useScopeOrchestrator(projectId: string | null) {
  const ownProjectId = projectId ?? GLOBAL_PROJECT_ID;
  return useStore((state) => {
    let best: (typeof state.jobs)[string] | null = null;
    for (const job of Object.values(state.jobs)) {
      if (!isCoordinator(job) || job.archivedAt || job.projectId !== ownProjectId) continue;
      if (!best || Date.parse(job.updatedAt) > Date.parse(best.updatedAt)) best = job;
    }
    return best;
  });
}
