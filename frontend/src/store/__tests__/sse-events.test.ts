import { describe, it, expect, beforeEach, vi } from "vitest";
import { queryClient } from "../../lib/queryClient";
import { INBOX_QUERY_KEY } from "../../lib/queryKeys";
import {
  beginJobRead,
  resetJobReadOrder,
  useStore,
  selectJobs,
  selectApprovals,
  selectJobLogs,
  selectJobTranscript,
  selectJobDiffs,
  selectJobTimeline,
  selectJobPlan,
  selectActivityTimeline,
  selectStreamingToolOutput,
  selectStreamingReasoning,
  selectSecondarySessions,
  selectContextHandoffs,
  selectArchivedJobs,
  selectArchivedCount,
  selectActiveJobs,
  selectAttentionJobs,
  selectSignoffJobs,
  selectOrchestrationEvents,
  selectGraphVersion,
  selectTaskLinkVersion,
} from "../index";
import type { DiffFileModel, TrackerOperationResponse } from "../../api/types";
import { normalizeTFEvent } from "../sseNormalize";
import { toolOutputKey } from "../../lib/transcriptIdentity";
import { jobCostLabel } from "../../lib/jobCost";
import type {
  AppState,
  ActivityTimelineState,
  ApprovalRequest,
  ContextHandoff,
  JobSummary,
  LogLine,
  PlanStep,
  SecondarySession,
  TimelineEntry,
  TranscriptEntry,
} from "../index";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1",
    repo: "/repos/test",
    prompt: "Fix the bug",
    state: "running",
    sessionCount: 1, role: "worker", openDecisionCount: 0,
    baseRef: "main",
    worktreePath: "/repos/test",
    branch: "fix/bug",
    createdAt: "2025-01-01T00:00:00Z",
    updatedAt: "2025-01-01T00:00:00Z",
    completedAt: null,
    prUrl: null,
    ...overrides,
  };
}

it("does not apply stale USD provenance to a new unqualified telemetry total", () => {
  const job = makeJob({
    totalCostUsd: 1,
    costUsage: [{
      amount: "1", unit: "USD", currency: "USD", verified: true, producer: "claude", model: null,
      job_id: "job-1", execution_epoch: "epoch", role: "primary", source: "native-response",
    }],
  });
  useStore.setState({ jobs: { "job-1": job } });
  expect(jobCostLabel(job)).toBe("$1.00");
  useStore.getState().dispatchSSEEvent("telemetry.updated", { jobId: "job-1", totalCostUsd: 1, totalTokens: 10 });
  expect(jobCostLabel(useStore.getState().jobs["job-1"]!)).toBe("$1.00");
  useStore.getState().dispatchSSEEvent("telemetry.updated", { jobId: "job-1", totalCostUsd: 2.31 });
  expect(useStore.getState().jobs["job-1"]?.costUsage).toBeNull();
  expect(jobCostLabel(useStore.getState().jobs["job-1"]!)).toBeNull();
});

it("records a failed tool without terminating the Job or removing a sibling call", () => {
  useStore.setState({ jobs: { "job-1": makeJob() }, transcript: {}, streamingToolOutput: {} });
  const dispatch = (id: string, kind: string, session: string, payload: Record<string, unknown>) => {
    useStore.getState().dispatchSSEEvent(kind, normalizeTFEvent({
      id, kind, session_id: "job-1", timestamp: "2026-01-01T00:00:00Z", payload,
      metadata: { run_id: session, attempt_id: session, execution_epoch: "epoch" },
    }));
  };
  dispatch("start-a", "tool.call.started", "a", { tool_call_id: "same", tool_name: "write" });
  dispatch("start-b", "tool.call.started", "b", { tool_call_id: "same", tool_name: "write" });
  dispatch("chunk-a", "tool.result.chunk", "a", { tool_call_id: "same", content: "first" });
  dispatch("chunk-b", "tool.result.chunk", "b", { tool_call_id: "same", content: "second" });
  dispatch("failure", "tool.call.failed", "a", {
    tool_call_id: "same", tool_name: "write", error: "Permission denied", success: true,
  });

  const state = useStore.getState();
  expect(state.jobs["job-1"]?.state).toBe("running");
  expect(state.transcript["job-1"]?.map((entry) => entry.eventId)).toEqual(["start-b", "failure"]);
  expect(state.transcript["job-1"]?.[1]).toMatchObject({
    kind: "tool.call.failed", success: false, toolIssue: "Permission denied",
  });
  const sibling = state.transcript["job-1"]![0]!;
  expect(state.streamingToolOutput).toEqual({ [toolOutputKey(sibling)]: "second" });
  dispatch("failure", "tool.call.failed", "a", { tool_call_id: "same", error: "Permission denied" });
  expect(useStore.getState().transcript["job-1"]).toHaveLength(2);
});

it("retains distinct observed operator occurrences with identical text", () => {
  for (const source of ["first", "second"]) {
    useStore.getState().dispatchSSEEvent("message.user", normalizeTFEvent({
      id: source, kind: "message.user", session_id: "observed-job",
      payload: { content: "Identical text" },
      metadata: { integration_binding_id: "binding", namespace: ["observation-source", source] },
    }));
  }
  expect(useStore.getState().transcript["observed-job"]?.map((entry) => entry.eventId)).toEqual(["first", "second"]);
});

type HydratedSnapshot = Parameters<AppState["hydrateJob"]>[0];

it.each([
  "job.failed", "job.completed", "job.review", "job.state_changed",
  "permission.requested", "permission.resolved", "model.downgraded",
])("keeps %s from an attributed attempt out of Job-level state", (kind) => {
  const job = makeJob({ model: "chosen-model" });
  const sibling: ApprovalRequest = {
    id: "sibling", jobId: job.id, description: "Other pending decision", proposedAction: null,
    requestedAt: "2026-01-01T00:00:00Z", resolvedAt: null, resolution: null,
    requiresExplicitApproval: true, notes: null,
  };
  useStore.setState({ jobs: { [job.id]: job }, approvals: { sibling } });
  useStore.getState().dispatchSSEEvent(kind, normalizeTFEvent({
    id: `scoped-${kind}`, kind, session_id: job.id, timestamp: "2026-01-01T00:00:00Z",
    payload: {
      reason: "Attempt outcome", new_state: "failed", resolution: "rejected",
      approval_id: "attempt-gate", description: "Scoped decision",
      requested_model: "chosen-model", actual_model: "reported-model",
    },
    metadata: { attempt_id: "attempt", recipe_run_id: "run", execution_epoch: "epoch" },
  }));
  const after = useStore.getState().jobs[job.id]!;
  expect({ ...after, openDecisionCount: job.openDecisionCount }).toEqual(job);
  expect(useStore.getState().approvals.sibling).toBe(sibling);
});

it("retains identical prompt text from two authoritative sibling attempts", () => {
  for (const attempt of ["first", "second"]) {
    useStore.getState().dispatchSSEEvent("message.user", normalizeTFEvent({
      id: `event-${attempt}`, kind: "message.user", session_id: "job-1",
      payload: { content: "Identical prompt" },
      metadata: { attempt_id: attempt, run_id: `session-${attempt}`, execution_epoch: "epoch" },
    }));
  }
  expect(useStore.getState().transcript["job-1"]?.map((entry) => entry.eventId)).toEqual([
    "event-first", "event-second",
  ]);
});

function makeHydratedSnapshot(job: JobSummary, overrides: Partial<HydratedSnapshot> = {}): HydratedSnapshot {
  return {
    job,
    logs: [],
    transcript: [],
    diff: [],
    approvals: [],
    timeline: [],
    ...overrides,
  };
}

