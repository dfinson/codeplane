/**
 * Orchestration SSE handlers: child jobs, sub-agents, peer notes, chat
 * launches and task-link updates. Job-scoped kinds append a feed entry; all
 * kinds bump the version counters that graph, chat and task-chain views
 * watch to refetch.
 */

import type { AppState, OrchestrationEntry, OrchestrationKind } from "../types";
import type { SSEHandler } from "./types";

const JOB_KINDS: ReadonlySet<string> = new Set<OrchestrationKind>([
  "job.child_created",
  "agent.spawned",
  "agent.completed",
  "agent.failed",
  "peer.message_sent",
  "chat.job_launched",
]);

const ENVELOPE_KEYS = new Set(["jobId", "eventId", "timestamp", "kind", "metadata"]);

export function isOrchestrationKind(kind: string): kind is OrchestrationKind {
  return JOB_KINDS.has(kind);
}

/** Order by timestamp, dropping repeated ids (live and snapshot copies of one event). */
export function mergeOrchestrationEntries(...lists: OrchestrationEntry[][]): OrchestrationEntry[] {
  const byId = new Map<string, OrchestrationEntry>();
  for (const list of lists) {
    for (const entry of list) {
      if (!byId.has(entry.id)) byId.set(entry.id, entry);
    }
  }
  return [...byId.values()].sort((a, b) => timeOf(a.timestamp) - timeOf(b.timestamp));
}

function timeOf(timestamp: string): number {
  const ms = Date.parse(timestamp);
  return Number.isNaN(ms) ? 0 : ms;
}

function bump(versions: Record<string, number>, ...keys: unknown[]): Record<string, number> {
  const next = { ...versions };
  for (const key of keys) {
    if (typeof key === "string" && key) next[key] = (next[key] ?? 0) + 1;
  }
  return next;
}

function appendEntry(state: AppState, payload: Record<string, unknown>, kind: OrchestrationKind): Partial<AppState> | null {
  const jobId = payload.jobId;
  if (typeof jobId !== "string" || !jobId) return null;
  const timestamp = typeof payload.timestamp === "string" ? payload.timestamp : new Date().toISOString();
  const id = typeof payload.eventId === "string" && payload.eventId ? payload.eventId : `${kind}:${jobId}:${timestamp}`;
  const body: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(payload)) {
    if (!ENVELOPE_KEYS.has(key)) body[key] = value;
  }
  // chat.job_launched names its job in the event body too, as snapshot payloads do.
  if (kind === "chat.job_launched") body.jobId = jobId;
  const entry: OrchestrationEntry = { id, jobId, kind, timestamp, payload: body };
  return {
    orchestrationEvents: {
      ...state.orchestrationEvents,
      [jobId]: mergeOrchestrationEntries(state.orchestrationEvents[jobId] ?? [], [entry]),
    },
  };
}

const handleJobScoped: SSEHandler = (state, payload, _getFresh, eventType) => {
  if (!eventType || !isOrchestrationKind(eventType)) return null;
  const update: Partial<AppState> = { ...appendEntry(state, payload, eventType) };
  if (eventType === "job.child_created") {
    update.graphVersions = bump(state.graphVersions, payload.jobId, payload.childJobId);
  } else if (eventType === "peer.message_sent") {
    update.graphVersions = bump(state.graphVersions, payload.fromJobId, payload.toJobId);
  } else if (eventType === "chat.job_launched") {
    update.chatJobVersions = bump(state.chatJobVersions, payload.chatId);
  }
  return Object.keys(update).length > 0 ? update : null;
};

const handleTaskLinkUpdated: SSEHandler = (state, payload) => {
  const projectId = payload.projectId;
  if (typeof projectId !== "string" || !projectId) return null;
  return { taskLinkVersions: bump(state.taskLinkVersions, projectId) };
};

export const orchestrationHandlers: Record<string, SSEHandler> = {
  ...Object.fromEntries([...JOB_KINDS].map((kind) => [kind, handleJobScoped])),
  "task_link.updated": handleTaskLinkUpdated,
};
