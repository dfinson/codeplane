/**
 * SSE client with exponential backoff reconnection.
 *
 * Connects to /api/events on mount, dispatches events to the Zustand store,
 * and handles reconnection with a Last-Event-ID query parameter (EventSource
 * does not support custom request headers).
 */

import { useCallback, useEffect, useRef } from "react";
import { fetchJob, fetchJobSnapshot } from "../api/client";
import { beginJobRead, useStore } from "../store";
import { normalizeTFEvent, type TFSessionEvent } from "../store/sseNormalize";
import type { JobSummary } from "../store";

/** Reconnection parameters per SPEC §3.5 */
const INITIAL_DELAY_MS = 1000;
const BACKOFF_MULTIPLIER = 2;
const MAX_DELAY_MS = 30_000;
const JITTER_MS = 500;

function jitter(): number {
  return Math.round((Math.random() - 0.5) * 2 * JITTER_MS);
}

// The global and job-scoped connections both receive a job's events, and
// streaming deltas and log lines are appended rather than replaced, so each
// event id is dispatched once across all connections.
const SEEN_EVENT_CAPACITY = 4096;
const seenEventIds = new Set<string>();

function claimEventId(id: string): boolean {
  if (seenEventIds.has(id)) return false;
  seenEventIds.add(id);
  if (seenEventIds.size > SEEN_EVENT_CAPACITY) {
    const oldest = seenEventIds.values().next().value;
    if (oldest !== undefined) seenEventIds.delete(oldest);
  }
  return true;
}

/** Test-only: forget dispatched event ids. */
export function resetSeenEventIds(): void {
  seenEventIds.clear();
}

// Handle named event types. Each name is a traceforge dotted event kind
// serialized on the SSE `event:` line (except `snapshot`, a bespoke
// camelCase frame). The listener unwraps the traceforge envelope and
// normalizes the payload before dispatching (see ../store/sseNormalize).
const STORE_EVENT_TYPES = [
  // Job lifecycle
  "job.created",
  "job.state_changed",
  "job.setup_progress",
  "job.review",
  "job.completed",
  "job.failed",
  "job.canceled",
  "job.resolved",
  "job.archived",
  "job.title_updated",
  "recipe.updated",
  "model.downgraded",
  "merge.completed",
  "merge.conflict",
  // Transcript / logs (dotted kinds all route to the transcript handler)
  "log",
  "message.user",
  "message.assistant",
  "message.system",
  "message.delta",
  "llm.reasoning.chunk",
  "tool.call.started",
  "tool.call.completed",
  "tool.call.failed",
  "tool.result.chunk",
  "sidecar.transcript",
  "sidecar.agent_message",
  "tool.group_summary",
  // Diffs
  "diff.updated",
  // Approvals / permissions
  "permission.requested",
  "permission.resolved",
  "permission.batch.requested",
  "permission.batch.resolved",
  "approval_requested",
  "approval_resolved",
  // Session
  "session.heartbeat",
  "session.resumed",
  "telemetry.updated",
  "artifacts.updated",
  "tracker.operation_updated",
  // Plan steps — the only step-level event the frontend handles
  "plan.step_updated",
  // Activity timeline
  "turn.summary",
  // Step reassignment (classifier moved turn to different plan item)
  "step.entries_reassigned",
  // Action policy governance classification
  "action.classified",
  "job_failed",
  // Policy settings changed (triggers settings panel refresh)
  "policy.settings_changed",
  // Unified secondary session events
  "secondary_session.started",
  "secondary_session.entry",
  "secondary_session.completed",
  // Context handoff visibility
  "context.handoff",
  // Orchestration: child jobs, sub-agents, peer notes, chat launches, task links
  "job.child_created",
  "agent.spawned",
  "agent.completed",
  "agent.failed",
  "peer.message_sent",
  "chat.job_launched",
  "task_link.updated",
  // Bespoke camelCase snapshot frame (not a traceforge event)
  "snapshot",
];
const LEGACY_EVENT_ALIASES: Record<string, string> = {
  approval_requested: "permission.requested",
  approval_resolved: "permission.resolved",
  job_failed: "job.failed",
};

export interface StoreEventListenerOptions {
  /** Called with each numeric event id, for Last-Event-ID resume. */
  onEventId?: (id: string) => void;
  /** Fetch a job missing from the store before applying its lifecycle event. Defaults to true. */
  fetchUnknownJobs?: boolean;
}

