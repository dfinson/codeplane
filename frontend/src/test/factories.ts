import type { JobSummary } from "../store";

/** Minimal running job for component and hook tests. */
export function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: "job-1",
    repo: "/repos/alpha",
    prompt: "Fix the build",
    title: "Fix the build",
    state: "running",
    sessionCount: 1,
    role: "worker",
    openDecisionCount: 0,
    baseRef: "main",
    worktreePath: null,
    branch: "fix/build",
    createdAt: "2025-01-01T00:00:00Z",
    updatedAt: "2025-01-01T00:00:00Z",
    completedAt: null,
    prUrl: null,
    ...overrides,
  };
}
