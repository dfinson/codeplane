import { useEffect, useRef, useState } from "react";
import { useStore, beginJobRead } from "../store";
import type { JobSummary } from "../store";
import { fetchJobs } from "../api/client";

const PAGE_SIZE = 100;
// Canceled jobs never appear on the board, so the server skips them. Completed
// jobs still load because resolution filtering happens on the client.
const BOARD_STATES = "preparing,queued,running,waiting_for_approval,review,completed,failed";

/**
 * Loads every unarchived job into the store. Live changes arrive through SSE;
 * events emitted while the stream was down are not replayed, so the load runs
 * again each time the stream reconnects after mount.
 */
export function useBoardJobs() {
  const connected = useStore((state) => state.connectionStatus === "connected");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [streamSync, setStreamSync] = useState(0);
  const wasConnected = useRef(connected);

  useEffect(() => {
    if (connected && !wasConnected.current) setStreamSync((n) => n + 1);
    wasConnected.current = connected;
  }, [connected]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    (async () => {
      let cursor: string | null = null;
      do {
        const readSeq = beginJobRead();
        const result = await fetchJobs({ state: BOARD_STATES, limit: PAGE_SIZE, archived: false, cursor: cursor ?? undefined });
        if (cancelled) return;
        useStore.getState().upsertJobs(result.items as JobSummary[], readSeq);
        cursor = result.hasMore ? result.cursor : null;
      } while (cursor);
    })()
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [attempt, streamSync]);

  return { loading, error, retry: () => setAttempt((n) => n + 1) };
}
