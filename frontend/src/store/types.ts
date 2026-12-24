/**
 * Store type definitions — domain models used across the application.
 *
 * These mirror the CamelModel shapes from the backend. Components, hooks,
 * and services import these types to stay in sync with the store schema.
 */

import type {
  DiffFileModel, Job, SDKInfo, StoryResponse, TrackerOperationResponse, TranscriptPayload,
  RecipeStepInspection, RecipeAttemptInspection, RecipeRun, RecipeRunList, RecipeStepList,
  TaskLinkInspection, DecisionLink,
  RecipeAttemptControl, ReviewPreparation, ReviewHistoryPage, JobPendingDecisionPage,
} from "../api/types";

/** Connection status exposed to UI components. */
export type ConnectionStatus = "connected" | "connecting" | "reconnecting" | "disconnected";

/** Minimal job shape matching JobResponse from the backend. */
export interface JobSummary extends Omit<Job, "state" | "mode" | "resolution" | "mergeStatus" | "sdk" | "source" | "observationOnly"> {
  state: string;
  resolution?: string | null;
  mergeStatus?: string | null;
  conflictFiles?: string[] | null;
  resolutionError?: string | null;
  modelDowngraded?: boolean;
  requestedModel?: string | null;
  actualModel?: string | null;
  /** Current setup step for jobs in 'preparing' state (e.g. "creating_workspace"). */
  setupStep?: string | null;
  mode?: string;
  sdk?: Job["sdk"];
  source?: Job["source"];
  observationOnly?: Job["observationOnly"];
}

export interface ApprovalRequest {
  id: string;
  jobId: string;
  description: string;
  proposedAction: string | null;
  requestedAt: string;
  resolvedAt: string | null;
  resolution: string | null;
  requiresExplicitApproval: boolean;
  notes: string | null;
  /** "runtime" when CodePlane retired the request itself rather than a person deciding it. */
  resolvedBy?: string | null;
  /** "question" for an agent's non-blocking judgment call; other kinds gate an action. */
  kind?: string | null;
  question?: string | null;
  why?: string | null;
  recommendation?: string | null;
  alternatives?: string[];
  links?: DecisionLink[];
  /** Markdown the agent attached, such as the relevant specification excerpt. */
  specNote?: string | null;
  /** One plain sentence written by the summary sidecar; absent until it succeeds. */
  summary?: string | null;
  /** Plain-English account, written by the sidecar, of the policy condition that stopped the action. */
  stopReason?: string | null;
}

/** TraceForge governance verdict — surfaced natively (replaces the retired CP tier). */
export type RecommendedAction = "allow" | "warn" | "escalate" | "deny" | "transform";

/** A batch of actions awaiting operator approval (escalate/deny recommendations). */
export interface BatchApprovalAction {
  id: string;
  kind: string;
  recommendedAction: RecommendedAction;
  reasonCode: string;
  reason: string;
  riskScore: number | null;
  riskBand: string;
  effect: string | null;
  checkpointRef: string | null;
  description: string;
}

export interface BatchApproval {
  batchId: string;
  jobId: string;
  actions: BatchApprovalAction[];
  summary: string;
  requestedAt: string;
  resolvedAt: string | null;
  resolution: string | null;
}

export interface LogLine {
  jobId: string;
  seq: number;
  timestamp: string;
  level: string;
  message: string;
  context: Record<string, unknown> | null;
}