function makeCurrentJobSlice(jobId: string) {
  const approvals: Record<string, ApprovalRequest> = {
    "approval-current": {
      id: "approval-current",
      jobId,
      description: "Current approval",
      proposedAction: null,
      requestedAt: "2025-01-01T00:00:00Z",
      resolvedAt: null,
      resolution: null,
      requiresExplicitApproval: false,
      notes: null,
    },
  };
  const logs: LogLine[] = [
    {
      jobId,
      seq: 1,
      timestamp: "2025-01-01T00:00:00Z",
      level: "info",
      message: "Current log",
      context: null,
    },
  ];
  const transcript: TranscriptEntry[] = [
    {
      jobId,
      timestamp: "2025-01-01T00:00:00Z",
      kind: "message.assistant",
      content: "Current transcript",
    },
  ];
  const diffs: DiffFileModel[] = [
    { path: "current.ts", status: "modified", additions: 1, deletions: 0, hunks: [] },
  ];
  const plans: PlanStep[] = [
    {
      planStepId: "plan-current",
      label: "Current plan",
      status: "active",
      summary: "Keep this plan",
    },
  ];
  const timelines: TimelineEntry[] = [
    {
      headline: "Current headline",
      headlinePast: "Current headline",
      summary: "Current summary",
      timestamp: "2025-01-01T00:00:00Z",
      active: true,
    },
  ];
  const activityTimelines: Record<string, ActivityTimelineState> = {
    [jobId]: {
      activities: [
        {
          activityId: "activity-current",
          label: "Current activity",
          status: "active",
          steps: [
            {
              turnId: "turn-current",
              title: "Current turn",
              activityId: "activity-current",
            },
          ],
        },
      ],
    },
  };
  const secondarySessions: Record<string, Record<string, SecondarySession>> = {
    [jobId]: {
      "secondary-current": {
        id: "secondary-current",
        jobId,
        kind: "sidecar",
        name: "Current secondary",
        icon: "box",
        status: "running",
        startedAt: "2025-01-01T00:00:00Z",
        entries: [],
      },
    },
  };
  const contextHandoffs: Record<string, ContextHandoff[]> = {
    [jobId]: [
      {
        jobId,
        source: "resume",
        sourceSessionId: "session-current",
        summary: "Current handoff",
        content: "Current content",
        timestamp: "2025-01-01T00:00:00Z",
      },
    ],
  };

  return {
    jobs: {
      [jobId]: makeJob({
        id: jobId,
        state: "review",
        updatedAt: "2025-01-01T00:00:20Z",
      }),
    },
    approvals,
    logs: { [jobId]: logs },
    transcript: { [jobId]: transcript },
    diffs: { [jobId]: diffs },
    plans: { [jobId]: plans },
    timelines: { [jobId]: timelines },
    activityTimelines,
    secondarySessions,
    streamingMessages: { [`${jobId}:turn-current`]: "Current streaming message" },
    streamingToolOutput: { [`${jobId}:tool-current`]: "Current streaming tool output" },
    streamingReasoning: { [`${jobId}:turn-current`]: "Current streaming reasoning" },
    contextHandoffs,
  };
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

beforeEach(() => {
  resetJobReadOrder();
  useStore.setState({
    trackerOperations: {},
    trackerOperationLoads: {},
    jobs: {},
    approvals: {},
    decisionMarks: {},
    logs: {},
    transcript: {},
    diffs: {},
    plans: {},
    timelines: {},
    activityTimelines: {},
    secondarySessions: {},
    streamingMessages: {},
    streamingToolOutput: {},
    streamingReasoning: {},
    contextHandoffs: {},
    orchestrationEvents: {},
    graphVersions: {},
    taskLinkVersions: {},
    telemetryVersions: {},
    artifactVersions: {},
    jobHeartbeats: {},
    terminalSessions: {},
    connectionStatus: "disconnected",
  });
});

describe("REST read ordering against SSE events", () => {
  const jobId = "job-1";
  const snapshotOf = (overrides: Partial<JobSummary>, slices: Partial<HydratedSnapshot> = {}) =>
    makeHydratedSnapshot(makeJob({ id: jobId, ...overrides }), slices);

  it("keeps a terminal state when a snapshot read started before the terminal event", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("job.completed", { jobId, timestamp: "2025-01-01T00:00:05Z" });

    // The server stamped this row later than the event, but the read began first.
    useStore.getState().hydrateJob(snapshotOf({ state: "running", updatedAt: "2025-01-01T00:09:00Z" }), readSeq);

    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("completed");
  });

  it("accepts a snapshot read started after the event, including a resume back to running", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    useStore.getState().dispatchSSEEvent("job.completed", { jobId, timestamp: "2025-01-01T00:00:05Z" });
    const readSeq = beginJobRead();

    // Older server timestamp, newer read: timestamps play no part in ordering.
    useStore.getState().hydrateJob(snapshotOf({ state: "running", updatedAt: "2024-12-31T00:00:00Z" }), readSeq);

    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("running");
  });

  it("does not let an older REST response that resolves last overwrite a newer one", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, prompt: "initial" }) } });
    const olderRead = beginJobRead();
    const newerRead = beginJobRead();

    useStore.getState().upsertJobs([makeJob({ id: jobId, prompt: "newer", state: "review" })], newerRead);
    useStore.getState().upsertJobs([makeJob({ id: jobId, prompt: "older", state: "running" })], olderRead);
    let job = selectJobs(useStore.getState())[jobId]!;
    expect(job.prompt).toBe("newer");
    expect(job.state).toBe("review");

    useStore.getState().hydrateJob(snapshotOf({ prompt: "older", state: "running" }), olderRead);
    job = selectJobs(useStore.getState())[jobId]!;
    expect(job.prompt).toBe("newer");
    expect(job.state).toBe("review");
  });

  it("keeps live slices on a stale hydrate and fills only the ones never loaded", () => {
    const current = makeCurrentJobSlice(jobId);
    const withoutLogsAndDiffs: Partial<typeof current> = { ...current };
    delete withoutLogsAndDiffs.logs;
    delete withoutLogsAndDiffs.diffs;
    useStore.setState(withoutLogsAndDiffs);
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("merge.completed", { jobId, timestamp: "2025-01-01T00:00:30Z" });

    const staleLog: LogLine = {
      jobId, seq: 9, timestamp: "2025-01-01T00:00:10Z", level: "warn", message: "Snapshot log", context: null,
    };
    const staleTranscript: TranscriptEntry = {
      jobId, timestamp: "2025-01-01T00:00:10Z", kind: "message.assistant", content: "Snapshot transcript",
    };
    const staleDiff: DiffFileModel = { path: "snapshot.ts", status: "modified", additions: 9, deletions: 0, hunks: [] };
    useStore.getState().hydrateJob(
      snapshotOf({ state: "running" }, {
        logs: [staleLog],
        transcript: [staleTranscript],
        diff: [staleDiff],
        approvals: [{
          id: "approval-stale", jobId, description: "Stale approval", proposedAction: null,
          requestedAt: "2025-01-01T00:00:10Z", resolvedAt: null, resolution: null,
          requiresExplicitApproval: false, notes: null,
        }],
        timeline: [{
          headline: "Stale headline", headlinePast: "Stale headline", summary: "Stale summary",
          timestamp: "2025-01-01T00:00:10Z", active: false,
        }],
        steps: [{ planStepId: "plan-stale", label: "Stale plan", status: "pending", summary: "Replace this plan" }],
      }),
      readSeq,
    );

    const state = useStore.getState();
    expect(selectJobs(state)[jobId]?.state).toBe("review");
    expect(selectJobs(state)[jobId]?.mergeStatus).toBe("merged");
    expect(selectApprovals(state)).toEqual(current.approvals);
    expect(selectJobTimeline(jobId)(state)).toEqual(current.timelines[jobId]);
    expect(selectJobPlan(jobId)(state)).toEqual(current.plans[jobId]);
    expect(selectActivityTimeline(jobId)(state)).toEqual(current.activityTimelines[jobId]);
    expect(selectSecondarySessions(jobId)(state)).toEqual(current.secondarySessions[jobId]);
    expect(selectContextHandoffs(jobId)(state)).toEqual(current.contextHandoffs[jobId]);
    expect(selectStreamingToolOutput(jobId)(state)).toEqual({ "tool-current": "Current streaming tool output" });
    expect(selectStreamingReasoning(jobId)(state)).toEqual({ "turn-current": "Current streaming reasoning" });
    expect(state.streamingMessages[`${jobId}:turn-current`]).toBe("Current streaming message");
    // Slices the store never loaded come from the snapshot.
    expect(selectJobLogs(jobId)(state)).toEqual([staleLog]);
    expect(selectJobDiffs(jobId)(state)).toEqual([staleDiff]);
    // Transcript entries are append-only history, so both copies merge.
    expect(selectJobTranscript(jobId)(state)).toEqual([staleTranscript, ...current.transcript[jobId]!]);
  });

  it("adds unseen approvals from a stale hydrate while the live job waits for approval", () => {
    const resolved: ApprovalRequest = {
      id: "approval-resolved", jobId, description: "Resolved live", proposedAction: null,
      requestedAt: "2025-01-01T00:00:05Z", resolvedAt: "2025-01-01T00:00:06Z", resolution: "approved",
      requiresExplicitApproval: false, notes: null,
    };
    useStore.setState({
      jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) },
      approvals: { [resolved.id]: resolved },
    });
    const readSeq = beginJobRead();
    // An unrelated SSE event lands while the read is in flight.
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [makeJob({ id: jobId, state: "waiting_for_approval" })],
      pendingApprovals: [],
    });

    const pending: ApprovalRequest = { ...resolved, id: "approval-pending", resolvedAt: null, resolution: null };
    useStore.getState().hydrateJob(
      snapshotOf({ state: "waiting_for_approval" }, {
        approvals: [pending, { ...resolved, resolvedAt: null, resolution: null }],
      }),
      readSeq,
    );

    const approvals = selectApprovals(useStore.getState());
    expect(approvals["approval-pending"]).toEqual(pending);
    // A live entry the store already holds is not overwritten by the older read.
    expect(approvals["approval-resolved"]).toEqual(resolved);
  });

  it("orders reads after session.resumed and merge.completed", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "completed", mergeStatus: null }) } });
    const beforeResume = beginJobRead();
    useStore.getState().dispatchSSEEvent("session.resumed", { jobId, timestamp: "2025-01-01T00:01:00Z" });
    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "completed" })], beforeResume);
    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("running");

    const beforeMerge = beginJobRead();
    useStore.getState().dispatchSSEEvent("merge.completed", { jobId, timestamp: "2025-01-01T00:02:00Z" });
    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "running", mergeStatus: null })], beforeMerge);
    expect(selectJobs(useStore.getState())[jobId]?.mergeStatus).toBe("merged");
  });

  it("orders reads after a reconnect snapshot frame", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [makeJob({ id: jobId, state: "review" })],
      pendingApprovals: [],
    });
    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "running" })], readSeq);
    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("review");
  });

  it("does not let a progress headline make a later-starting read look stale", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("progress.headline", {
      jobId, headline: "Editing files", summary: "", timestamp: "2025-01-01T00:00:05Z",
    });

    useStore.getState().hydrateJob(snapshotOf({ state: "review" }), readSeq);

    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("review");
  });

  it("keeps a local patch when a read that started before it resolves later", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "review", archivedAt: null }) } });
    const readSeq = beginJobRead();
    useStore.getState().patchJob(jobId, { resolution: "discarded", archivedAt: "2025-01-01T00:03:00Z" });

    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "review", resolution: null, archivedAt: null })], readSeq);

    const job = selectJobs(useStore.getState())[jobId]!;
    expect(job.resolution).toBe("discarded");
    expect(job.archivedAt).toBe("2025-01-01T00:03:00Z");
  });

  it("fills fields the store has never seen from a stale list read", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("job.completed", { jobId, timestamp: "2025-01-01T00:00:05Z" });

    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "running", parentJobId: "job-parent" })], readSeq);

    const job = selectJobs(useStore.getState())[jobId]!;
    expect(job.state).toBe("completed");
    expect(job.parentJobId).toBe("job-parent");
  });

  it("applies a stale read for a job the store no longer holds", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("job.completed", { jobId, timestamp: "2025-01-01T00:00:05Z" });
    useStore.setState({ jobs: {} });

    useStore.getState().upsertJobs([makeJob({ id: jobId, state: "running", prompt: "From list" })], readSeq);
    expect(selectJobs(useStore.getState())[jobId]?.prompt).toBe("From list");

    useStore.setState({ jobs: {} });
    useStore.getState().hydrateJob(snapshotOf({ state: "review" }), readSeq);
    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("review");
  });

  it("applies a fresh read after rejecting a stale one", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const staleRead = beginJobRead();
    useStore.getState().dispatchSSEEvent("job.completed", { jobId, timestamp: "2025-01-01T00:00:05Z" });
    useStore.getState().hydrateJob(snapshotOf({ state: "running" }), staleRead);
    expect(selectJobs(useStore.getState())[jobId]?.state).toBe("completed");

    const freshRead = beginJobRead();
    useStore.getState().hydrateJob(snapshotOf({ state: "running", prompt: "Resumed" }), freshRead);

    const job = selectJobs(useStore.getState())[jobId]!;
    expect(job.state).toBe("running");
    expect(job.prompt).toBe("Resumed");
  });

  it("ignores a patch for a job the store does not hold", () => {
    useStore.setState({ jobs: {} });
    useStore.getState().patchJob(jobId, { archivedAt: "2025-01-01T00:03:00Z" });
    expect(selectJobs(useStore.getState())[jobId]).toBeUndefined();
  });

  it("keeps live transcript entries that arrived after the read on a fresh hydrate", () => {
    useStore.setState({ jobs: { [jobId]: makeJob({ id: jobId, state: "running" }) } });
    const readSeq = beginJobRead();
    useStore.getState().dispatchSSEEvent("message.user", normalizeTFEvent({
      id: "event-live", kind: "message.user", session_id: jobId,
      payload: { content: "Live prompt" },
      metadata: { run_id: "session-live", execution_epoch: "epoch" },
    }));

    const historical: TranscriptEntry = {
      jobId, eventId: "event-history", timestamp: "2025-01-01T00:00:00Z", kind: "message.assistant", content: "History",
    };
    useStore.getState().hydrateJob(snapshotOf({ state: "review" }, { transcript: [historical] }), readSeq);

    const state = useStore.getState();
    expect(selectJobs(state)[jobId]?.state).toBe("review");
    expect(selectJobTranscript(jobId)(state).map((entry) => entry.eventId)).toEqual(["event-history", "event-live"]);
  });
});

