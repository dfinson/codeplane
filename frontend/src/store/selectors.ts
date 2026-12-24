/**
 * Zustand store selectors — stable selector functions for components.
 *
 * Using named selectors (instead of inline arrow functions in components)
 * prevents unnecessary re-renders and makes state dependencies explicit.
 */

import type { DiffFileModel, StoryResponse, TrackerOperationResponse } from "../api/types";
import type {
  AppState,
  ApprovalRequest,
  JobSummary,
  LogLine,
  TranscriptEntry,
  PlanStep,
  TimelineEntry,
  ActivityTimelineState,
} from "./types";

// Stable empty-array sentinels — MUST NOT be inline `?? []` because a new
// array literal is a new reference on every call, causing useSyncExternalStore
// to see a changed snapshot every render → infinite re-render loop (#185).
const EMPTY_LOGS: LogLine[] = [];
const EMPTY_TRANSCRIPT: TranscriptEntry[] = [];
const EMPTY_DIFFS: DiffFileModel[] = [];

export const selectJobs = (state: AppState) => state.jobs;
export const selectTrackerOperations = (state: AppState) => state.trackerOperations;
export const selectTrackerOperationLoad = (projectRef: string) => (state: AppState) =>
  state.trackerOperationLoads[projectRef];

export const selectTrackerOperationsForProject = (projectRef: string) => {
  let previous: AppState["trackerOperations"] | undefined;
  let operations: TrackerOperationResponse[] = [];
  return (state: AppState) => {
    if (state.trackerOperations !== previous) {
      previous = state.trackerOperations;
      operations = Object.values(previous)
        .filter((operation) => operation.projectRef === projectRef)
        .sort((a, b) => b.createdAt.localeCompare(a.createdAt) || a.id.localeCompare(b.id));
    }
    return operations;
  };
};
let childIndexSource: AppState["jobs"] | undefined;
let childIndex: Record<string, JobSummary[]> = {};

/** Loaded child jobs grouped by parent job id, newest first. Recomputed only when `state.jobs` changes. */
export const selectChildJobIndex = (state: AppState): Record<string, JobSummary[]> => {
  if (state.jobs !== childIndexSource) {
    childIndexSource = state.jobs;
    const next: Record<string, JobSummary[]> = {};
    for (const job of Object.values(state.jobs)) {
      if (job.parentJobId) (next[job.parentJobId] ??= []).push(job);
    }
    for (const children of Object.values(next)) {
      children.sort((a, b) => b.createdAt.localeCompare(a.createdAt) || a.id.localeCompare(b.id));
    }
    childIndex = next;
  }
  return childIndex;
};

export const selectJobTitle = (jobId: string | null | undefined) => (state: AppState) =>
  jobId ? state.jobs[jobId]?.title ?? null : null;

export const selectConnectionStatus = (state: AppState) =>
  state.connectionStatus;
export const selectReconnectAttempt = (state: AppState) =>
  state.reconnectAttempt;
export const selectApprovals = (state: AppState) => state.approvals;
export const selectBatchApprovals = (state: AppState) => state.batchApprovals;

const pendingDecisionIndex = new WeakMap<AppState["approvals"], Map<string, ApprovalRequest>>();

/** A job's first unresolved decision, indexed once per approvals snapshot. */
export const selectPendingDecision = (jobId: string) => (state: AppState) => {
  let index = pendingDecisionIndex.get(state.approvals);
  if (!index) {
    index = new Map();
    for (const approval of Object.values(state.approvals)) {
      if (!approval.resolvedAt && !index.has(approval.jobId)) {
        index.set(approval.jobId, approval);
      }
    }
    pendingDecisionIndex.set(state.approvals, index);
  }
  return index.get(jobId);
};

export const selectJobLogs = (jobId: string) => (state: AppState) =>
  state.logs[jobId] ?? EMPTY_LOGS;
export const selectJobTranscript = (jobId: string) => (state: AppState) =>
  state.transcript[jobId] ?? EMPTY_TRANSCRIPT;
export const selectJobDiffs = (jobId: string) => (state: AppState) =>
  state.diffs[jobId] ?? EMPTY_DIFFS;

const EMPTY_STORY: StoryResponse | null = null;
export const selectJobStory = (jobId: string) => (state: AppState) =>
  state.stories[jobId] ?? EMPTY_STORY;

// Structural analysis selectors

