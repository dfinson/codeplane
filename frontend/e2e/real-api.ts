/**
 * Helpers for journeys that run against the real CodePlane backend.
 *
 * These specs never mock the API for the feature under test. They seed data
 * through the real HTTP API and through real git repositories created in the
 * OS temp directory. The server must run with CODEPLANE_E2E_FAKE_AGENT=1,
 * which CI sets for the E2E job.
 */
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect } from "@playwright/test";

export const BASE_URL = process.env.CODEPLANE_E2E_BASE_URL ?? "http://127.0.0.1:8080";

/** A short random suffix so every run seeds distinct prompts, names and repos. */
export function uniqueSuffix(): string {
  return randomBytes(4).toString("hex");
}

export async function api<T = unknown>(
  method: string,
  urlPath: string,
  body?: unknown,
  expectedStatus?: number,
): Promise<T> {
  const res = await fetch(`${BASE_URL}/api${urlPath}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (expectedStatus !== undefined ? res.status !== expectedStatus : !res.ok) {
    throw new Error(`${method} ${urlPath} returned ${res.status}: ${text}`);
  }
  return (text ? JSON.parse(text) : undefined) as T;
}

export interface RealJob {
  id: string;
  title?: string | null;
  state: string;
  parentJobId?: string | null;
  chatId?: string | null;
  worktreePath?: string | null;
  archivedAt?: string | null;
}

export interface DiffHunkLine {
  type: string;
  content: string;
}

export interface DiffHunk {
  hunkKey?: string | null;
  newStart: number;
  lines: DiffHunkLine[];
}

export interface DiffFile {
  path: string;
  hunks: DiffHunk[];
}

const README = "# Probe\n\nline one\nline two\nline three\n";
export const HOOK_LINE = "Added by the E2E worktree hook.";

/**
 * Create a committed git repository in the OS temp directory.
 *
 * With `diffOnCheckout`, a post-checkout hook appends a line to README.md
 * whenever git checks the repository out into a CodePlane job worktree. The
 * fake agent edits nothing, so this is how a job gets a real diff to review.
 */
export function createTempRepo(name: string, { diffOnCheckout = false } = {}): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `cpl-e2e-${name}-`));
  const git = (...args: string[]) => execFileSync("git", args, { cwd: dir, stdio: "pipe" });
  git("init", "-q", "-b", "main");
  git("config", "core.autocrlf", "false");
  fs.writeFileSync(path.join(dir, "README.md"), README);
  git("add", ".");
  git("-c", "user.name=CodePlane E2E", "-c", "user.email=e2e@codeplane.invalid", "commit", "-q", "-m", "init");
  if (diffOnCheckout) {
    const hook = path.join(dir, ".git", "hooks", "post-checkout");
    fs.writeFileSync(
      hook,
      `#!/bin/sh\ncase "$(pwd)" in *.codeplane-worktrees*) printf '${HOOK_LINE}\\n' >> README.md ;; esac\nexit 0\n`,
    );
    fs.chmodSync(hook, 0o755);
  }
  return dir;
}

export async function createProject(name: string, repoPaths: string[]): Promise<string> {
  const project = await api<{ id: string }>("POST", "/settings/projects", { name, repoPaths });
  return project.id;
}

/** A project with one fresh temp repository. */
export async function createRepoProject(
  label: string,
  options: { diffOnCheckout?: boolean } = {},
): Promise<{ projectId: string; repo: string; suffix: string }> {
  const suffix = uniqueSuffix();
  const repo = createTempRepo(`${label}-${suffix}`, options);
  const projectId = await createProject(`E2E ${label} ${suffix}`, [repo]);
  return { projectId, repo, suffix };
}

export async function createJob(repo: string, prompt: string, projectId?: string): Promise<RealJob> {
  return api<RealJob>("POST", "/jobs", { repo, prompt, projectId }, 201);
}

export async function getJob(jobId: string): Promise<RealJob> {
  return api<RealJob>("GET", `/jobs/${encodeURIComponent(jobId)}`);
}

/**
 * Real jobs share the server's default of two concurrent job slots with every
 * other parallel worker, so a new job can wait in the queue for a while.
 */
export const JOB_WAIT_MS = 90_000;

/** Test budget for real-backend journeys: room for a queued job plus the UI steps. */
export const REAL_BACKEND_TEST_MS = 180_000;

export async function waitForState(jobId: string, states: string[], timeout = JOB_WAIT_MS): Promise<RealJob> {
  let job: RealJob | undefined;
  await expect
    .poll(
      async () => {
        job = await getJob(jobId);
        return job.state;
      },
      { timeout, message: `job ${jobId} should reach ${states.join(" or ")}` },
    )
    .toMatch(new RegExp(`^(${states.join("|")})$`));
  return job!;
}

/** Start a follow-up job; the backend records the source job as its parent. */
export async function continueJob(jobId: string, instruction: string): Promise<RealJob> {
  return api<RealJob>("POST", `/jobs/${encodeURIComponent(jobId)}/continue`, { instruction });
}

export async function cancelJob(jobId: string): Promise<RealJob> {
  return api<RealJob>("POST", `/jobs/${encodeURIComponent(jobId)}/cancel`);
}