// ---- Additional SSE event types -------------------------------------------

describe("dispatchSSEEvent — additional events", () => {
  it("handles job_review with prUrl and resolution", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ progressHeadline: "Audit", progressSummary: "Reviewing shortcuts" }) } });
    useStore.getState().dispatchSSEEvent("job.review", {
      jobId: "job-1",
      prUrl: "https://github.com/pr/1",
      resolution: "merged",
      mergeStatus: "merged",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.state).toBe("review");
    expect(job.prUrl).toBe("https://github.com/pr/1");
    expect(job.resolution).toBe("merged");
    expect(job.failureReason).toBeNull();
    expect(job.progressHeadline).toBe("Audit");
    expect(job.progressSummary).toBe("Reviewing shortcuts");
  });

  it("handles job_review with model downgrade", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    useStore.getState().dispatchSSEEvent("job.review", {
      jobId: "job-1",
      modelDowngraded: true,
      requestedModel: "gpt-4",
      actualModel: "gpt-3.5",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.modelDowngraded).toBe(true);
    expect(job.requestedModel).toBe("gpt-4");
  });

  it("ignores job_review for unknown job", () => {
    useStore.getState().dispatchSSEEvent("job.review", {
      jobId: "unknown",
    });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("handles job_failed", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ progressHeadline: "Audit", progressSummary: "Reviewing shortcuts" }) } });
    useStore.getState().dispatchSSEEvent("job.failed", {
      jobId: "job-1",
      reason: "Timeout",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.state).toBe("failed");
    expect(job.failureReason).toBe("Timeout");
    expect(job.progressHeadline).toBe("Audit");
    expect(job.progressSummary).toBe("Reviewing shortcuts");
  });

  it("handles job_failed with default reason", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    useStore.getState().dispatchSSEEvent("job.failed", {
      jobId: "job-1",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.failureReason).toBe("Unknown error");
  });

  it("ignores job_failed for unknown job", () => {
    useStore.getState().dispatchSSEEvent("job.failed", {
      jobId: "unknown",
      reason: "Oops",
    });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("handles job_resolved", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "review" }) } });
    useStore.getState().dispatchSSEEvent("job.resolved", {
      jobId: "job-1",
      resolution: "merged",
      prUrl: "https://github.com/pr/1",
      conflictFiles: null,
      timestamp: "2025-01-01T02:00:00Z",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.resolution).toBe("merged");
    expect(job.prUrl).toBe("https://github.com/pr/1");
  });

  it("handles job_resolved with conflict", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "review" }) } });
    useStore.getState().dispatchSSEEvent("job.resolved", {
      jobId: "job-1",
      resolution: "conflict",
      conflictFiles: ["a.ts", "b.ts"],
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.conflictFiles).toEqual(["a.ts", "b.ts"]);
  });

  it("stores unresolved job_resolved errors", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "review" }) } });
    useStore.getState().dispatchSSEEvent("job.resolved", {
      jobId: "job-1",
      resolution: "unresolved",
      error: "Cherry-pick failed without conflict markers; check git configuration or hooks",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.resolution).toBe("unresolved");
    expect(job.resolutionError).toBe("Cherry-pick failed without conflict markers; check git configuration or hooks");
  });

  it("ignores job_resolved for unknown job", () => {
    useStore.getState().dispatchSSEEvent("job.resolved", {
      jobId: "unknown",
      resolution: "merged",
    });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("handles job_archived", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ state: "review" }) } });
    useStore.getState().dispatchSSEEvent("job.archived", {
      jobId: "job-1",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.archivedAt).toBeDefined();
    expect(typeof job.archivedAt).toBe("string");
  });

  it("ignores job_archived for unknown job", () => {
    useStore.getState().dispatchSSEEvent("job.archived", { jobId: "unknown" });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("handles diff_update and stores diffs", () => {
    const files = [{ path: "a.ts", status: "modified", additions: 1, deletions: 0, hunks: [] }];
    useStore.getState().dispatchSSEEvent("diff.updated", {
      jobId: "job-1",
      changedFiles: files,
    });
    expect(selectJobDiffs("job-1")(useStore.getState())).toEqual(files);
  });

  it("handles job_title_updated", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    useStore.getState().dispatchSSEEvent("job.title_updated", {
      jobId: "job-1",
      title: "New Title",
      branch: "feat/new",
    });
    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.title).toBe("New Title");
    expect(job.branch).toBe("feat/new");
  });

  it("ignores job_title_updated for unknown job", () => {
    useStore.getState().dispatchSSEEvent("job.title_updated", {
      jobId: "unknown",
      title: "Title",
    });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("handles agent_plan_updated — creates plan steps", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    useStore.getState().dispatchSSEEvent("plan.updated", {
      jobId: "job-1",
      steps: [
        { label: "Analyze code", status: "active" },
        { label: "Fix bugs", status: "pending" },
      ],
    });
    const plans = useStore.getState().plans["job-1"] ?? [];
    expect(plans).toHaveLength(2);
    expect(plans[0]?.label).toBe("Analyze code");
    expect(plans[0]?.status).toBe("active");
  });

  it("handles model_downgraded", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    useStore.getState().dispatchSSEEvent("model.downgraded", {
      jobId: "job-1",
      requestedModel: "gpt-4",
      actualModel: "gpt-3.5",
    });

    const job = selectJobs(useStore.getState())["job-1"]!;
    expect(job.modelDowngraded).toBe(true);
    expect(job.requestedModel).toBe("gpt-4");
    expect(job.actualModel).toBe("gpt-3.5");
  });

  it("does not replace a Job default with an attributed attempt model mismatch", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ model: "job-default" }) } });
    useStore.getState().dispatchSSEEvent("model.downgraded", normalizeTFEvent({
      kind: "model.downgraded", session_id: "job-1",
      payload: { requested_model: "attempt-request", actual_model: "attempt-actual" },
      metadata: { attempt_id: "attempt", execution_epoch: "epoch" },
    }));
    const job = useStore.getState().jobs["job-1"];
    expect(job?.model).toBe("job-default");
    expect(job?.modelDowngraded).not.toBe(true);
  });

  it("ignores model_downgraded for unknown job", () => {
    useStore.getState().dispatchSSEEvent("model.downgraded", {
      jobId: "unknown",
      requestedModel: "gpt-4",
      actualModel: "gpt-3.5",
    });
    expect(Object.keys(selectJobs(useStore.getState()))).toHaveLength(0);
  });

  it("transcript_update deduplicates", () => {
    useStore.getState().dispatchSSEEvent("message.assistant", {
      jobId: "job-1",
      eventId: "evt-1",
      sequence: 1,
      timestamp: "2025-01-01T00:00:00Z",
      kind: "message.assistant",
      content: "Hello",
    });
    useStore.getState().dispatchSSEEvent("message.assistant", {
      jobId: "job-1",
      eventId: "evt-1",
      sequence: 1,
      timestamp: "2025-01-01T00:00:00Z",
      kind: "message.assistant",
      content: "Hello",
    });
    expect(selectJobTranscript("job-1")(useStore.getState())).toHaveLength(1);
  });

  it("keeps distinct events that share a sequence value", () => {
    useStore.getState().dispatchSSEEvent("message.assistant", {
      jobId: "job-1",
      eventId: "evt-1",
      sequence: 0,
      timestamp: "2025-01-01T00:00:00Z",
      kind: "message.assistant",
      content: "First",
    });
    useStore.getState().dispatchSSEEvent("message.assistant", {
      jobId: "job-1",
      eventId: "evt-2",
      sequence: 0,
      timestamp: "2025-01-01T00:00:01Z",
      kind: "message.assistant",
      content: "Second",
    });
    expect(selectJobTranscript("job-1")(useStore.getState())).toHaveLength(2);
  });

  it("bumps artifact versions after collection completes", () => {
    useStore.getState().dispatchSSEEvent("artifacts.updated", {
      jobId: "job-1",
      collectionStatus: "completed",
    });
    expect(useStore.getState().artifactVersions["job-1"]).toBe(1);
  });
});