/** Select accumulated streaming tool output for a job, keyed by toolCallId. */
export const selectStreamingToolOutput = (jobId: string) => (state: AppState) => {
  const prefix = `${jobId}:`;
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(state.streamingToolOutput)) {
    if (key.startsWith(prefix)) {
      result[key.slice(prefix.length)] = value;
    }
  }
  return result;
};

/** Select accumulated streaming reasoning for a job, keyed by turnId. */
export const selectStreamingReasoning = (jobId: string) => (state: AppState) => {
  const prefix = `${jobId}:`;
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(state.streamingReasoning)) {
    if (key.startsWith(prefix)) {
      result[key.slice(prefix.length)] = value;
    }
  }
  return result;
};

// Shared ordering for archived job lists
function sortByUpdatedDesc(jobs: JobSummary[]): JobSummary[] {
  return jobs.sort(
    (a, b) =>
      new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime(),
  );
}

// Dashboard columns show top-level managed jobs only: child step jobs are
// represented by their parent, and observations have no managed execution.
function isDashboardJob(j: JobSummary): boolean {
  return !j.archivedAt && !j.parentJobId && !j.observationOnly && j.state !== "observing";
}

export const selectActiveJobs = (state: AppState): JobSummary[] =>
  sortByUpdatedDesc(
    Object.values(state.jobs).filter(
      (j) => isDashboardJob(j) && (j.state === "preparing" || j.state === "queued" || j.state === "running"),
    ),
  );

/** Jobs waiting on the operator: approvals, review, and unresolved completions. */
export const selectSignoffJobs = (state: AppState): JobSummary[] =>
  sortByUpdatedDesc(
    Object.values(state.jobs).filter(
      (j) =>
        isDashboardJob(j) &&
        (j.state === "waiting_for_approval" ||
          j.state === "review" ||
          (j.state === "completed" && (!j.resolution || j.resolution === "unresolved"))),
    ),
  );

export const selectAttentionJobs = (state: AppState): JobSummary[] =>
  sortByUpdatedDesc(
    Object.values(state.jobs).filter((j) => isDashboardJob(j) && j.state === "failed"),
  );

/** Archived jobs loaded into the store (for the history browser). */
export const selectArchivedJobs = (state: AppState): JobSummary[] =>
  sortByUpdatedDesc(
    Object.values(state.jobs).filter((j) => !!j.archivedAt),
  );

/** Count of archived jobs known to the store (badge hint). */
export const selectArchivedCount = (state: AppState): number =>
  Object.values(state.jobs).filter((j) => !!j.archivedAt).length;

const EMPTY_TIMELINE: TimelineEntry[] = [];
export const selectJobTimeline = (jobId: string) => (state: AppState) =>
  state.timelines[jobId] ?? EMPTY_TIMELINE;

const EMPTY_PLAN: PlanStep[] = [];
export const selectJobPlan = (jobId: string) => (state: AppState) =>
  state.plans[jobId] ?? EMPTY_PLAN;

const EMPTY_ACTIVITY_TIMELINE: ActivityTimelineState = { activities: [] };
export const selectActivityTimeline = (jobId: string) => (state: AppState) =>
  state.activityTimelines[jobId] ?? EMPTY_ACTIVITY_TIMELINE;

const EMPTY_SECONDARY_SESSIONS: Record<string, import("./types").SecondarySession> = {};
export const selectSecondarySessions = (jobId: string) => (state: AppState) =>
  state.secondarySessions[jobId] ?? EMPTY_SECONDARY_SESSIONS;

const EMPTY_CONTEXT_HANDOFFS: import("./types").ContextHandoff[] = [];
export const selectContextHandoffs = (jobId: string) => (state: AppState) =>
  state.contextHandoffs[jobId] ?? EMPTY_CONTEXT_HANDOFFS;

const EMPTY_ORCHESTRATION: import("./types").OrchestrationEntry[] = [];
export const selectOrchestrationEvents = (jobId: string) => (state: AppState) =>
  state.orchestrationEvents[jobId] ?? EMPTY_ORCHESTRATION;

const EMPTY_CONVERSATION_TITLES: Record<string, string> = {};
export const selectConversationTitles = (jobId: string) => (state: AppState) =>
  state.conversationTitles[jobId] ?? EMPTY_CONVERSATION_TITLES;

export const selectGraphVersion = (jobId: string | null | undefined) => (state: AppState) =>
  (jobId ? state.graphVersions[jobId] : undefined) ?? 0;


export const selectTaskLinkVersion = (projectId: string | null | undefined) => (state: AppState) =>
  (projectId ? state.taskLinkVersions[projectId] : undefined) ?? 0;
