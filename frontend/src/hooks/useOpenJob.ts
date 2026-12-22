import { useCallback, useLayoutEffect, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useStore } from "../store";
import { orchestratorPath } from "../lib/jobRole";

const DESKTOP_QUERY = "(min-width: 768px)";

/**
 * Opens a job in the contextual inspector on desktop (keeping the current view,
 * scope and filters) and as the full page on phones, where a side panel has no room.
 * A project orchestrator is a conversation rather than a job, so it always opens
 * in its own Agents view.
 * The callback identity is stable so memoized cards do not re-render on navigation.
 */
export function useOpenJob() {
  const navigate = useNavigate();
  const [, setParams] = useSearchParams();
  const latest = useRef({ navigate, setParams });
  useLayoutEffect(() => {
    latest.current = { navigate, setParams };
  }, [navigate, setParams]);
  return useCallback((jobId: string) => {
    const job = useStore.getState().jobs[jobId];
    if (job?.role === "coordinator") {
      latest.current.navigate(orchestratorPath(job));
      return;
    }
    if (typeof window !== "undefined" && window.matchMedia?.(DESKTOP_QUERY).matches) {
      latest.current.setParams((current) => {
        const next = new URLSearchParams(current);
        next.set("inspect", jobId);
        return next;
      });
      return;
    }
    latest.current.navigate(`/jobs/${encodeURIComponent(jobId)}`);
  }, []);
}