// ---- Archived job selectors -----------------------------------------------

describe("archived job selectors", () => {
  it("selectArchivedJobs returns only archived", () => {
    useStore.setState({
      jobs: {
        "j-1": makeJob({ id: "j-1", state: "review", archivedAt: "2025-01-01" }),
        "j-2": makeJob({ id: "j-2", state: "running" }),
      },
    });
    const archived = selectArchivedJobs(useStore.getState());
    expect(archived.map((j) => j.id)).toEqual(["j-1"]);
  });

  it("selectArchivedCount returns count of archived", () => {
    useStore.setState({
      jobs: {
        "j-1": makeJob({ id: "j-1", archivedAt: "2025-01-01" }),
        "j-2": makeJob({ id: "j-2", archivedAt: "2025-02-01" }),
        "j-3": makeJob({ id: "j-3" }),
      },
    });
    expect(selectArchivedCount(useStore.getState())).toBe(2);
  });

  it("dashboard selectors skip observation-only jobs in any state", () => {
    useStore.setState({
      jobs: {
        "j-1": makeJob({ id: "j-1", state: "running" }),
        "j-2": makeJob({ id: "j-2", state: "running", observationOnly: true }),
        "j-3": makeJob({ id: "j-3", state: "failed", observationOnly: true }),
        "j-4": makeJob({ id: "j-4", state: "review", observationOnly: true }),
      },
    });
    const state = useStore.getState();
    expect(selectActiveJobs(state).map((j) => j.id)).toEqual(["j-1"]);
    expect(selectAttentionJobs(state)).toEqual([]);
    expect(selectSignoffJobs(state)).toEqual([]);
  });
});