export interface TranscriptEntry extends Pick<TranscriptPayload,
  "metadata" | "pairingStatus" | "pairingReason" | "admissionStatus" | "executionStatus" | "operatorContent"> {
  jobId: string;
  eventId?: string;
  sequence?: number;
  timestamp: string;
  kind: string;
  content: string;
  // Rich fields — only present for specific transcript kinds
  title?: string;        // agent messages: optional annotation title
  turnId?: string;       // groups reasoning + tool_calls + message into one turn
  toolCallId?: string;   // pairs tool.call.started/completed
  toolName?: string;     // tool_call: identifier
  arguments?: string;    // tool_call: JSON-serialised arguments
  result?: string;       // tool_call: text output
  success?: boolean;     // tool_call: success flag
  toolIssue?: string;    // tool_call: short issue summary when attention is needed
  toolIntent?: string;   // tool_call: SDK-provided intent string (deterministic label)
  toolTitle?: string;    // tool_call: SDK-provided display title
  toolDisplay?: string;  // tool_call: deterministic per-tool label (e.g. "$ ls -la", "Read src/main.py")
  toolDisplayFull?: string;  // tool_call: same label without char truncation (for CSS-based responsive truncation)
  toolDurationMs?: number;  // tool_call: execution time in milliseconds
  toolVisibility?: string;  // tool_call: "hidden" | "collapsed" | "visible"
  // AI-generated group summary — patched in asynchronously via tool_group_summary SSE
  toolGroupSummary?: string;
  // Sidecar fields — present for sidecar transcript kinds
  sidecarName?: string;
  sidecarIcon?: string;
  sidecarDescription?: string;
  sidecarTemplateId?: string;
}

export interface PlanStep {
  planStepId?: string;
  label: string;
  status: PlanStepStatus;
  /** Position in the plan; the sidecar can insert sections mid-run. */
  order?: number;
  summary?: string;
  toolCount?: number;
  filesWritten?: string[];
  durationMs?: number;
}

export type PlanStepStatus = "done" | "active" | "pending" | "skipped" | "failed";
export const PLAN_STEP_STATUSES: readonly PlanStepStatus[] = ["done", "active", "pending", "skipped", "failed"];

export interface TimelineEntry {
  headline: string;
  headlinePast: string;
  summary: string;
  timestamp: string;
  active: boolean;
}

/** A single step in the activity timeline — one visible agent turn. */
export interface ActivityTimelineStep {
  turnId: string;
  title: string;
  activityId: string;
  planItemId?: string | null;
  /** Highest-severity governance recommendation seen during this turn. */
  recommendedAction?: RecommendedAction | null;
}

/** A retrospective grouping of steps in the activity timeline. */
export interface ActivityTimelineActivity {
  activityId: string;
  label: string;
  status: "active" | "done";
  steps: ActivityTimelineStep[];
  planItemId?: string | null;
  /** Version of the turn summary that set the label; refined labels outrank live ones. */
  labelVersion?: number;
}

/** Per-job activity timeline state. */
export interface ActivityTimelineState {
  activities: ActivityTimelineActivity[];
}

/** A single entry within a secondary session (reasoning, tool call, output, error). */
export interface SecondarySessionEntry {
  seq: number;
  kind: "reasoning" | "tool_call" | "output" | "error";
  content: string;
  toolName?: string | null;
  toolArgs?: string | null;
  durationMs?: number | null;
  toolResult?: string | null;
  toolDisplay?: string | null;
  toolDisplayFull?: string | null;
  toolSuccess?: boolean | null;
  toolIssue?: string | null;
  toolVisibility?: string | null;
}

/** A unified secondary session (preflight, sidecar, monitor, extractor). */
export interface SecondarySession {
  id: string;
  jobId: string;
  kind: "preflight" | "sidecar" | "monitor" | "extractor";
  name: string;
  icon: string;
  status: "running" | "completed" | "failed" | "timeout";
  startedAt: string;
  completedAt?: string | null;
  output?: string | null;
  inputTokens?: number;
  outputTokens?: number;
  costUsd?: number;
  entries: SecondarySessionEntry[];
}

/** Terminal session metadata tracked in the store. */
export interface TerminalSession {
  id: string;
  label: string;
  cwd?: string;
  jobId?: string | null;
}

/** Real-time index progress for a repo being onboarded. */

/** Structural warning emitted at step boundaries during execution. */

/** Context handoff — emitted when context crosses a session boundary. */
export interface ContextHandoff {
  jobId: string;
  source: "preflight" | "resume" | "resume_native" | "followup";
  sourceSessionId?: string | null;
  summary: string;
  content?: string | null;
  timestamp: string;
}

/** Orchestration kinds a job's feed shows; `task_link.updated` is project-wide and only refreshes views. */
export type OrchestrationKind =
  | "job.child_created"
  | "agent.spawned"
  | "agent.completed"
  | "agent.failed"
  | "peer.message_sent";

