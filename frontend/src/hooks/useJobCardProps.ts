import { useMemo } from "react";
import type { JobSummary } from "../store";
import { useOpenJob } from "./useOpenJob";
import { useProjects } from "./useProjects";

/**
 * Card dependencies resolved once per list rather than once per card, so a
 * board of memoized cards does not re-subscribe to routing and projects per card.
 */
export function useJobCardProps(scopeProjectId: string | null) {
  const onOpen = useOpenJob();
  const { data: projects } = useProjects();
  const projectNameOf = useMemo(() => {
    const names = new Map(projects?.map((p) => [p.id, p.name]));
    return (job: JobSummary): string | undefined =>
      !scopeProjectId && job.projectId ? names.get(job.projectId) : undefined;
  }, [projects, scopeProjectId]);
  return { onOpen, projectNameOf };
}
