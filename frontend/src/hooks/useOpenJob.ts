import { useCallback } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

const DESKTOP_QUERY = "(min-width: 768px)";

/**
 * Opens a job in the contextual inspector on desktop (keeping the current view,
 * scope and filters) and as the full page on phones, where a side panel has no room.
 */
export function useOpenJob() {
  const navigate = useNavigate();
  const [, setParams] = useSearchParams();
  return useCallback((jobId: string) => {
    if (typeof window !== "undefined" && window.matchMedia?.(DESKTOP_QUERY).matches) {
      setParams((current) => {
        const next = new URLSearchParams(current);
        next.set("inspect", jobId);
        return next;
      });
      return;
    }
    navigate(`/jobs/${encodeURIComponent(jobId)}`);
  }, [navigate, setParams]);
}
