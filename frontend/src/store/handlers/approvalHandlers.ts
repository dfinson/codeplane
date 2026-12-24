/**
 * Approval SSE event handlers.
 */

import type { ApprovalRequest, BatchApproval } from "../types";
import type { SSEHandler, AppState } from "./types";

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

/**
 * Shift a job's open-decision count so the board banner tracks live decisions.
 * Recipe-attempt decisions (workflow gates) count too, matching the REST count of
 * every unresolved decision row; only the job lifecycle transition ignores them.
 */
function adjustOpenDecisions(state: AppState, jobId: string | undefined, delta: number): Pick<AppState, "jobs"> | null {
  const job = jobId ? state.jobs[jobId] : undefined;
  if (!job) return null;
  const openDecisionCount = Math.max(0, (job.openDecisionCount ?? 0) + delta);
  if (openDecisionCount === job.openDecisionCount) return null;
  return { jobs: { ...state.jobs, [job.id]: { ...job, openDecisionCount } } };
}

export function handleApprovalRequested(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const approvalId = payload.approvalId as string;
  const mark = state.decisionMarks[approvalId];
  // A replayed request for a decision already resolved must not reopen it.
  if (mark === "resolved") return null;
  // Batch-managed requests still create a decision row, so they count too.
  const counted = mark || state.approvals[approvalId] ? null : adjustOpenDecisions(state, payload.jobId as string, 1);
  const marks = mark ? null : { decisionMarks: { ...state.decisionMarks, [approvalId]: "open" as const } };
  if (payload.batchManaged === true) return counted || marks ? { ...counted, ...marks } : null;
  const approval: ApprovalRequest = {
    id: approvalId,
    jobId: payload.jobId as string,
    description: payload.description as string,
    proposedAction: (payload.proposedAction as string | null) ?? null,
    requestedAt: (payload.timestamp as string) ?? new Date().toISOString(),
    resolvedAt: null,
    resolution: null,
    requiresExplicitApproval: (payload.requiresExplicitApproval as boolean) ?? false,
    notes: null,
  };
  if (payload.kind === "question") {
    Object.assign(approval, {
      kind: "question",
      question: (payload.question as string | null) ?? null,
      why: (payload.why as string | null) ?? null,
      recommendation: (payload.recommendation as string | null) ?? null,
      alternatives: Array.isArray(payload.alternatives) ? (payload.alternatives as string[]) : [],
      links: Array.isArray(payload.links) ? (payload.links as ApprovalRequest["links"]) : [],
      specNote: (payload.specNote as string | null) ?? null,
    });
  }
  return {
    ...counted,
    ...marks,
    approvals: { ...state.approvals, [approval.id]: approval },
  };
}

export function handleApprovalResolved(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const approvalId = payload.approvalId as string;
  const existing = state.approvals[approvalId];
  if (existing?.resolution || state.decisionMarks[approvalId] === "resolved") return null;
  const counted = adjustOpenDecisions(state, (payload.jobId as string | undefined) ?? existing?.jobId, -1);
  // Kept even when the approval was never cached, so a later list read cannot reinsert it as pending.
  const decisionMarks = { ...state.decisionMarks, [approvalId]: "resolved" as const };
  if (existing) {
    return {
      ...counted,
      decisionMarks,
      approvals: {
        ...state.approvals,
        [approvalId]: {
          ...existing,
          resolution: payload.resolution as string,
          resolvedAt: payload.timestamp as string,
          resolvedBy: (payload.resolvedBy as string | null | undefined) ?? existing.resolvedBy ?? null,
          notes: (payload.notes as string | null | undefined) ?? existing.notes,
        },
      },
    };
  }
  return { ...counted, decisionMarks };
}

export function handleApprovalSummarized(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const existing = state.approvals[payload.approvalId as string];
  const summary = payload.summary;
  if (!existing || typeof summary !== "string" || !summary) return null;
  const stopReason = typeof payload.stopReason === "string" && payload.stopReason ? payload.stopReason : null;
  if (existing.summary === summary && (existing.stopReason ?? null) === stopReason) return null;
  return { approvals: { ...state.approvals, [existing.id]: { ...existing, summary, stopReason } } };
}

export function handleBatchApprovalRequested(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const actions = (payload.actions as Array<Record<string, unknown>>) ?? [];
  const batch: BatchApproval = {
    batchId: payload.batchId as string,
    jobId: payload.jobId as string,
    actions: actions.map((a) => ({
      id: a.id as string,
      kind: a.kind as string,
      recommendedAction: a.recommendedAction as BatchApproval["actions"][number]["recommendedAction"],
      reasonCode: a.reasonCode as string,
      reason: a.reason as string,
      riskScore: typeof a.riskScore === "number" ? a.riskScore : null,
      riskBand: a.riskBand as string,
      effect: (a.effect as string | null) ?? null,
      checkpointRef: (a.checkpointRef as string | null) ?? null,
      description: a.description as string,
    })),
    summary: (payload.summary as string) ?? "",
    requestedAt: (payload.timestamp as string) ?? new Date().toISOString(),
    resolvedAt: null,
    resolution: null,
  };
  return {
    batchApprovals: { ...state.batchApprovals, [batch.batchId]: batch },
  };
}

export function handleBatchApprovalResolved(state: AppState, payload: Record<string, unknown>): Partial<AppState> | null {
  const batchId = payload.batchId as string;
  const existing = state.batchApprovals[batchId];
  if (existing) {
    return {
      batchApprovals: {
        ...state.batchApprovals,
        [batchId]: {
          ...existing,
          resolution: payload.resolution as string,
          resolvedAt: (payload.timestamp as string) ?? new Date().toISOString(),
        },
      },
    };
  }
  return null;
}

export const approvalHandlers: Record<string, SSEHandler> = {
  "permission.requested": handleApprovalRequested,
  "permission.resolved": handleApprovalResolved,
  "permission.summarized": handleApprovalSummarized,
  "permission.batch.requested": handleBatchApprovalRequested,
  "permission.batch.resolved": handleBatchApprovalResolved,
};
