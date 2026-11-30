/**
 * Real-backend helpers for the orchestration acceptance journeys.
 *
 * Nothing here mocks the API: every call goes to a running CodePlane server
 * started with CODEPLANE_E2E_FAKE_AGENT=1 on a scratch CODEPLANE_HOME.
 */
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, type APIRequestContext, type Locator, type Page } from "@playwright/test";

export interface JobRecord {
  id: string;
  state: string;
  title: string | null;
  parentJobId: string | null;
  chatId: string | null;
  worktreePath: string | null;
  archivedAt: string | null;
}

export interface SeededProject {
  id: string;
  name: string;
  repoPath: string;
  cleanup: () => void;
}

export interface DiffHunk {
  hunkKey: string;
  newStart: number;
  newLines: number;
}

export interface DiffFile {
  path: string;
  hunks: DiffHunk[];
}

export function uniqueTag(): string {
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

function git(cwd: string, ...args: string[]): void {
  execFileSync("git", args, { cwd, stdio: "pipe" });
}

/** Create a throwaway git repo and register it as a uniquely named project. */
export async function createRepoAndProject(
  api: APIRequestContext,
  base: string,
  tag: string,
): Promise<SeededProject> {
  const repoPath = mkdtempSync(path.join(tmpdir(), `cpl-orch-${tag}-`));
  git(repoPath, "init", "-b", "main");
  git(repoPath, "config", "user.email", "e2e@codeplane.test");
  git(repoPath, "config", "user.name", "CodePlane E2E");
  writeFileSync(path.join(repoPath, "README.md"), `# Orchestration journey ${tag}\n`);
  git(repoPath, "add", "README.md");
  git(repoPath, "commit", "-m", "init");

  const name = `Orch ${tag}`;
  const res = await api.post(`${base}/api/settings/projects`, { data: { name, repoPaths: [repoPath] } });
  expect(res.status(), await res.text()).toBe(201);
  const project = (await res.json()) as { id: string };
  return {
    id: project.id,
    name,
    repoPath,
    cleanup: () => rmSync(repoPath, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 }),
  };
}

export async function getJob(api: APIRequestContext, base: string, jobId: string): Promise<JobRecord> {
  const res = await api.get(`${base}/api/jobs/${encodeURIComponent(jobId)}`);
  expect(res.status(), await res.text()).toBe(200);
  return (await res.json()) as JobRecord;
}

export async function waitForState(
  api: APIRequestContext,
  base: string,
  jobId: string,
  state: string,
  timeout = 60_000,
): Promise<JobRecord> {
  await expect
    .poll(async () => (await getJob(api, base, jobId)).state, { timeout, intervals: [500, 1_000] })
    .toBe(state);
  return getJob(api, base, jobId);
}

export async function createJobAndWaitReview(
  api: APIRequestContext,
  base: string,
  repoPath: string,
  prompt: string,
): Promise<JobRecord> {
  const res = await api.post(`${base}/api/jobs`, { data: { repo: repoPath, prompt } });
  expect(res.status(), await res.text()).toBe(201);
  const created = (await res.json()) as JobRecord;
  return waitForState(api, base, created.id, "review");
}

export async function continueJob(
  api: APIRequestContext,
  base: string,
  parentId: string,
  instruction: string,
): Promise<JobRecord> {
  const res = await api.post(`${base}/api/jobs/${encodeURIComponent(parentId)}/continue`, {
    data: { instruction },
  });
  expect(res.status(), await res.text()).toBe(201);
  // CreateJobResponse carries only the id and state; lineage comes from the job record.
  const created = (await res.json()) as { id: string };
  const child = await getJob(api, base, created.id);
  expect(child.parentJobId).toBe(parentId);
  return child;
}

export async function getDiff(api: APIRequestContext, base: string, jobId: string): Promise<DiffFile[]> {
  const res = await api.get(`${base}/api/jobs/${encodeURIComponent(jobId)}/diff`);
  expect(res.status(), await res.text()).toBe(200);
  return ((await res.json()) as { items: DiffFile[] }).items;
}

/**
 * Give a review-state job a real diff: write a file into its worktree, resume
 * it so the fake agent runs another turn, then wait for review with the file
 * in the recorded diff. Resume can answer 409 for a moment after the job
 * enters review, so it is retried.
 */
export async function seedDiffViaResume(
  api: APIRequestContext,
  base: string,
  job: JobRecord,
  fileName: string,
  content: string,
): Promise<DiffFile[]> {
  expect(job.worktreePath, "review job must have a worktree").toBeTruthy();
  writeFileSync(path.join(job.worktreePath!, fileName), content);
  await expect
    .poll(
      async () => {
        const res = await api.post(`${base}/api/jobs/${encodeURIComponent(job.id)}/resume`, {
          data: { instruction: `Record ${fileName}` },
        });
        return res.status();
      },
      { timeout: 30_000, intervals: [500, 1_000] },
    )
    .toBeLessThan(300);
  await expect
    .poll(
      async () => {
        const current = await getJob(api, base, job.id);
        if (current.state !== "review") return false;
        return (await getDiff(api, base, job.id)).some((f) => f.path === fileName);
      },
      { timeout: 60_000, intervals: [1_000] },
    )
    .toBe(true);
  return getDiff(api, base, job.id);
}

/**
 * Open the session identity panel for `jobId` and return its lineage nav.
 *
 * The panel is keyed by job ID, so after a client-side navigation the
 * previous job's expanded panel can still be on screen for a moment before
 * the new one mounts collapsed. Retry until the expanded panel shows this
 * job's ID, so the caller never reads the previous job's lineage.
 */
export async function openLineage(page: Page, jobId: string): Promise<Locator> {
  const panel = page.getByRole("region", { name: "Session identity and communication" });
  const toggle = panel.getByRole("button", { name: "Session details and peers" });
  const jobIdValue = panel.locator("dt", { hasText: /^Job ID$/ }).locator("xpath=following-sibling::dd[1]");
  await expect(async () => {
    await expect(toggle).toBeVisible({ timeout: 5_000 });
    if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
    await expect(jobIdValue).toHaveText(jobId, { timeout: 2_000 });
  }).toPass({ timeout: 30_000, intervals: [250, 500, 1_000] });
  const nav = panel.getByRole("navigation", { name: "Parent and child jobs" });
  await expect(nav).toBeVisible({ timeout: 10_000 });
  return nav;
}
