import { useEffect, useState } from "react";
import { useStore, beginJobRead } from "../store";
import type { JobSummary } from "../store";
import { useSSE } from "./useSSE";
import { fetchJob, fetchJobTranscript, fetchApprovals, fetchJobSnapshot, ApiError } from "../api/client";
import { mergeTranscriptEntries } from "../lib/transcriptIdentity";

/**
 * Loads one session into the store and keeps it live: the job row, its
 * transcript, the turn snapshot and pending approvals, plus a job-scoped SSE
 * stream. Shared by every view that renders a single session's conversation.
 */
export function useJobHydration(jobId: string | undefined): { loading: boolean; loadError: string | null } {
  const hasJob = useStore((s) => (jobId ? !!s.jobs[jobId] : false));
  // The job whose initial read has finished. Tracking the id, not a boolean,
  // keeps a switch to an uncached job in the loading state from its first render.
  const [settledJobId, setSettledJobId] = useState<string | undefined>(undefined);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loading = !!jobId && !hasJob && settledJobId !== jobId;

  // Job-scoped stream: the backend sends transcript deltas and logs only here,
  // and the store dedups events the global stream also delivers.
  useSSE(jobId);

  useEffect(() => {
    if (!jobId) return;
    let cancelled = false;
    const readSeq = beginJobRead();
    setLoadError(null);
    fetchJob(jobId)
      .then((f) => {
        if (cancelled) return;
        useStore.getState().upsertJobs([f as JobSummary], readSeq);
      })
      .catch((err) => {
        console.error("Failed to fetch job", err);
        if (cancelled || (err instanceof ApiError && err.status === 404)) return;
        setLoadError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setSettledJobId(jobId);
      });
    return () => { cancelled = true; };
  }, [jobId]);

  useEffect(() => {
    if (!jobId) return;
    fetchJobTranscript(jobId).then((transcript) => {
      useStore.setState((s) => ({
        transcript: { ...s.transcript, [jobId]: mergeTranscriptEntries(transcript, s.transcript[jobId] ?? []) },
      }));
    }).catch((err) => console.error("Failed to fetch job transcript", err));
  }, [jobId]);

  useEffect(() => {
    if (!jobId) return;
    let cancelled = false;
    const readSeq = beginJobRead();
    fetchJobSnapshot(jobId)
      .then((snapshot) => {
        if (!cancelled) useStore.getState().hydrateJob(snapshot, readSeq);
      })
      .catch(() => { /* best-effort */ });
    return () => { cancelled = true; };
  }, [jobId]);

  // Pending approvals, so a late-joining client can still decide them.
  useEffect(() => {
    if (!jobId) return;
    let cancelled = false;
    fetchApprovals(jobId).then((approvals) => {
      if (cancelled) return;
      useStore.setState((s) => {
        const updated = { ...s.approvals };
        // A resolution that arrived over SSE while the list was in flight is newer than the list,
        // including one for a decision this client had not cached yet.
        for (const a of approvals) {
          if (!updated[a.id]?.resolvedAt && s.decisionMarks[a.id] !== "resolved") updated[a.id] = a;
        }
        return { approvals: updated };
      });
    }).catch((err) => { if (!cancelled) console.error("Failed to fetch approvals", err); });
    return () => { cancelled = true; };
  }, [jobId]);

  return { loading, loadError };
}
