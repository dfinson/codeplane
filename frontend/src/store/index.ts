/**
 * Zustand store — single source of truth for application state.
 *
 * SSE events are processed through a central event dispatcher that
 * updates the store. Components read from the store via selectors.
 */

import { create } from "zustand";
import { fetchJob, fetchSDKs, fetchModels, fetchTrackerOperations, createTerminalSession as apiCreateTerminalSession, deleteTerminalSession as apiDeleteTerminalSession } from "../api/client";
import { sseHandlers, enrichJob, mergeTrackerOperations } from "./sseHandlers";
export { enrichJob } from "./sseHandlers";
import { deepSnakeToCamel, deriveJobStateFrame } from "./sseNormalize";
import { isOrchestrationKind, mergeOrchestrationEntries } from "./handlers/orchestrationHandlers";
import { applyTurnSummary } from "./handlers/timelineHandlers";
import { pathBasename } from "../lib/paths";
import { queryClient } from "../lib/queryClient";
import { INBOX_QUERY_KEY } from "../lib/queryKeys";
import { mergeTranscriptEntries, removePairedToolStarts } from "../lib/transcriptIdentity";

// Public store API: state types and selectors are consumed via `../store`.
export type {
  ConnectionStatus,
  JobSummary,
  ApprovalRequest,
  BatchApproval,
  LogLine,
  TranscriptEntry,
  PlanStep,
  SecondarySession,
  SecondarySessionEntry,
  ContextHandoff,
  OrchestrationEntry,
  TimelineEntry,
  ActivityTimelineStep,
  ActivityTimelineActivity,
  ActivityTimelineState,
  TerminalSession,
  AppState,
} from "./types";

// Re-export all selectors
export {
  selectTrackerOperations,
  selectTrackerOperationsForProject,
  selectTrackerOperationLoad,
  selectJobs,
  selectChildJobIndex,
  selectJobTitle,
  selectConnectionStatus,
  selectReconnectAttempt,
  selectApprovals,
  selectBatchApprovals,
  selectJobLogs,
  selectJobTranscript,
  selectJobDiffs,
  selectJobStory,
  selectStreamingToolOutput,
  selectStreamingReasoning,
  selectArchivedJobs,
  selectArchivedCount,
  selectActiveJobs,
  selectSignoffJobs,
  selectAttentionJobs,
  selectJobTimeline,
  selectJobPlan,
  selectActivityTimeline,
  selectSecondarySessions,
  selectContextHandoffs,
  selectOrchestrationEvents,
  selectConversationTitles,
  selectGraphVersion,
  selectTaskLinkVersion,
} from "./selectors";

import type {
  AppState,
  JobSummary,
  PlanStep,
  TimelineEntry,
  ActivityTimelineState,
  TerminalSession,
  SecondarySession,
  SecondarySessionEntry,
  ContextHandoff,
  OrchestrationEntry,
} from "./types";
import { PLAN_STEP_STATUSES } from "./types";

function pickDefaultModelId(models: Array<{ value: string; isDefault: boolean }>): string | null {
  const flagged = models.find((m) => m.isDefault);
  return flagged?.value ?? models[0]?.value ?? null;
}

type HydratedJobSnapshot = Parameters<AppState["hydrateJob"]>[0];
type HydratedSecondarySession = NonNullable<HydratedJobSnapshot["secondarySessions"]>[number];
type HydratedSecondarySessionEntry = NonNullable<HydratedSecondarySession["entries"]>[number];
type HydratedContextHandoff = NonNullable<HydratedJobSnapshot["contextHandoffs"]>[number];
type HydratedOrchestrationEvent = NonNullable<HydratedJobSnapshot["orchestrationEvents"]>[number];

function normalizeSecondarySessionEntry(entry: HydratedSecondarySessionEntry): SecondarySessionEntry {
  return {
    seq: entry.seq,
    kind: (["reasoning", "tool_call", "output", "error"].includes(entry.kind)
      ? entry.kind
      : "output") as SecondarySessionEntry["kind"],
    content: entry.content ?? "",
    toolName: entry.toolName ?? null,
    toolArgs: entry.toolArgs ?? null,
    durationMs: entry.durationMs ?? null,
    toolResult: entry.toolResult ?? null,
    toolDisplay: entry.toolDisplay ?? null,
    toolDisplayFull: entry.toolDisplayFull ?? null,
    toolSuccess: entry.toolSuccess ?? null,
    toolIssue: entry.toolIssue ?? null,
    toolVisibility: entry.toolVisibility ?? null,
  };
}

