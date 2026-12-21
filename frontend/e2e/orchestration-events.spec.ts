/**
 * E2E journeys: orchestration events reach an open job over SSE.
 *
 * Runs against the real backend with the fake agent. Each test opens a parent
 * job that reached review, then starts a real follow-up through
 * POST /api/jobs/{id}/continue while the page stays open. The backend publishes
 * job_child_created on the parent, so the feed, the job tree and the board must
 * update without a reload.
 */
import { test, expect } from "@playwright/test";
import {
  continueJob,
  createJob,
  createRepoProject,
  getJob,
  waitForState,
  boardCardName,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

let projectId = "";
let repo = "";
let suffix = "";
const jobs: RealJob[] = [];

test.beforeAll(async () => {
  ({ projectId, repo, suffix } = await createRepoProject("orchestration"));
});

test.afterAll(async () => {
  test.info().setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([...jobs].reverse(), [repo]);
});

async function reviewParent(name: string): Promise<RealJob> {
  const created = await createJob(repo, `Orchestration ${name} ${suffix}`, projectId);
  const parent = await waitForState(created.id, ["review"]);
  jobs.push(parent);
  return parent;
}

async function startChild(parent: RealJob, name: string): Promise<RealJob> {
  const followUp = await continueJob(parent.id, `Orchestration ${name} child ${suffix}`);
  jobs.push(followUp);
  await expect.poll(async () => (await getJob(followUp.id)).parentJobId).toBe(parent.id);
  return getJob(followUp.id);
}

const jobHref = (jobId: string) => `a[href="/jobs/${encodeURIComponent(jobId)}"]`;

test("a follow-up appears live in the parent's feed and job tree, and stays after a reload", async ({ page }) => {
  const parent = await reviewParent("feed");
  await page.goto(`/jobs/${encodeURIComponent(parent.id)}`);

  await page.getByRole("button", { name: "Session details and peers" }).click();
  const tree = page.getByRole("navigation", { name: "Parent and child jobs" });
  await expect(tree).toContainText("This job has no parent or child jobs.", { timeout: 15_000 });
  const cards = page.locator('[data-testid="orchestration-event"][data-kind="job.child_created"]');
  await expect(cards).toHaveCount(0);

  const child = await startChild(parent, "feed");

  const card = cards.filter({ has: page.locator(jobHref(child.id)) });
  await expect(card).toHaveCount(1, { timeout: 15_000 });
  await expect(card).toContainText("Started child job");
  await expect(card).toContainText("via follow-up");

  const jobTree = tree.getByRole("list", { name: "Job tree" });
  await expect(jobTree.locator(jobHref(child.id))).toBeVisible({ timeout: 15_000 });
  await expect(jobTree.locator('[aria-current="page"]')).toContainText("(this job)");

  await page.reload();
  await expect(cards.filter({ has: page.locator(jobHref(child.id)) })).toHaveCount(1, { timeout: 15_000 });

  await card.locator(jobHref(child.id)).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${child.id}$`));
});

test("a follow-up started while the parent is inspected on the Project Board shows up in its feed", async ({ page }) => {
  const parent = await reviewParent("board");
  await page.goto(`/projects/id/${encodeURIComponent(projectId)}/board`);

  const parentCard = page.getByRole("button", { name: boardCardName(parent) });
  await expect(parentCard).toBeVisible({ timeout: 15_000 });
  await parentCard.click();
  await expect(page).toHaveURL(new RegExp(`[?&]inspect=${parent.id}`));

  const child = await startChild(parent, "board");

  const card = page
    .locator('[data-testid="orchestration-event"][data-kind="job.child_created"]')
    .filter({ has: page.locator(jobHref(child.id)) });
  await expect(card).toHaveCount(1, { timeout: 15_000 });
  // Child jobs are reached through their parent, never as top-level board cards.
  await expect(page.getByRole("button", { name: boardCardName(child) })).toHaveCount(0);
});