// ---- Stale approval eviction on job_state_changed -------------------------

describe("job_state_changed evicts stale approvals", () => {
  it("clears unresolved approvals when job leaves waiting_for_approval (server-restart recovery)", () => {
    useStore.setState({
      jobs: { "job-1": makeJob({ state: "waiting_for_approval" }) },
      approvals: {
        "a-1": {
          id: "a-1",
          jobId: "job-1",
          description: "Approve action",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
          notes: null,
        },
      },
    });

    // Server recovery sends job_state_changed back to running, no approval_resolved
    useStore.getState().dispatchSSEEvent("job.state_changed", {
      jobId: "job-1",
      newState: "running",
      timestamp: "2025-01-01T00:01:00Z",
    });

    const state = useStore.getState();
    expect(state.jobs["job-1"]?.state).toBe("running");
    expect(Object.keys(state.approvals)).toHaveLength(0);
  });

  it("keeps resolved approvals intact when job transitions state", () => {
    useStore.setState({
      jobs: { "job-1": makeJob({ state: "waiting_for_approval" }) },
      approvals: {
        "a-1": {
          id: "a-1",
          jobId: "job-1",
          description: "Approve action",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: "2025-01-01T00:01:00Z",
          resolution: "approved",
          requiresExplicitApproval: false,
          notes: null,
        },
      },
    });

    useStore.getState().dispatchSSEEvent("job.state_changed", {
      jobId: "job-1",
      newState: "running",
      timestamp: "2025-01-01T00:01:00Z",
    });

    const state = useStore.getState();
    expect(state.jobs["job-1"]?.state).toBe("running");
    // Already-resolved approval is not removed
    expect(state.approvals["a-1"]).toBeDefined();
  });

  it("keeps open agent questions when the job changes state", () => {
    useStore.setState({
      jobs: { "job-1": makeJob({ state: "running" }) },
      approvals: {
        "q-1": {
          id: "q-1",
          jobId: "job-1",
          kind: "question",
          description: "Keep the old API?",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
          notes: null,
        },
      },
    });

    useStore.getState().dispatchSSEEvent("job.state_changed", {
      jobId: "job-1",
      newState: "review",
      timestamp: "2025-01-01T00:01:00Z",
    });

    expect(useStore.getState().approvals["q-1"]).toBeDefined();
  });

  it("does not evict approvals for other jobs", () => {
    useStore.setState({
      jobs: {
        "job-1": makeJob({ id: "job-1", state: "waiting_for_approval" }),
        "job-2": makeJob({ id: "job-2", state: "waiting_for_approval" }),
      },
      approvals: {
        "a-1": {
          id: "a-1",
          jobId: "job-1",
          description: "job-1 approval",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
          notes: null,
        },
        "a-2": {
          id: "a-2",
          jobId: "job-2",
          description: "job-2 approval",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
          notes: null,
        },
      },
    });

    useStore.getState().dispatchSSEEvent("job.state_changed", {
      jobId: "job-1",
      newState: "running",
      timestamp: "2025-01-01T00:01:00Z",
    });

    const state = useStore.getState();
    expect(state.approvals["a-1"]).toBeUndefined();
    expect(state.approvals["a-2"]).toBeDefined();
  });
});

// ---- Snapshot SSE event filters stale approvals ---------------------------