function normalizeSecondarySession(jobId: string, session: HydratedSecondarySession): SecondarySession {
  return {
    id: session.id,
    jobId,
    kind: (["preflight", "sidecar", "monitor", "extractor"].includes(session.kind)
      ? session.kind
      : "sidecar") as SecondarySession["kind"],
    name: session.name,
    icon: session.icon,
    status: (["running", "completed", "failed", "timeout"].includes(session.status)
      ? session.status
      : "running") as SecondarySession["status"],
    startedAt: session.startedAt,
    completedAt: session.completedAt ?? null,
    output: session.output ?? null,
    inputTokens: session.inputTokens ?? 0,
    outputTokens: session.outputTokens ?? 0,
    costUsd: session.costUsd ?? 0,
    entries: (session.entries ?? []).map(normalizeSecondarySessionEntry),
  };
}

function normalizeContextHandoff(jobId: string, handoff: HydratedContextHandoff): ContextHandoff {
  return {
    jobId,
    source: (["preflight", "resume", "resume_native", "followup"].includes(handoff.source)
      ? handoff.source
      : "preflight") as ContextHandoff["source"],
    sourceSessionId: handoff.sourceSessionId ?? null,
    summary: handoff.summary ?? "",
    content: handoff.content ?? null,
    timestamp: handoff.timestamp ?? "",
  };
}

function orchestrationFromSnapshot(jobId: string, events: HydratedJobSnapshot["orchestrationEvents"]): OrchestrationEntry[] {
  return (events ?? [])
    .filter((ev: HydratedOrchestrationEvent) => isOrchestrationKind(ev.kind))
    .map((ev: HydratedOrchestrationEvent) => ({
      id: ev.id,
      jobId,
      kind: ev.kind as OrchestrationEntry["kind"],
      timestamp: ev.timestamp,
      payload: deepSnakeToCamel(ev.payload ?? {}) as Record<string, unknown>,
    }));
}

function planStepsFromSnapshot(steps: HydratedJobSnapshot["steps"]): PlanStep[] {
  return (steps ?? [])
    .filter((p) => p.planStepId && p.label)
    .map((p) => ({
      planStepId: p.planStepId,
      label: p.label,
      status: ((PLAN_STEP_STATUSES as readonly string[]).includes(p.status) ? p.status as PlanStep["status"] : "pending"),
      order: p.order,
      summary: p.summary,
      toolCount: p.toolCount,
      filesWritten: p.filesWritten,
      durationMs: p.durationMs,
    }));
}

function secondarySessionsFromSnapshot(
  jobId: string,
  sessions: HydratedJobSnapshot["secondarySessions"],
): Record<string, SecondarySession> {
  return Object.fromEntries(
    (sessions ?? []).map((session) => {
      const normalizedSession = normalizeSecondarySession(jobId, session);
      return [normalizedSession.id, normalizedSession];
    }),
  );
}

// ---------------------------------------------------------------------------
// REST/SSE ordering for job records.
//
// Server timestamps cannot order a REST read against an SSE event: each event
// publisher stamps its own clock, unrelated to the row's updated_at. Instead
// the client orders both on one local counter. The backend publishes job
// events after committing them and SSE delivers them in order, so a read that
// starts after the client applied an event observes at least that state. A
// read that started before the last applied event or the last applied read
// may predate it and must not overwrite the job record.
// ---------------------------------------------------------------------------

/** Frequent job-record updates that never change lifecycle fields. */
const NON_ORDERING_JOB_EVENTS = new Set(["progress.headline"]);

// Inbox rows are open decisions, failed jobs, PRs needing attention and
// tracker deliveries needing a human (backend/persistence/inbox_repo.py).
const INBOX_EVENT = /^(permission\.|tracker\.|job\.(state_changed|failed|archived|resolved|pr_status_changed|title_updated))/;
const INBOX_REFRESH_DELAY_MS = 500;
let _inboxRefreshTimer: ReturnType<typeof setTimeout> | null = null;

/** Coalesce bursts of inbox-affecting events into one refetch. */
function scheduleInboxRefresh(): void {
  if (_inboxRefreshTimer !== null) return;
  _inboxRefreshTimer = setTimeout(() => {
    _inboxRefreshTimer = null;
    void queryClient.invalidateQueries({ queryKey: INBOX_QUERY_KEY });
  }, INBOX_REFRESH_DELAY_MS);
}