/** Register every store-backed SSE event kind on `es` and dispatch it into the store. */
export function attachStoreEventListeners(es: EventSource, options: StoreEventListenerOptions = {}): void {
  for (const eventType of STORE_EVENT_TYPES) {
    es.addEventListener(eventType, (ev: MessageEvent) => {
      if (ev.lastEventId && /^\d+$/.test(ev.lastEventId)) {
        options.onEventId?.(ev.lastEventId);
      }
      try {
        const data: unknown = JSON.parse(ev.data as string);
        const frameId = eventType === "snapshot" ? undefined : (data as TFSessionEvent | null)?.id;
        if (typeof frameId === "string" && frameId && !claimEventId(frameId)) return;
        // Defer to a macrotask so this Zustand set() never lands in the
        // same microtask checkpoint as React's useSyncExternalStore flush.
        // See the onopen comment in useSSE for the full explanation of #185.
        setTimeout(async () => {
          const { dispatchSSEEvent } = useStore.getState();
          const mappedEventType = LEGACY_EVENT_ALIASES[eventType] ?? eventType;

          // `snapshot` is a bespoke camelCase frame, not a traceforge
          // event — dispatch it through untouched.
          if (eventType === "snapshot") {
            dispatchSSEEvent(eventType, data as Record<string, unknown>);
            return;
          }

          if (LEGACY_EVENT_ALIASES[eventType]) {
            dispatchSSEEvent(mappedEventType, data as Record<string, unknown>);
            return;
          }

          const tfEvent = data as TFSessionEvent;

          // If a lifecycle transition arrives for a job not yet in the
          // store (e.g. created on another device), fetch the full job from
          // the REST API and insert it before dispatching so it appears on
          // the Kanban board without a page refresh.
          if (
            options.fetchUnknownJobs !== false &&
            (eventType === "job.created" ||
            eventType === "job.canceled" ||
            eventType === "job.state_changed")
          ) {
            const sid = tfEvent.session_id;
            if (sid && !useStore.getState().jobs[sid]) {
              try {
                const readSeq = beginJobRead();
                const job = await fetchJob(sid);
                useStore.getState().upsertJobs([job as unknown as JobSummary], readSeq);
              } catch {
                // Job may not be readable yet; the dispatch below is a safe
                // no-op for unknown jobs.
              }
            }
          }

          dispatchSSEEvent(mappedEventType, normalizeTFEvent(tfEvent));
        }, 0);
      } catch {
        // Ignore unparseable events
      }
    });
  }
}

export function useSSE(jobId?: string): { reconnect: () => void } {
  const lastEventIdRef = useRef<string | null>(null);
  const attemptRef = useRef(0);
  const connectRef = useRef<(() => void) | null>(null);
  const wasConnectedRef = useRef(false);

  useEffect(() => {
    let es: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let disposed = false;

    const { setConnectionStatus, setReconnectAttempt } = useStore.getState();

    function connect() {
      if (disposed) return;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      es?.close();
      es = null;
      connectRef.current = connect;

      let url = "/api/events";
      const params = new URLSearchParams();
      if (jobId) params.set("job_id", jobId);
      if (lastEventIdRef.current)
        params.set("Last-Event-ID", lastEventIdRef.current);
      if (params.toString()) url += `?${params.toString()}`;

      es = new EventSource(url);

      es.onopen = () => {
        const wasReconnect = wasConnectedRef.current || attemptRef.current > 0;
        attemptRef.current = 0;
        wasConnectedRef.current = true;
        // Defer the Zustand update to a macrotask (setTimeout 0) rather than a
        // microtask (queueMicrotask).  React 18's useSyncExternalStore schedules
        // its own flush via queueMicrotask; if our Zustand set() fires in the
        // same microtask checkpoint, concurrent flush callbacks can see stale
        // snapshots and trigger the "Too many re-renders" (React #185) loop.
        // A macrotask guarantees react's current render+commit fully complete
        // before any store update is processed.
        setTimeout(() => {
          if (disposed) return;
          setConnectionStatus("connected");
          setReconnectAttempt(0);
          // A global reconnect, including the manual button, must recover
          // persisted tracker outcomes outside the event replay window.
          if (!jobId) void useStore.getState().refreshTrackerOperations();
        }, 0);

        // After a reconnect, hydrate the scoped job's full state so the UI
        // catches up on anything missed beyond the SSE replay window.
        if (wasReconnect && jobId) {
          const readSeq = beginJobRead();
          fetchJobSnapshot(jobId)
            .then((snapshot) => {
              setTimeout(() => {
                useStore.getState().hydrateJob(snapshot, readSeq);
              }, 0);
            })
            .catch(() => {
              // Best-effort; SSE replay may still cover the gap.
            });
        }
      };

      attachStoreEventListeners(es, {
        onEventId: (id) => {
          lastEventIdRef.current = id;
        },
      });

      es.onerror = () => {
        es?.close();
        es = null;

        if (disposed) return;

        attemptRef.current += 1;

        setTimeout(() => {
          setConnectionStatus(wasConnectedRef.current ? "reconnecting" : "connecting");
          setReconnectAttempt(attemptRef.current);
        }, 0);

        if (reconnectTimer) clearTimeout(reconnectTimer);
        const delay = Math.min(
          INITIAL_DELAY_MS * BACKOFF_MULTIPLIER ** (attemptRef.current - 1),
          MAX_DELAY_MS
        );
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, delay + jitter());
      };
    }

    connect();

    return () => {
      disposed = true;
      connectRef.current = null;
      es?.close();
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, [jobId]);

  const reconnect = useCallback(() => {
    attemptRef.current = 0;
    useStore.getState().setConnectionStatus(wasConnectedRef.current ? "reconnecting" : "connecting");
    connectRef.current?.();
  }, []);

  return { reconnect };
}