/**
 * Resume a job. Right after a job reaches review the backend can still be
 * releasing its previous execution and refuses admission with a 409; that
 * refusal has no side effect, so it is retried until the deadline.
 */
export async function resumeJob(jobId: string, timeout = 30_000): Promise<RealJob> {
  const deadline = Date.now() + timeout;
  for (;;) {
    try {
      return await api<RealJob>("POST", `/jobs/${encodeURIComponent(jobId)}/resume`, {});
    } catch (err) {
      const releasing = err instanceof Error && err.message.includes("returned 409") && err.message.includes("releasing");
      if (!releasing || Date.now() > deadline) throw err;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  }
}

export async function getDiff(jobId: string): Promise<DiffFile[]> {
  const res = await api<{ items: DiffFile[] }>("GET", `/jobs/${encodeURIComponent(jobId)}/diff`);
  return res.items;
}

/** The new-side line number of the first added line in a file's diff. */
export function firstAddedLine(file: DiffFile): { hunkKey: string; line: number } {
  for (const hunk of file.hunks) {
    let line = hunk.newStart;
    for (const l of hunk.lines) {
      if (l.type === "addition") return { hunkKey: hunk.hunkKey ?? "", line };
      if (l.type !== "deletion") line += 1;
    }
  }
  throw new Error(`no added line in ${file.path}`);
}

/** A job that reached review with the hook-produced README.md diff. */
export async function createReviewJobWithDiff(label: string): Promise<{
  job: RealJob;
  projectId: string;
  repo: string;
  suffix: string;
}> {
  const { projectId, repo, suffix } = await createRepoProject(label, { diffOnCheckout: true });
  const created = await createJob(repo, `${label} ${suffix}`, projectId);
  const job = await waitForState(created.id, ["review"]);
  await expect
    .poll(async () => (await getDiff(job.id)).map((f) => f.path), { timeout: 15_000 })
    .toContain("README.md");
  return { job, projectId, repo, suffix };
}

export interface RealChat {
  id: string;
  title: string;
  projectId: string | null;
}

export async function createChat(title: string, projectId: string): Promise<RealChat> {
  return api<RealChat>("POST", "/chats", { title, projectId }, 201);
}

export async function postChatMessage(chatId: string, content: string): Promise<void> {
  await api("POST", `/chats/${encodeURIComponent(chatId)}/messages`, { role: "user", content }, 201);
}

/** Launch a job from a chat; the backend stores the chat id on the job. */
export async function launchChatJob(chatId: string, repo: string): Promise<RealJob> {
  return api<RealJob>("POST", `/chats/${encodeURIComponent(chatId)}/launch-job`, { repo }, 201);
}

/** Create and publish a recipe or block definition; returns the published revision id. */
export async function publishRecipe(definition: Record<string, unknown>): Promise<string> {
  const draft = await api<{ id: string; version: number }>("POST", "/workflows", definition, 201);
  const revision = await api<{ id: string }>(
    "POST",
    `/workflows/${encodeURIComponent(draft.id)}/publish`,
    { expectedVersion: draft.version },
    201,
  );
  return revision.id;
}

export async function createRecipeJob(repo: string, prompt: string, revisionId: string): Promise<RealJob> {
  return api<RealJob>("POST", "/jobs", { repo, prompt, recipe: { revisionId } }, 201);
}

export interface RecipeStepInstance {
  id: string;
  parentStepInstanceId: string | null;
  stepPath: string;
  state: string;
}

export async function getRecipeSteps(jobId: string): Promise<RecipeStepInstance[]> {
  const job = encodeURIComponent(jobId);
  const runs = await api<{ items: { id: string }[] }>("GET", `/jobs/${job}/workflow/runs`);
  if (runs.items.length === 0) return [];
  const steps = await api<{ items: RecipeStepInstance[] }>(
    "GET",
    `/jobs/${job}/workflow/runs/${encodeURIComponent(runs.items[0].id)}/steps`,
  );
  return steps.items;
}

export function removeRepo(dir: string): void {
  fs.rmSync(dir, { recursive: true, force: true });
}

export const CLEANUP_TIMEOUT_MS = 60_000;

/**
 * Best-effort teardown for afterAll hooks: cancels the seeded jobs in parallel
 * and removes the temp repos. A slow or failing cancel never fails the run.
 */
export async function cleanupSeeds(
  jobs: Array<{ id: string } | undefined | null>,
  repos: Array<string | undefined | null>,
): Promise<void> {
  await Promise.all(
    jobs
      .filter((job): job is { id: string } => Boolean(job))
      .map((job) =>
        fetch(`${BASE_URL}/api/jobs/${encodeURIComponent(job.id)}/cancel`, {
          method: "POST",
          signal: AbortSignal.timeout(CLEANUP_TIMEOUT_MS - 10_000),
        }).catch(() => undefined),
      ),
  );
  for (const repo of repos) {
    if (!repo) continue;
    try {
      fs.rmSync(repo, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 });
    } catch {
      // A server process can still hold a handle in the temp repo on Windows; the OS temp dir reclaims it.
    }
  }
}
