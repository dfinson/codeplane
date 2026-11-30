/**
 * E2E journeys: inline review comments in the diff viewer.
 *
 * Runs against the real backend with the fake agent. The job's diff comes from
 * a post-checkout hook in the temp repository (see createTempRepo), so the
 * comments are stored and anchored by the real review-comments API.
 */
import fs from "node:fs";
import path from "node:path";
import { test, expect, type Page } from "@playwright/test";
import {
  api,
  createReviewJobWithDiff,
  firstAddedLine,
  getDiff,
  resumeJob,
  waitForState,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

const repos: string[] = [];
const jobs: RealJob[] = [];

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds(jobs, repos);
});

async function reviewJob(label: string): Promise<RealJob> {
  const { job, repo } = await createReviewJobWithDiff(label);
  repos.push(repo);
  jobs.push(job);
  return job;
}

async function openChanges(page: Page, job: RealJob) {
  await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
  await page.getByRole("button", { name: "Review", exact: true }).click();
  await expect(page.getByRole("button", { name: /^Comments \(\d+\)$/ })).toBeEnabled({ timeout: 15_000 });
}

test("a reviewer comments on a diff line, replies, resolves, reopens and deletes the thread", async ({ page }) => {
  const job = await reviewJob("review-comments");
  const readme = (await getDiff(job.id)).find((f) => f.path === "README.md")!;
  const { line } = firstAddedLine(readme);

  await openChanges(page, job);
  await page.getByRole("button", { name: "Comments (0)" }).click();
  const panel = page.getByTestId("review-comments-panel");
  await expect(panel.getByRole("list", { name: "Review lines for README.md" })).toBeVisible();

  await panel.getByRole("button", { name: `Comment on line ${line}`, exact: true }).click();
  await panel.getByRole("textbox", { name: `Comment on line ${line}` }).fill("Please explain this line.");
  await panel.getByRole("button", { name: "Comment", exact: true }).click();

  const thread = panel.getByRole("region", { name: `Review thread on new line ${line}` });
  await expect(thread).toContainText("Please explain this line.", { timeout: 15_000 });
  await expect(page.getByRole("button", { name: "Comments (1)" })).toBeVisible();
  const storedComments = () =>
    api<{ id: string; body: string }[]>("GET", `/jobs/${encodeURIComponent(job.id)}/review-comments`);
  await expect.poll(async () => (await storedComments()).map((c) => c.body)).toEqual(["Please explain this line."]);
  const [stored] = await storedComments();
  await expect(panel.getByTestId(`review-comment-${stored!.id}`)).toBeVisible();

  await thread.getByRole("button", { name: "Reply", exact: true }).click();
  await thread.getByRole("textbox", { name: "Reply to thread" }).fill("It is added by the worktree hook.");
  await thread.getByRole("button", { name: "Reply", exact: true }).click();
  await expect(thread).toContainText("It is added by the worktree hook.");
  await expect(page.getByRole("button", { name: "Comments (2)" })).toBeVisible();

  await thread.getByRole("button", { name: "Resolve", exact: true }).click();
  const resolvedToggle = thread.getByRole("button", { name: /Resolved/ });
  await expect(resolvedToggle).toHaveAttribute("aria-expanded", "false");
  await expect(thread).toContainText("1 reply");
  await expect(thread.getByRole("button", { name: "Reply", exact: true })).toHaveCount(0);

  await resolvedToggle.click();
  await thread.getByRole("button", { name: "Unresolve", exact: true }).click();
  await expect(thread.getByRole("button", { name: /Resolved/ })).toHaveCount(0);
  await expect(thread.getByRole("button", { name: "Resolve", exact: true })).toBeVisible();

  await page.reload();
  await page.getByRole("button", { name: "Review", exact: true }).click();
  await page.getByRole("button", { name: "Comments (2)" }).click();
  const reloadedThread = panel.getByRole("region", { name: `Review thread on new line ${line}` });
  await expect(reloadedThread).toContainText("Please explain this line.");
  await expect(reloadedThread).toContainText("It is added by the worktree hook.");

  await reloadedThread.getByRole("button", { name: "Delete comment" }).click();
  await reloadedThread
    .getByRole("group", { name: "Confirm deleting this comment" })
    .getByRole("button", { name: "Confirm delete" })
    .click();
  await expect(reloadedThread).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Comments (0)" })).toBeVisible();
  await expect
    .poll(async () => (await api<unknown[]>("GET", `/jobs/${encodeURIComponent(job.id)}/review-comments`)).length)
    .toBe(0);
});

test("a comment whose hunk no longer exists after the diff changes is listed as outdated", async ({ page }) => {
  const job = await reviewJob("review-outdated");
  const readme = (await getDiff(job.id)).find((f) => f.path === "README.md")!;
  const { hunkKey, line } = firstAddedLine(readme);
  await api("POST", `/jobs/${encodeURIComponent(job.id)}/review-comments`, {
    filePath: "README.md",
    hunkKey,
    side: "new",
    line,
    body: "This anchor will move.",
  }, 201);

  fs.writeFileSync(
    path.join(job.worktreePath!, "README.md"),
    "# Probe rewritten\n\nline one\nline two\nline three\nA different change.\n",
  );
  await resumeJob(job.id);
  await waitForState(job.id, ["review"]);
  await expect
    .poll(async () => (await getDiff(job.id)).find((f) => f.path === "README.md")?.hunks.map((h) => h.hunkKey), {
      timeout: 20_000,
    })
    .not.toContain(hunkKey);

  await openChanges(page, job);
  await page.getByRole("button", { name: "Comments (1)" }).click();
  const outdated = page.getByTestId("review-comments-panel").getByRole("region", { name: "Outdated comments" });
  await expect(outdated).toContainText("Outdated comments (1)");
  await expect(outdated).toContainText("Outdated");
  await expect(outdated).toContainText(`Was on new line ${line}`);
  await expect(outdated).toContainText("This anchor will move.");
});
