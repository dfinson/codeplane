import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { useStore } from "../store";
import { useInbox } from "./useInbox";

const LIVE_STATES = new Set(["preparing", "queued", "running", "waiting_for_approval", "review"]);

/**
 * Badges for the navigation: open inbox items per Project (`""` is the total)
 * and the Projects whose Foreman is live. Both derive from operational state,
 * the global inbox query and the job store, so the shell keeps no copy of its own.
 */
export function useShellIndicators() {
  const { data: items } = useInbox(null);
  const coordinatorKey = useStore(useShallow((state) =>
    Object.values(state.jobs)
      .filter((job) => job.role === "coordinator" && job.projectId && !job.archivedAt && LIVE_STATES.has(job.state))
      .map((job) => job.projectId as string)
      .sort(),
  ));

  const inboxCounts = useMemo(() => {
    const counts: Record<string, number> = { "": items?.length ?? 0 };
    for (const item of items ?? []) {
      if (item.projectId) counts[item.projectId] = (counts[item.projectId] ?? 0) + 1;
    }
    return counts;
  }, [items]);
  const coordinatorProjects = useMemo(() => new Set(coordinatorKey), [coordinatorKey]);

  return { inboxCounts, coordinatorProjects };
}