describe("snapshot SSE event", () => {
  it("drops approvals whose job is not in waiting_for_approval (snapshot-only reconnect)", () => {
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [{ ...makeJob({ id: "job-1", state: "running" }) }],
      pendingApprovals: [
        {
          id: "a-1",
          jobId: "job-1",
          description: "Stale approval",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
        },
      ],
    });

    const state = useStore.getState();
    expect(state.jobs["job-1"]?.state).toBe("running");
    expect(Object.keys(state.approvals)).toHaveLength(0);
  });

  it("keeps approvals for jobs in waiting_for_approval", () => {
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [{ ...makeJob({ id: "job-1", state: "waiting_for_approval" }) }],
      pendingApprovals: [
        {
          id: "a-1",
          jobId: "job-1",
          description: "Live approval",
          proposedAction: null,
          requestedAt: "2025-01-01T00:00:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: false,
        },
      ],
    });

    const state = useStore.getState();
    expect(state.approvals["a-1"]).toBeDefined();
  });

  it("keeps agent questions for a running job across a snapshot and a stale hydrate", () => {
    const question = {
      id: "q-1",
      jobId: "job-1",
      description: "Keep the legacy endpoint?",
      proposedAction: null,
      requestedAt: "2025-01-01T00:00:00Z",
      resolvedAt: null,
      resolution: null,
      requiresExplicitApproval: true,
      kind: "question",
    } as ApprovalRequest;
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [{ ...makeJob({ id: "job-1", state: "running" }) }],
      pendingApprovals: [question],
    });
    expect(useStore.getState().approvals["q-1"]).toBeDefined();

    useStore.setState({ approvals: {} });
    const staleRead = beginJobRead();
    useStore.getState().dispatchSSEEvent("job.state_changed", {
      jobId: "job-1", previousState: "queued", newState: "running", timestamp: "2025-01-01T00:00:01Z",
    });
    useStore.getState().hydrateJob(
      makeHydratedSnapshot(makeJob({ id: "job-1", state: "running" }), { approvals: [question] }),
      staleRead,
    );
    expect(useStore.getState().approvals["q-1"]).toBeDefined();
  });

  it("drops cached questions a snapshot omits, unless requested after it was taken", () => {
    const question = (id: string, requestedAt: string) => ({
      id,
      jobId: "job-1",
      description: "Keep the legacy endpoint?",
      proposedAction: null,
      requestedAt,
      resolvedAt: null,
      resolution: null,
      requiresExplicitApproval: true,
      kind: "question",
    }) as ApprovalRequest;
    useStore.setState({
      approvals: {
        stale: question("stale", "2025-01-01T00:00:00Z"),
        newer: question("newer", "2025-01-01T00:10:00Z"),
        boundary: question("boundary", "2025-01-01T00:05:00Z"),
        other: { ...question("other", "2025-01-01T00:00:00Z"), jobId: "job-2" },
      },
    });
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [{ ...makeJob({ id: "job-1", state: "running" }) }],
      pendingApprovals: [],
      generatedAt: "2025-01-01T00:05:00Z",
    });
    const approvals = useStore.getState().approvals;
    expect(approvals.stale).toBeUndefined();
    expect(approvals.newer).toBeDefined();
    // Requested at the snapshot instant: the pending read may not have seen it, so it is kept.
    expect(approvals.boundary).toBeDefined();
    // job-2 is not in this job-scoped snapshot, so its question is left alone.
    expect(approvals.other).toBeDefined();

    // A replayed request for the question resolved offline does not reopen it.
    useStore.getState().dispatchSSEEvent("permission.requested", {
      approvalId: "stale", jobId: "job-1", description: "Keep the legacy endpoint?", kind: "question",
    });
    expect(useStore.getState().approvals.stale).toBeUndefined();
  });

  it("keeps the answered REST row of a question a snapshot dropped, but not a pending one", () => {
    const pending = {
      id: "q-answered",
      jobId: "job-1",
      description: "Keep the legacy endpoint?",
      proposedAction: null,
      requestedAt: "2025-01-01T00:00:00Z",
      resolvedAt: null,
      resolution: null,
      requiresExplicitApproval: true,
      kind: "question",
    } as ApprovalRequest;
    const answered = {
      ...pending,
      resolvedAt: "2025-01-01T00:01:00Z",
      resolution: "approved",
      notes: "Yes, keep it for one release.",
    } as ApprovalRequest;
    for (const stale of [false, true]) {
      useStore.setState({ approvals: { [pending.id]: pending }, decisionMarks: {} });
      useStore.getState().dispatchSSEEvent("snapshot", {
        jobs: [{ ...makeJob({ id: "job-1", state: "running" }) }],
        pendingApprovals: [],
        generatedAt: "2025-01-01T00:05:00Z",
      });
      expect(useStore.getState().approvals[pending.id]).toBeUndefined();

      const readSeq = beginJobRead();
      if (stale) {
        useStore.getState().dispatchSSEEvent("job.state_changed", {
          jobId: "job-1", previousState: "running", newState: "review", timestamp: "2025-01-01T00:06:00Z",
        });
      }
      // A REST read that still shows the question pending must not reopen it.
      useStore.getState().hydrateJob(
        makeHydratedSnapshot(makeJob({ id: "job-1", state: "running" }), { approvals: [pending] }),
        readSeq,
      );
      expect(useStore.getState().jobs["job-1"]!.state).toBe(stale ? "review" : "running");
      expect(useStore.getState().approvals[pending.id]).toBeUndefined();

      // The answered row with its operator notes is history and shows in the feed.
      useStore.getState().hydrateJob(
        makeHydratedSnapshot(makeJob({ id: "job-1", state: "running" }), { approvals: [answered] }),
        stale ? readSeq : beginJobRead(),
      );
      expect(useStore.getState().approvals[pending.id]).toEqual(answered);
    }
  });

  it("keeps counting decisions requested after the snapshot toward the job banner", () => {
    useStore.setState({
      approvals: {
        newer: {
          id: "newer",
          jobId: "job-1",
          description: "Keep the legacy endpoint?",
          proposedAction: null,
          requestedAt: "2025-01-01T00:10:00Z",
          resolvedAt: null,
          resolution: null,
          requiresExplicitApproval: true,
          kind: "question",
        } as ApprovalRequest,
      },
    });
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [{ ...makeJob({ id: "job-1", state: "running" }) }],
      pendingApprovals: [],
      generatedAt: "2025-01-01T00:05:00Z",
    });
    expect(useStore.getState().jobs["job-1"]?.openDecisionCount).toBe(1);
  });
});

describe("open decision count", () => {
  const requested = (approvalId: string, extra: Record<string, unknown> = {}) =>
    useStore.getState().dispatchSSEEvent("permission.requested", {
      approvalId,
      jobId: "job-1",
      description: "Run tests",
      ...extra,
    });
  const resolved = (approvalId: string) =>
    useStore.getState().dispatchSSEEvent("permission.resolved", {
      approvalId,
      jobId: "job-1",
      resolution: "approved",
      timestamp: "2025-01-01T00:01:00Z",
    });
  const count = () => useStore.getState().jobs["job-1"]?.openDecisionCount;

  beforeEach(() => {
    useStore.setState({ jobs: { "job-1": makeJob({ id: "job-1", state: "waiting_for_approval" }) } });
  });

  it("rises on a new decision and falls when it is resolved", () => {
    requested("a-1");
    requested("a-2", { batchManaged: true });
    expect(count()).toBe(2);
    resolved("a-1");
    expect(count()).toBe(1);
  });

  it("ignores a replayed request and a repeated resolution", () => {
    requested("a-1");
    requested("a-1");
    expect(count()).toBe(1);
    resolved("a-1");
    resolved("a-1");
    expect(count()).toBe(0);
  });

  it("never drops below zero", () => {
    resolved("unknown");
    expect(count()).toBe(0);
  });

  it("attaches the sidecar's summary to the open decision", () => {
    requested("a-1");
    useStore.getState().dispatchSSEEvent("permission.summarized", { approvalId: "a-1", summary: "Runs the unit tests." });
    expect(useStore.getState().approvals["a-1"]?.summary).toBe("Runs the unit tests.");
    expect(useStore.getState().approvals["a-1"]?.stopReason).toBeNull();
    useStore.getState().dispatchSSEEvent("permission.summarized", {
      approvalId: "a-1", summary: "Runs the unit tests.", stopReason: "The project policy asks before running commands that change files.",
    });
    expect(useStore.getState().approvals["a-1"]?.stopReason).toBe("The project policy asks before running commands that change files.");
    useStore.getState().dispatchSSEEvent("permission.summarized", { approvalId: "missing", summary: "x" });
    expect(useStore.getState().approvals["missing"]).toBeUndefined();
  });

  it("counts workflow-gate decisions without changing the job state", () => {
    useStore.setState({ jobs: { "job-1": makeJob({ id: "job-1", state: "running" }) } });
    requested("gate-1", { attemptId: "attempt-1" });
    expect(count()).toBe(1);
    expect(useStore.getState().jobs["job-1"]?.state).toBe("running");
    useStore.getState().dispatchSSEEvent("permission.resolved", {
      approvalId: "gate-1",
      jobId: "job-1",
      attemptId: "attempt-1",
      resolution: "rejected",
      timestamp: "2025-01-01T00:01:00Z",
    });
    expect(count()).toBe(0);
    expect(useStore.getState().jobs["job-1"]?.state).toBe("running");
  });

  it("derives counts from pending rows in a snapshot", () => {
    const pending = (id: string) => ({
      id,
      jobId: "job-1",
      description: "Pending",
      proposedAction: null,
      requestedAt: "2025-01-01T00:00:00Z",
      resolvedAt: null,
      resolution: null,
      requiresExplicitApproval: false,
    });
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [makeJob({ id: "job-1", state: "waiting_for_approval" }), makeJob({ id: "job-2" })],
      pendingApprovals: [pending("a-1"), pending("a-2")],
    });
    expect(count()).toBe(2);
    expect(useStore.getState().jobs["job-2"]?.openDecisionCount).toBe(0);
  });

  const pendingRow = (id: string) => ({
    id,
    jobId: "job-1",
    description: "Pending",
    proposedAction: null,
    requestedAt: "2025-01-01T00:00:00Z",
    resolvedAt: null,
    resolution: null,
    requiresExplicitApproval: false,
  });

  it("does not count a gate twice when a snapshot is followed by its replayed request", () => {
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [makeJob({ id: "job-1", state: "running" })],
      pendingApprovals: [pendingRow("gate-1")],
    });
    expect(count()).toBe(1);
    expect(useStore.getState().approvals["gate-1"]).toBeUndefined();
    requested("gate-1");
    expect(count()).toBe(1);
    resolved("gate-1");
    expect(count()).toBe(0);
  });

  it("does not reopen a decision resolved before this client cached it", () => {
    resolved("a-1");
    useStore.getState().dispatchSSEEvent("snapshot", {
      jobs: [makeJob({ id: "job-1", state: "waiting_for_approval" })],
      pendingApprovals: [pendingRow("a-1")],
    });
    requested("a-1");
    expect(useStore.getState().approvals["a-1"]).toBeUndefined();
    expect(count()).toBe(0);
  });

  it("replaces the delta with the server count when a REST read already counted the decision", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify(makeJob({ id: "job-1", state: "waiting_for_approval", openDecisionCount: 1 })),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    try {
      // A list read that started before the request already includes it.
      useStore.getState().upsertJobs([makeJob({ id: "job-1", state: "waiting_for_approval", openDecisionCount: 1 })], beginJobRead());
      requested("a-1");
      requested("a-1");
      expect(count()).toBe(2);
      await vi.advanceTimersByTimeAsync(500);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(count()).toBe(1);
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
});