// Decision events shift openDecisionCount by a delta for immediate feedback,
// but a REST read that already counted the decision can land just before the
// event. Re-reading the job afterwards makes the server count authoritative.
const DECISION_COUNT_REFRESH_DELAY_MS = 500;
const _decisionCountRefreshTimers = new Map<string, ReturnType<typeof setTimeout>>();

function scheduleDecisionCountRefresh(jobId: string): void {
  if (_decisionCountRefreshTimers.has(jobId)) return;
  _decisionCountRefreshTimers.set(jobId, setTimeout(() => {
    _decisionCountRefreshTimers.delete(jobId);
    if (!useStore.getState().jobs[jobId]) return;
    const readSeq = beginJobRead();
    fetchJob(jobId)
      .then((job) => useStore.getState().upsertJobs([job as JobSummary], readSeq))
      .catch(() => { /* best-effort: the delta count stands until the next read */ });
  }, DECISION_COUNT_REFRESH_DELAY_MS));
}

let _jobOrderClock = 0;
const _jobAppliedSeq = new Map<string, number>();

/** Take before starting a REST read of job data; pass to upsertJobs/hydrateJob. */
export function beginJobRead(): number {
  return ++_jobOrderClock;
}

/** Forget applied-event ordering, e.g. between isolated test cases. */
export function resetJobReadOrder(): void {
  _jobOrderClock = 0;
  _jobAppliedSeq.clear();
  for (const timer of _decisionCountRefreshTimers.values()) clearTimeout(timer);
  _decisionCountRefreshTimers.clear();
}

function markJobEventApplied(jobId: string): void {
  _jobAppliedSeq.set(jobId, ++_jobOrderClock);
}

function isJobReadStale(jobId: string, readSeq: number): boolean {
  return readSeq < (_jobAppliedSeq.get(jobId) ?? 0);
}

function markJobReadApplied(jobId: string, readSeq: number): void {
  _jobAppliedSeq.set(jobId, Math.max(readSeq, _jobAppliedSeq.get(jobId) ?? 0));
}