/** A job-scoped orchestration event, live from SSE or replayed from the job snapshot. Payload keys are camelCase. */
export interface OrchestrationEntry {
  id: string;
  jobId: string;
  kind: OrchestrationKind;
  timestamp: string;
  payload: Record<string, unknown>;
}

export interface AppState {
  jobPendingDecisionPages: Record<string, JobPendingDecisionPage>;
  reviewPreparations: Record<string, ReviewPreparation>;
  reviewHistoryPages: Record<string, ReviewHistoryPage>;
  recipeAttemptControls: Record<string, RecipeAttemptControl>;
  projectBoardVersion: number;
  taskLinkInspections: Record<string, TaskLinkInspection>;
  recipeCurrentRuns: Record<string, RecipeRun | null>;
  recipeRuns: Record<string, RecipeRun>;
  recipeRunHistoryPages: Record<string, RecipeRunList>;
  recipeStepPages: Record<string, RecipeStepList>;
  recipeStepInspections: Record<string, RecipeStepInspection>;
  recipeAttemptInspections: Record<string, RecipeAttemptInspection>;
  recipeVersions: Record<string, number>;
  // Data slices
  trackerOperations: Record<string, TrackerOperationResponse>;
  trackerOperationLoads: Record<string, {
    loading: boolean;
    loaded: boolean;
    error: string | null;
    requestVersion: number;
  }>;
  jobs: Record<string, JobSummary>;
  approvals: Record<string, ApprovalRequest>;
  // Decision ids already counted in openDecisionCount ("open") or already resolved,
  // independent of which approvals are displayed, so replays and late reads stay idempotent.
  decisionMarks: Record<string, "open" | "resolved">;
  batchApprovals: Record<string, BatchApproval>; // keyed by batchId
  logs: Record<string, LogLine[]>; // keyed by jobId
  transcript: Record<string, TranscriptEntry[]>; // keyed by jobId
  diffs: Record<string, DiffFileModel[]>; // keyed by jobId
  stories: Record<string, StoryResponse>; // keyed by jobId
  plans: Record<string, PlanStep[]>; // keyed by jobId
  timelines: Record<string, TimelineEntry[]>; // keyed by jobId
  activityTimelines: Record<string, ActivityTimelineState>; // keyed by jobId
  /** Unified secondary sessions — keyed by jobId, then sessionId. */
  secondarySessions: Record<string, Record<string, SecondarySession>>;
  /** Accumulated streaming text for in-progress agent messages, keyed by
   * "${jobId}:${turnId}" (or "${jobId}:__default__" when turnId is absent).
   * Cleared when the complete agent message arrives for that turn. */
  streamingMessages: Record<string, string>;
  /** Accumulated streaming tool output for in-progress tool execution, keyed by
   * "${jobId}:${toolCallId}" (or "${jobId}:${toolName}" as fallback).
   * Cleared when the tool_call completion arrives. */
  streamingToolOutput: Record<string, string>;
  /** Accumulated streaming reasoning text for in-progress thinking, keyed by
   * "${jobId}:${turnId}" (or "${jobId}:__default__" when turnId is absent).
   * Cleared when the complete reasoning message arrives for that turn. */
  streamingReasoning: Record<string, string>;
  /** Monotonically-increasing counter per job, bumped on each telemetry_updated
   * SSE event. Components watching this trigger a telemetry re-fetch. */
  telemetryVersions: Record<string, number>; // keyed by jobId
  /** Bumped after terminal artifact collection finishes so panels re-fetch. */
  artifactVersions: Record<string, number>; // keyed by jobId

  /** Context handoffs per job — shows what was passed between sessions. */
  contextHandoffs: Record<string, ContextHandoff[]>;
  /** Orchestration events per job (child jobs, sub-agents, peer notes). */
  orchestrationEvents: Record<string, OrchestrationEntry[]>;
  /** Sidecar titles per job, keyed by the operator message event they name. */
  conversationTitles: Record<string, Record<string, string>>;
  /** Bumped when a job's graph gains a child or peer edge, keyed by jobId. */
  graphVersions: Record<string, number>;
  /** Bumped on task_link.updated, keyed by projectId. */
  taskLinkVersions: Record<string, number>;

  // Terminal state
  terminalDrawerOpen: boolean;
  terminalDrawerHeight: number;
  terminalSessions: Record<string, TerminalSession>;
  activeTerminalTab: string | null;