// ---- Empty selector sentinels ---------------------------------------------

describe("selector sentinels", () => {
  it("selectJobLogs returns stable empty array", () => {
    const a = selectJobLogs("unknown")(useStore.getState());
    const b = selectJobLogs("unknown")(useStore.getState());
    expect(a).toBe(b); // Same reference
    expect(a).toEqual([]);
  });

  describe("tracker operation central dispatcher", () => {
    function operation(overrides: Partial<TrackerOperationResponse> = {}): TrackerOperationResponse {
      return {
        id: "op-1", operationId: "op-1", sourceKey: "source-1",
        projectId: "project-1", projectRef: "project-1", jobId: "job-1", jobRef: "job-1",
        taskLinkId: null, taskLinkRef: null, trackerLinkId: "link-1", trackerLinkRef: "link-1",
        provider: "github", baseUrl: "https://github.com", externalRef: "org/project",
        credentialIdRef: "credential-1", ticketRef: "org/repo#1",
        action: "comment", targetKind: "comment", value: "  Exact body\n\n ", normalizedValue: null, normalizedTarget: null,
        decisionId: "approval-1", decisionRef: "approval-1", decisionSnapshot: null,
        state: "uncertain", version: 3, retryOfId: null, providerReceipt: null,
        errorCode: "response_lost", errorDetail: "Response lost", reconciliation: null,
        createdAt: "2026-11-11T12:00:00Z", updatedAt: "2026-11-11T12:01:00Z",
        dispatchStartedAt: "2026-11-11T12:00:30Z", completedAt: null, ...overrides,
      };
    }

    it("preserves orphaned camelCase operation payloads through the TF boundary", () => {
      const incoming = operation({ jobId: null, trackerLinkId: null });
      const payload = normalizeTFEvent({
        kind: "tracker.operation_updated", session_id: "",
        payload: { operation: incoming },
      });
      useStore.getState().dispatchSSEEvent("tracker.operation_updated", payload);
      expect(useStore.getState().trackerOperations["op-1"]).toEqual(incoming);
      expect(useStore.getState().jobs).toEqual({});
    });

    it("rejects older and equal-version events after a newer reconciliation", () => {
      const applied = operation({ state: "applied", version: 6 });
      useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: applied });
      const currentMap = useStore.getState().trackerOperations;
      for (const version of [2, 5, 6]) {
        useStore.getState().dispatchSSEEvent("tracker.operation_updated", {
          operation: operation({ version }),
        });
      }
      expect(useStore.getState().trackerOperations).toBe(currentMap);
      expect(useStore.getState().trackerOperations["op-1"]).toEqual(applied);
    });

    it("does not overwrite an SSE-created row with an older REST list or an empty list", () => {
      useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: operation({ version: 5 }) });
      useStore.getState().hydrateTrackerOperations([operation({ state: "approved", version: 2 })]);
      useStore.getState().hydrateTrackerOperations([]);
      expect(useStore.getState().trackerOperations["op-1"]?.state).toBe("uncertain");
      expect(useStore.getState().trackerOperations["op-1"]?.version).toBe(5);
    });

    it.each(["rest", "sse"] as const)("accepts equal-version FK deletion through %s without replacing outcome evidence or resurrecting references", (source) => {
      const current = operation({
        state: "applied", version: 6,
        taskLinkId: "task-1", taskLinkRef: "task-1",
        providerReceipt: { id: "receipt-1", httpStatus: 200 },
        reconciliation: {
          resolution: "applied", evidence: "Verified receipt-1", actor: "operator",
          recordedAt: "2026-11-11T12:05:00Z",
        },
      });
      useStore.getState().hydrateTrackerOperations([current]);
      const deleted = {
        ...current,
        projectId: null, jobId: null, taskLinkId: null, trackerLinkId: null, decisionId: null,
        state: "uncertain" as const, value: "Stale body", providerReceipt: null, reconciliation: null,
      };
      if (source === "rest") {
        useStore.getState().hydrateTrackerOperations([deleted]);
      } else {
        useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: deleted });
      }
      const expected = {
        ...current,
        projectId: null, jobId: null, taskLinkId: null, trackerLinkId: null, decisionId: null,
      };
      expect(useStore.getState().trackerOperations["op-1"]).toEqual(expected);

      const deletedMap = useStore.getState().trackerOperations;
      for (const version of [5, 6]) {
        useStore.getState().hydrateTrackerOperations([{ ...current, version }]);
        useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: { ...current, version } });
      }
      expect(useStore.getState().trackerOperations).toBe(deletedMap);

      // Newer outcome evidence is valid, but cannot undo the deletion already
      // observed for the same immutable correlation references.
      useStore.getState().hydrateTrackerOperations([{
        ...current, version: 7, providerReceipt: { id: "receipt-2", httpStatus: 200 },
      }]);
      expect(useStore.getState().trackerOperations["op-1"]).toEqual({
        ...expected, version: 7, providerReceipt: { id: "receipt-2", httpStatus: 200 },
      });
    });

    it("allows first canonical approval binding but retains a later equal-version approval deletion", () => {
      const unbound = operation({ state: "awaiting_approval", version: 0, decisionId: null, decisionRef: null });
      useStore.getState().hydrateTrackerOperations([unbound]);
      const bound = { ...unbound, version: 1, decisionId: "approval-1", decisionRef: "approval-1" };
      useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: bound });
      expect(useStore.getState().trackerOperations["op-1"]?.decisionId).toBe("approval-1");

      useStore.getState().hydrateTrackerOperations([{ ...bound, decisionId: null }]);
      useStore.getState().dispatchSSEEvent("tracker.operation_updated", { operation: bound });
      useStore.getState().hydrateTrackerOperations([unbound]);
      expect(useStore.getState().trackerOperations["op-1"]).toEqual({ ...bound, decisionId: null });
    });

    it("does not interpret missing, older or differently referenced correlations as equal-version deletion", () => {
      const current = operation({ version: 4 });
      useStore.getState().hydrateTrackerOperations([current]);
      const currentMap = useStore.getState().trackerOperations;
      useStore.getState().hydrateTrackerOperations([
        { ...current, jobId: null, version: 3 },
        { ...current, jobId: null, jobRef: "other-job" },
        { ...current, decisionId: null, decisionRef: null },
        { ...current, decisionId: undefined },
      ]);
      expect(useStore.getState().trackerOperations).toBe(currentMap);
      expect(useStore.getState().trackerOperations["op-1"]).toEqual(current);
    });

    it("ignores malformed versions and mismatched immutable ownership", () => {
      const dispatch = useStore.getState().dispatchSSEEvent;
      dispatch("tracker.operation_updated", { operation: operation() });
      dispatch("tracker.operation_updated", { operation: operation({ projectRef: "other-project", version: 4 }) });
      for (const version of [-1, Number.NaN, 1.5]) {
        dispatch("tracker.operation_updated", { operation: operation({ version }) });
      }
      dispatch("tracker.operation_updated", { operation: null });
      expect(useStore.getState().trackerOperations["op-1"]?.projectRef).toBe("project-1");
      expect(useStore.getState().trackerOperations["op-1"]?.version).toBe(3);
    });
  });

  it("selectJobTranscript returns stable empty array", () => {
    const a = selectJobTranscript("unknown")(useStore.getState());
    const b = selectJobTranscript("unknown")(useStore.getState());
    expect(a).toBe(b);
  });

  it("selectJobDiffs returns stable empty array", () => {
    const a = selectJobDiffs("unknown")(useStore.getState());
    const b = selectJobDiffs("unknown")(useStore.getState());
    expect(a).toBe(b);
  });
});