function markChangedJobs(before: AppState["jobs"], after: AppState["jobs"], jobId: unknown): void {
  if (before === after) return;
  if (typeof jobId === "string") {
    if (before[jobId] !== after[jobId]) markJobEventApplied(jobId);
    return;
  }
  for (const id of Object.keys(after)) {
    if (before[id] !== after[id]) markJobEventApplied(id);
  }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------



// ---------------------------------------------------------------------------
// LRU eviction for per-job data — prevents unbounded memory growth.
// ---------------------------------------------------------------------------

/** Max jobs whose logs/transcript/diffs we keep in memory. */
const MAX_CACHED_JOBS = 30;

/** Track access order: most-recent jobId at the end. */
const _jobAccessOrder: string[] = [];

/** Mark a jobId as recently accessed; returns jobIds to evict (if over limit). */
function touchJob(jobId: string): string[] {
  const idx = _jobAccessOrder.indexOf(jobId);
  if (idx >= 0) _jobAccessOrder.splice(idx, 1);
  _jobAccessOrder.push(jobId);
  const evict: string[] = [];
  while (_jobAccessOrder.length > MAX_CACHED_JOBS) {
    evict.push(_jobAccessOrder.shift()!);
  }
  return evict;
}

/** Evict per-job data for stale jobs from a state snapshot. */
function evictStaleJobs(
  state: Pick<AppState, "logs" | "transcript" | "diffs" | "stories" | "plans" | "timelines" | "activityTimelines" | "secondarySessions" | "streamingMessages" | "streamingToolOutput" | "contextHandoffs" | "orchestrationEvents" | "conversationTitles" | "graphVersions">,
  evictIds: string[],
): Partial<AppState> | null {
  if (evictIds.length === 0) return null;
  const logs = { ...state.logs };
  const transcript = { ...state.transcript };
  const diffs = { ...state.diffs };
  const stories = { ...state.stories };
  const plans = { ...state.plans };
  const timelines = { ...state.timelines };
  const activityTimelines = { ...state.activityTimelines };
  const secondarySessions = { ...state.secondarySessions };
  const contextHandoffs = { ...state.contextHandoffs };
  const orchestrationEvents = { ...state.orchestrationEvents };
  const conversationTitles = { ...state.conversationTitles };
  const graphVersions = { ...state.graphVersions };
  let streamingMessages = state.streamingMessages;
  let streamingToolOutput = state.streamingToolOutput;
  let streamingChanged = false;
  let toolOutputChanged = false;
  for (const id of evictIds) {
    delete logs[id];
    delete transcript[id];
    delete diffs[id];
    delete stories[id];
    delete plans[id];
    delete timelines[id];
    delete activityTimelines[id];
    delete secondarySessions[id];
    delete contextHandoffs[id];
    delete orchestrationEvents[id];
    delete conversationTitles[id];
    delete graphVersions[id];
    // Clean streaming messages for evicted jobs
    for (const key of Object.keys(streamingMessages)) {
      if (key.startsWith(`${id}:`)) {
        if (!streamingChanged) { streamingMessages = { ...streamingMessages }; streamingChanged = true; }
        delete streamingMessages[key];
      }
    }
    for (const key of Object.keys(streamingToolOutput)) {
      if (key.startsWith(`${id}:`)) {
        if (!toolOutputChanged) { streamingToolOutput = { ...streamingToolOutput }; toolOutputChanged = true; }
        delete streamingToolOutput[key];
      }
    }
  }
  return { logs, transcript, diffs, stories, plans, timelines, activityTimelines, secondarySessions, streamingMessages, streamingToolOutput,   contextHandoffs, orchestrationEvents, conversationTitles, graphVersions };
}

/** Rebuild activity timeline state from a flat list of turn summary payloads (hydration). */
function _rebuildActivityTimeline(
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  summaries: Array<Record<string, any>>,
): ActivityTimelineState {
  // A merge points later summaries at a new turn; the replaced turn is not shown.
  const replacedTurnIds = new Set<string>();
  for (const s of summaries) {
    const replaces = s.replacesTurnId as string | null;
    if (replaces) replacedTurnIds.add(replaces);
  }
  let activities: ActivityTimelineState["activities"] = [];
  for (const s of summaries) {
    const turnId = (s.turnId as string | undefined) ?? "";
    if (replacedTurnIds.has(turnId)) continue;
    activities = applyTurnSummary(activities, {
      turnId,
      title: (s.title as string | undefined) ?? "",
      activityId: (s.activityId as string | undefined) ?? "",
      activityLabel: s.activityLabel as string | undefined,
      activityStatus: s.activityStatus as "active" | "done" | undefined,
      isNewActivity: s.isNewActivity as boolean | undefined,
      planItemId: (s.planItemId as string | null | undefined) ?? null,
      version: s.version as number | null | undefined,
    });
  }
  return { activities };
}
// ---------------------------------------------------------------------------
// Store creation
// ---------------------------------------------------------------------------

// Module-level singleton guard: ensures initSdksAndModels is only ever
// in-flight once, even if called concurrently from multiple components.
let _sdkInitPromise: Promise<void> | null = null;

/** Reset the SDK init guard — for use in tests only. */
export function _resetSdkInitForTesting() {
  _sdkInitPromise = null;
}

export const useStore = create<AppState>((set, get) => ({
  jobPendingDecisionPages: {},
  reviewPreparations: {},
  reviewHistoryPages: {},
  recipeAttemptControls: {},
  projectBoardVersion: 0,
  taskLinkInspections: {},
  recipeCurrentRuns: {},
  recipeRuns: {},
  recipeRunHistoryPages: {},
  recipeStepPages: {},
  recipeStepInspections: {},
  recipeAttemptInspections: {},
  recipeVersions: {},
  trackerOperations: {},
  trackerOperationLoads: {},
  jobs: {},
  approvals: {},
  decisionMarks: {},
  batchApprovals: {},
  logs: {},
  transcript: {},
  diffs: {},
  stories: {},
  plans: {},
  timelines: {},
  activityTimelines: {},
  secondarySessions: {},
  streamingMessages: {},
  streamingToolOutput: {},
  streamingReasoning: {},
  telemetryVersions: {},
  artifactVersions: {},
  contextHandoffs: {},
  orchestrationEvents: {},
  conversationTitles: {},
  graphVersions: {},
  taskLinkVersions: {},
  connectionStatus: "reconnecting",
  reconnectAttempt: 0,
  policySettingsVersion: 0,
  jobHeartbeats: {},

  // SDK + model catalogue
  sdks: [],
  defaultSdk: null,
  sdksLoading: true,
  modelsBySdk: {},
  defaultModelBySdk: {},
  modelsLoadingBySdk: {},

  // Terminal state
  terminalDrawerOpen: false,
  terminalDrawerHeight: 300,
  terminalSessions: {},
  activeTerminalTab: null,

  setConnectionStatus: (status) =>
    get().connectionStatus !== status && set({ connectionStatus: status }),

  setReconnectAttempt: (attempt) => set({ reconnectAttempt: attempt }),

  hydrateTrackerOperations: (operations) => set((state) => {
    const trackerOperations = mergeTrackerOperations(state.trackerOperations, operations);
    return trackerOperations === state.trackerOperations ? state : { trackerOperations };
  }),

  loadTrackerOperations: async (projectId) => {
    const previous = get().trackerOperationLoads[projectId];
    const requestVersion = (previous?.requestVersion ?? 0) + 1;
    set((state) => ({
      trackerOperationLoads: {
        ...state.trackerOperationLoads,
        [projectId]: { loading: true, loaded: previous?.loaded ?? false, error: null, requestVersion },
      },
    }));
    try {
      const response = await fetchTrackerOperations(projectId);
      // Do not remove absent rows: a list may predate an SSE event or a retry.
      get().hydrateTrackerOperations(response.items.filter((operation) => operation.projectRef === projectId));
      set((state) => state.trackerOperationLoads[projectId]?.requestVersion !== requestVersion ? state : ({
        trackerOperationLoads: {
          ...state.trackerOperationLoads,
          [projectId]: { loading: false, loaded: true, error: null, requestVersion },
        },
      }));
    } catch (error) {
      set((state) => state.trackerOperationLoads[projectId]?.requestVersion !== requestVersion ? state : ({
        trackerOperationLoads: {
          ...state.trackerOperationLoads,
          [projectId]: {
            loading: false,
            loaded: state.trackerOperationLoads[projectId]?.loaded ?? false,
            error: error instanceof Error ? error.message : String(error),
            requestVersion,
          },
        },
      }));
    }
  },

  refreshTrackerOperations: async () => {
    const state = get();
    const projectRefs = new Set([
      ...Object.keys(state.trackerOperationLoads),
      ...Object.values(state.trackerOperations).map((operation) => operation.projectRef),
    ]);
    await Promise.all([...projectRefs].map((projectRef) => get().loadTrackerOperations(projectRef)));
  },

  initSdksAndModels: async () => {
    // No-op if already done (success or failure)
    if (!get().sdksLoading) return;
    // Coalesce concurrent callers onto the same in-flight promise
    if (_sdkInitPromise) return _sdkInitPromise;
    _sdkInitPromise = (async () => {
      try {
        const r = await fetchSDKs();
        set({ sdks: r.sdks, defaultSdk: r.default, sdksLoading: false });
        // Pre-load models for the default SDK
        await get().loadModelsForSdk(r.default);
      } catch (err) {
        console.error("Failed to fetch SDKs", err);
        set({ sdksLoading: false });
      }
    })();
    return _sdkInitPromise;
  },

  loadModelsForSdk: async (sdkId: string) => {
    // Skip if already loaded or currently loading
    const state = get();
    if (state.modelsBySdk[sdkId] !== undefined || state.modelsLoadingBySdk[sdkId]) return;
    set((s) => ({ modelsLoadingBySdk: { ...s.modelsLoadingBySdk, [sdkId]: true } }));
    try {
      const models = await fetchModels(sdkId);
      const mapped = models
        .map((x) => ({
          value: String(x.id ?? x.name ?? ""),
          label: String(x.name ?? x.id ?? "unknown"),
          isDefault: Boolean(
            (typeof x.default === "boolean" && x.default) ||
            (typeof x.isDefault === "boolean" && x.isDefault) ||
            (typeof x.is_default === "boolean" && x.is_default),
          ),
        }))
        .filter((x) => x.value);
      set((s) => ({
        modelsBySdk: { ...s.modelsBySdk, [sdkId]: mapped.map(({ value, label }) => ({ value, label })) },
        defaultModelBySdk: { ...s.defaultModelBySdk, [sdkId]: pickDefaultModelId(mapped) },
        modelsLoadingBySdk: { ...s.modelsLoadingBySdk, [sdkId]: false },
      }));
    } catch (err) {
      console.error(`Failed to fetch models for SDK "${sdkId}"`, err);
      set((s) => ({
        modelsBySdk: { ...s.modelsBySdk, [sdkId]: [] },
        defaultModelBySdk: { ...s.defaultModelBySdk, [sdkId]: null },
        modelsLoadingBySdk: { ...s.modelsLoadingBySdk, [sdkId]: false },
      }));
    }
  },

  applySnapshot: (jobs, approvals) => {
    const jobMap = Object.fromEntries(jobs.map((j) => [j.id, enrichJob(j)]));
    const validApprovals = approvals.filter(
      (a) => jobMap[a.jobId]?.state === "waiting_for_approval",
    );
    set({
      jobs: jobMap,
      approvals: Object.fromEntries(validApprovals.map((a) => [a.id, a])),
    });
  },

  // List reads deliberately skip touchJob: refreshing a page of summaries must
  // not evict the detail caches of jobs the user recently opened.
  upsertJobs: (jobs, readSeq) => {
    if (jobs.length === 0) return;
    set((s) => {
      const updated = { ...s.jobs };
      for (const job of jobs) {
        const incoming = enrichJob(job);
        const current = updated[job.id];
        if (current && isJobReadStale(job.id, readSeq)) {
          // The read may predate an applied event: keep current fields and
          // only fill ones the store has never seen.
          updated[job.id] = { ...incoming, ...current };
        } else {
          updated[job.id] = current ? { ...current, ...incoming } : incoming;
          markJobReadApplied(job.id, readSeq);
        }
      }
      return { jobs: updated };
    });
  },

  patchJob: (jobId, patch) => {
    const current = get().jobs[jobId];
    if (!current) return;
    markJobEventApplied(jobId);
    set((s) => {
      const existing = s.jobs[jobId];
      if (!existing) return s;
      return { jobs: { ...s.jobs, [jobId]: { ...existing, ...patch } } };
    });
  },

  hydrateJob: (snapshot, readSeq) => {
    const jobId = snapshot.job.id;
    const evictIds = touchJob(jobId);
    set((s) => {
      const currentJob = s.jobs[jobId];
      const incomingJob = enrichJob(snapshot.job);
      // Build on the evicted slices so evicted jobs are not re-added below.
      const base = { ...s, ...evictStaleJobs(s, evictIds) };
      // Events carry eventIds, so live entries that arrived after the server
      // read are kept instead of being replaced by the older snapshot. Paired
      // tool starts are dropped: both are persisted but only one should render.
      const transcript = removePairedToolStarts(
        mergeTranscriptEntries(snapshot.transcript, base.transcript[jobId] ?? []),
      );
      const timeline = () => (snapshot.timeline ?? []).map((t: TimelineEntry) => ({ ...t, active: false }));
      const activity = () => _rebuildActivityTimeline(snapshot.turnSummaries ?? []);
      const plan = () => planStepsFromSnapshot(snapshot.steps);
      const sessions = () => secondarySessionsFromSnapshot(jobId, snapshot.secondarySessions);
      const handoffs = () => (snapshot.contextHandoffs ?? []).map((handoff) => normalizeContextHandoff(jobId, handoff));
      // Orchestration events carry ids, so live entries merge with the snapshot in either branch.
      const orchestration = mergeOrchestrationEntries(
        orchestrationFromSnapshot(jobId, snapshot.orchestrationEvents),
        base.orchestrationEvents[jobId] ?? [],
      );
      // Titles are keyed by message event, so live titles merge over the snapshot in either branch.
      const titles = { ...(snapshot.conversationTitles ?? {}), ...(base.conversationTitles[jobId] ?? {}) };

      // A decision marked resolved (e.g. omitted by a reconnect snapshot) rejects only a
      // still-pending REST row; a row carrying its resolution is answered history and is kept.
      const isResolvedLocally = (a: { id: string; resolution?: string | null }) =>
        s.decisionMarks[a.id] === "resolved" && !a.resolution;

      if (currentJob && isJobReadStale(jobId, readSeq)) {
        // The snapshot may predate an applied event. Keep the live job,
        // approvals and streaming state, and fill only slices never loaded.
        // Approvals the store has never seen are still added while the live
        // job waits for one, so an unrelated event cannot hide a pending request.
        // Questions do not hold the job in that state, so they are added in any state.
        const unseenApprovals = (snapshot.approvals ?? []).filter(
          (a) =>
            (a.kind === "question" || currentJob.state === "waiting_for_approval") &&
            !s.approvals[a.id] &&
            !isResolvedLocally(a),
        );
        return {
          ...(unseenApprovals.length > 0 && {
            approvals: { ...s.approvals, ...Object.fromEntries(unseenApprovals.map((a) => [a.id, a])) },
          }),
          logs: { ...base.logs, [jobId]: base.logs[jobId] ?? snapshot.logs },
          transcript: { ...base.transcript, [jobId]: transcript },
          diffs: { ...base.diffs, [jobId]: base.diffs[jobId] ?? snapshot.diff },
          stories: base.stories,
          jobs: { ...s.jobs, [jobId]: { ...incomingJob, ...currentJob } },
          timelines: { ...base.timelines, [jobId]: base.timelines[jobId] ?? timeline() },
          activityTimelines: { ...base.activityTimelines, [jobId]: base.activityTimelines[jobId] ?? activity() },
          plans: { ...base.plans, [jobId]: base.plans[jobId] ?? plan() },
          secondarySessions: { ...base.secondarySessions, [jobId]: base.secondarySessions[jobId] ?? sessions() },
          contextHandoffs: { ...base.contextHandoffs, [jobId]: base.contextHandoffs[jobId] ?? handoffs() },
          orchestrationEvents: { ...base.orchestrationEvents, [jobId]: orchestration },
          conversationTitles: { ...base.conversationTitles, [jobId]: titles },
          streamingMessages: base.streamingMessages,
          streamingToolOutput: base.streamingToolOutput,
        };
      }
      markJobReadApplied(jobId, readSeq);

      // Snapshot approvals win over the store's entries for this job, except pending rows resolved locally.
      const incomingJobApprovals = Object.fromEntries(
        (snapshot.approvals ?? []).filter((a) => !isResolvedLocally(a)).map((a) => [a.id, a]),
      );
      // Drop any in-flight streaming state for this job
      const dropJobKeys = <T,>(entries: Record<string, T>) => Object.fromEntries(
        Object.entries(entries).filter(([k]) => !k.startsWith(`${jobId}:`)),
      );
      return {
        logs: { ...base.logs, [jobId]: snapshot.logs },
        transcript: { ...base.transcript, [jobId]: transcript },
        diffs: { ...base.diffs, [jobId]: snapshot.diff },
        stories: base.stories,
        jobs: { ...s.jobs, [jobId]: currentJob ? { ...currentJob, ...incomingJob } : incomingJob },
        approvals: { ...s.approvals, ...incomingJobApprovals },
        streamingMessages: dropJobKeys(base.streamingMessages),
        streamingToolOutput: dropJobKeys(base.streamingToolOutput),
        timelines: { ...base.timelines, [jobId]: timeline() },
        activityTimelines: { ...base.activityTimelines, [jobId]: activity() },
        // Hydrate plan steps from snapshot so plan survives page refresh
        plans: { ...base.plans, [jobId]: plan() },
        // Hydrate secondary sessions (preflight, sidecars, monitors)
        secondarySessions: { ...base.secondarySessions, [jobId]: sessions() },
        contextHandoffs: { ...base.contextHandoffs, [jobId]: handoffs() },
        orchestrationEvents: { ...base.orchestrationEvents, [jobId]: orchestration },
        conversationTitles: { ...base.conversationTitles, [jobId]: titles },
      };
    });
  },
  dispatchSSEEvent: (eventType, data) => {
    const payload = data as Record<string, unknown>;
    if (
      typeof payload.jobId === "string" && typeof payload.attemptId === "string" &&
      ["message.user", "permission.requested", "permission.resolved"].includes(eventType)
    ) {
      const jobId = payload.jobId;
      set((state) => ({ recipeVersions: { ...state.recipeVersions, [jobId]: (state.recipeVersions[jobId] ?? 0) + 1 } }));
    }
    if (/^(job|recipe|permission|tracker|task_link)\./.test(eventType)) {
      set((state) => ({ projectBoardVersion: state.projectBoardVersion + 1 }));
    }
    if (INBOX_EVENT.test(eventType)) scheduleInboxRefresh();
    if ((eventType === "permission.requested" || eventType === "permission.resolved") && typeof payload.jobId === "string") {
      scheduleDecisionCountRefresh(payload.jobId);
    }

    // `snapshot` is a passthrough camelCase frame (not a traceforge event) and
    // never drives a derived state transition.
    const jobsBefore = get().jobs;
    if (eventType === "snapshot") {
      // A snapshot can drop decisions answered offline without replaying their
      // resolution, so the Inbox query cache must be refreshed explicitly.
      scheduleInboxRefresh();
      const handler = sseHandlers[eventType];
      if (handler) {
        const update = handler(get(), payload, get, eventType);
        if (update !== null) set(update);
      }
      markChangedJobs(jobsBefore, get().jobs, undefined);
      return;
    }

    // Primary handler for the dotted kind (may be absent, e.g. job.created /
    // job.canceled, which are expressed purely as a derived state frame).
    const handler = sseHandlers[eventType];
    if (handler) {
      const update = handler(get(), payload, get, eventType);
      if (update !== null) set(update);
    }

    // Re-derive the job-state transition the backend previously synthesized as
    // a secondary `job_state_changed` frame. Runs after the primary handler so
    // it observes the freshly-set state (idempotent, no-ops on unknown jobs).
    const derived = deriveJobStateFrame(eventType, payload);
    if (derived) {
      const stateHandler = sseHandlers["job.state_changed"];
      const update = stateHandler ? stateHandler(get(), derived, get, "job.state_changed") : null;
      if (update !== null) set(update);
    }

    // Any event that changed the job record orders later reads, except the
    // primary update of a non-ordering event (progress headline).
    if (derived || !NON_ORDERING_JOB_EVENTS.has(eventType)) markChangedJobs(jobsBefore, get().jobs, payload.jobId);
  },
  // ------------------------------------------------------------------
  // Terminal actions
  // ------------------------------------------------------------------

  toggleTerminalDrawer: () =>
    set((s) => ({ terminalDrawerOpen: !s.terminalDrawerOpen })),

  setTerminalDrawerHeight: (height) => set({ terminalDrawerHeight: height }),

  setActiveTerminalTab: (id) => set({ activeTerminalTab: id }),

  addTerminalSession: (session) =>
    set((s) => ({
      terminalSessions: { ...s.terminalSessions, [session.id]: session },
      activeTerminalTab: session.id,
      terminalDrawerOpen: true,
    })),

  removeTerminalSession: (id) =>
    set((s) => {
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      const { [id]: _removed, ...rest } = s.terminalSessions;
      // Delete the session on the backend (fire-and-forget)
      apiDeleteTerminalSession(id).catch((err) => console.error("Failed to delete terminal session", err));
      const remaining = Object.keys(rest);
      return {
        terminalSessions: rest,
        activeTerminalTab:
          s.activeTerminalTab === id
            ? remaining.length > 0
              ? remaining[remaining.length - 1]
              : null
            : s.activeTerminalTab,
        // Auto-close the drawer when no sessions remain
        terminalDrawerOpen: remaining.length > 0 ? s.terminalDrawerOpen : false,
      };
    }),

  createTerminalSession: async (opts) => {
    try {
      const data = await apiCreateTerminalSession({
        cwd: opts?.cwd ?? null,
        jobId: opts?.jobId ?? null,
        promptLabel: opts?.label ?? null,
      });

      const baseLabel = opts?.label || pathBasename(data.cwd) || "Terminal";

      // Auto-number duplicate labels so tabs are distinguishable (e.g. "main ×2")
      const existingLabels = Object.values(get().terminalSessions).map((s) => s.label);
      const collision = existingLabels.filter(
        (l) => l === baseLabel || l?.startsWith(baseLabel + " ×"),
      ).length;
      const label = collision > 0 ? `${baseLabel} ×${collision + 1}` : baseLabel;

      const session: TerminalSession = {
        id: data.id,
        label,
        cwd: data.cwd,
        jobId: data.jobId ?? opts?.jobId,
      };

      // On mobile, auto-maximise the drawer when opening a job terminal.
      // Cap at 50% of viewport height to match the drag-resize max for small screens.
      const isMobile = typeof window !== "undefined" && window.innerWidth < 768;
      const drawerHeight = isMobile
        ? Math.floor(window.innerHeight * 0.5)
        : get().terminalDrawerHeight;

      set((s) => ({
        terminalSessions: { ...s.terminalSessions, [session.id]: session },
        activeTerminalTab: session.id,
        terminalDrawerOpen: true,
        terminalDrawerHeight: drawerHeight,
      }));
    } catch (e) {
      console.error("[terminal] Error creating session:", e);
    }
  },


  setStory: (jobId, story) => set((state) => ({
    stories: { ...state.stories, [jobId]: story },
  })),

  // Structural review cache actions

}));

// Expose the store on window so Playwright capture scripts can inject
// test data (e.g. approval events) deterministically without relying on SSE timing.
if (typeof window !== "undefined") {
  (window as unknown as Record<string, unknown>)["__codeplane_store"] = useStore;
}