  // SDK + model catalogue (loaded once at app startup)
  sdks: SDKInfo[];
  defaultSdk: string | null;
  sdksLoading: boolean;
  modelsBySdk: Record<string, { value: string; label: string }[]>;
  defaultModelBySdk: Record<string, string | null>;
  modelsLoadingBySdk: Record<string, boolean>;

  // UI state
  connectionStatus: ConnectionStatus;
  reconnectAttempt: number;
  /** Plan item ID being hovered — used to highlight linked activities. */
  /** Incremented when policy settings change via SSE — triggers re-fetch. */
  policySettingsVersion: number;
  /** Per-job heartbeat info — last activity timestamp and active tool. */
  jobHeartbeats: Record<string, { lastActivityAt: string; activeToolName?: string; activeToolSince?: string }>;

  // Actions
  hydrateTrackerOperations: (operations: TrackerOperationResponse[]) => void;
  loadTrackerOperations: (projectId: string) => Promise<void>;
  refreshTrackerOperations: () => Promise<void>;
  setConnectionStatus: (status: ConnectionStatus) => void;
  setReconnectAttempt: (attempt: number) => void;
  /** Fetches SDK list + models for the default SDK. Called once on app mount. */
  initSdksAndModels: () => Promise<void>;
  /** Fetches models for a specific SDK (no-op if already loaded). */
  loadModelsForSdk: (sdkId: string) => Promise<void>;
  dispatchSSEEvent: (eventType: string, data: unknown) => void;
  applySnapshot: (jobs: JobSummary[], approvals: ApprovalRequest[]) => void;
  /**
   * Merge fetched jobs into the store. `readSeq` comes from `beginJobRead()`,
   * taken before the request started; a read older than the last applied job
   * event or read only fills fields the store lacks.
   */
  upsertJobs: (jobs: JobSummary[], readSeq: number) => void;
  /**
   * Apply a local write (optimistic or confirmed) to an existing job. It orders
   * like an SSE event, so reads that started earlier cannot revert it.
   */
  patchJob: (jobId: string, patch: Partial<JobSummary>) => void;
  /**
   * Bulk-apply a full job snapshot from the hydration endpoint. `readSeq` comes
   * from `beginJobRead()`; a stale snapshot keeps the live job record,
   * approvals and streaming state and only fills missing slices.
   */
  hydrateJob: (snapshot: {
    job: JobSummary;
    logs: LogLine[];
    transcript: TranscriptEntry[];
    diff: DiffFileModel[];
    approvals: ApprovalRequest[];
    timeline: TimelineEntry[];
    steps?: Array<{ planStepId?: string; label: string; status: string; order?: number; summary?: string; toolCount?: number; filesWritten?: string[]; durationMs?: number }>;
    turnSummaries?: Array<Record<string, unknown>>;
    secondarySessions?: Array<{ id: string; kind: string; name: string; icon: string; status: string; startedAt: string; completedAt?: string | null; output?: string | null; inputTokens?: number; outputTokens?: number; costUsd?: number; entries?: Array<{ seq: number; kind: string; content: string; toolName?: string | null; toolArgs?: string | null; durationMs?: number | null; toolResult?: string | null; toolDisplay?: string | null; toolDisplayFull?: string | null; toolSuccess?: boolean | null; toolIssue?: string | null; toolVisibility?: string | null }> }>;
    contextHandoffs?: Array<{ source: string; sourceSessionId?: string | null; summary: string; content?: string | null; timestamp: string }>;
    orchestrationEvents?: Array<{ id: string; kind: string; timestamp: string; payload: Record<string, unknown> }>;
    conversationTitles?: Record<string, string>;
  }, readSeq: number) => void;

  // Terminal actions
  toggleTerminalDrawer: () => void;
  setTerminalDrawerHeight: (height: number) => void;
  setActiveTerminalTab: (id: string) => void;
  addTerminalSession: (session: TerminalSession) => void;
  removeTerminalSession: (id: string) => void;
  createTerminalSession: (opts?: { cwd?: string; jobId?: string; label?: string }) => void;
  setStory: (jobId: string, story: StoryResponse) => void;

}