describe("orchestration events", () => {
  const wire = (id: string, kind: string, jobId: string, payload: Record<string, unknown>, timestamp: string) =>
    useStore.getState().dispatchSSEEvent(kind, normalizeTFEvent({ id, kind, session_id: jobId, timestamp, payload }));

  it("appends job-scoped kinds to the feed with camelCase payloads and bumps graph versions", () => {
    wire("ev-child", "job.child_created", "parent", { child_job_id: "child", origin: "task_chain", task_link_id: "tl-1" }, "2026-01-01T00:00:02Z");
    wire("ev-agent", "agent.spawned", "parent", { agent_id: "a1", parent_agent_id: null, name: "Reviewer", description: "d" }, "2026-01-01T00:00:01Z");

    const state = useStore.getState();
    const feed = selectOrchestrationEvents("parent")(state);
    expect(feed.map((entry) => entry.id)).toEqual(["ev-agent", "ev-child"]);
    expect(feed[1]).toMatchObject({
      jobId: "parent", kind: "job.child_created", payload: { childJobId: "child", origin: "task_chain", taskLinkId: "tl-1" },
    });
    expect(feed[1]!.payload).not.toHaveProperty("jobId");
    expect(selectGraphVersion("parent")(state)).toBe(1);
    expect(selectGraphVersion("child")(state)).toBe(1);
  });

  it("drops a repeated event id", () => {
    for (let i = 0; i < 2; i++) wire("ev-1", "agent.completed", "job-1", { agent_id: "a1", duration_ms: 5 }, "2026-01-01T00:00:00Z");
    expect(selectOrchestrationEvents("job-1")(useStore.getState())).toHaveLength(1);
  });

  it("bumps both ends of a peer note", () => {
    wire("ev-peer", "peer.message_sent", "a", { message_id: "m", from_job_id: "a", to_job_id: "b", status: "accepted" }, "2026-01-01T00:00:00Z");
    const state = useStore.getState();
    expect(selectGraphVersion("a")(state)).toBe(1);
    expect(selectGraphVersion("b")(state)).toBe(1);
    expect(selectOrchestrationEvents("a")(state).map((entry) => entry.kind)).toEqual(["peer.message_sent"]);
  });

  it("orders entries by instant, not by timestamp text", () => {
    wire("ev-late", "agent.spawned", "job-1", { agent_id: "a1" }, "2026-01-01T01:00:00+01:00");
    wire("ev-early", "agent.spawned", "job-1", { agent_id: "a2" }, "2026-01-01T00:30:00Z");
    expect(selectOrchestrationEvents("job-1")(useStore.getState()).map((entry) => entry.id)).toEqual(["ev-late", "ev-early"]);
  });

  it("refreshes task links per project without adding a feed entry", () => {
    useStore.getState().dispatchSSEEvent("task_link.updated", { taskLinkId: "tl", projectId: "proj", jobId: "job-1", status: "done" });
    const state = useStore.getState();
    expect(selectTaskLinkVersion("proj")(state)).toBe(1);
    expect(state.orchestrationEvents).toEqual({});
  });

  it("merges snapshot events with live ones on hydrate, deduped by id", () => {
    useStore.setState({ jobs: { "job-1": makeJob() } });
    wire("ev-live", "agent.failed", "job-1", { agent_id: "a1", error: "boom" }, "2026-01-01T00:00:03Z");
    wire("ev-shared", "agent.spawned", "job-1", { agent_id: "a1", name: "Live copy" }, "2026-01-01T00:00:01Z");
    useStore.getState().hydrateJob(makeHydratedSnapshot(makeJob(), {
      orchestrationEvents: [
        { id: "ev-old", kind: "job.child_created", timestamp: "2026-01-01T00:00:00Z", payload: { child_job_id: "c", origin: "follow_up", task_link_id: null } },
        { id: "ev-shared", kind: "agent.spawned", timestamp: "2026-01-01T00:00:01Z", payload: { agent_id: "a1", name: "Snapshot copy" } },
        { id: "ev-ignored", kind: "task_link.updated", timestamp: "2026-01-01T00:00:02Z", payload: {} },
      ],
    }), beginJobRead());

    const feed = selectOrchestrationEvents("job-1")(useStore.getState());
    expect(feed.map((entry) => entry.id)).toEqual(["ev-old", "ev-shared", "ev-live"]);
    expect(feed[0]!.payload).toEqual({ childJobId: "c", origin: "follow_up", taskLinkId: null });
  });
});

describe("inbox invalidation", () => {
  it("coalesces a burst of inbox-affecting events into one refetch and ignores unrelated events", async () => {
    // Let any refresh scheduled by earlier tests (on real timers) fire first.
    await new Promise((resolve) => setTimeout(resolve, 600));
    vi.useFakeTimers();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue();
    try {
      const dispatch = useStore.getState().dispatchSSEEvent;
      dispatch("telemetry.updated", { jobId: "job-1", totalCostUsd: 1 });
      dispatch("diff.updated", { jobId: "job-1", changedFiles: [] });
      vi.runAllTimers();
      expect(invalidate).not.toHaveBeenCalled();

      dispatch("permission.requested", { jobId: "job-1", approvalId: "a1", description: "x" });
      dispatch("job.state_changed", { jobId: "job-1", newState: "running" });
      dispatch("tracker.operation_updated", {});
      vi.runAllTimers();
      expect(invalidate).toHaveBeenCalledTimes(1);
      expect(invalidate).toHaveBeenCalledWith({ queryKey: INBOX_QUERY_KEY });
    } finally {
      invalidate.mockRestore();
      vi.useRealTimers();
    }
  });

  it("refreshes the inbox after a reconnect snapshot", async () => {
    await new Promise((resolve) => setTimeout(resolve, 600));
    vi.useFakeTimers();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue();
    try {
      useStore.getState().dispatchSSEEvent("snapshot", { jobs: [], pendingApprovals: [] });
      vi.runAllTimers();
      expect(invalidate).toHaveBeenCalledWith({ queryKey: INBOX_QUERY_KEY });
    } finally {
      invalidate.mockRestore();
      vi.useRealTimers();
    }
  });
});