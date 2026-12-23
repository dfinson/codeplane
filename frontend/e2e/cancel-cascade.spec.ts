/**
 * E2E journey: canceling a job previews and then cancels its active children.
 *
 * Runs against the real backend with the fake agent. A job that reached review
 * gets a follow-up through POST /api/jobs/{id}/continue, and that follow-up
 * gets its own follow-up. Both follow-ups hold the fake agent open, so canceling the middle
 * job must list the grandchild in the preview from
 * GET /api/jobs/{id}/cancel-preview and cancel it too.
 */
import { test, expect } from "@playwright/test";
import {
  continueJob,
  createJob,
  createRepoProject,
  getJob,
  uniqueSuffix,
  waitForState,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

// The fake agent keeps a session whose prompt carries this marker running until it is canceled.
const HOLD = "[e2e-hold]";

let repo = "";
const jobs: RealJob[] = [];

test.afterAll(async () => {
  test.info().setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([...jobs].reverse(), [repo]);
});

test("canceling a job lists its active child job and cancels both", async ({ page }) => {
  const seeded = await createRepoProject("cancel-cascade");
  repo = seeded.repo;
  const created = await createJob(repo, `Cancel cascade root ${seeded.suffix}`, seeded.projectId);
  const root = await waitForState(created.id, ["review"]);
  jobs.push(root);

  const middle = await continueJob(root.id, `Cancel cascade middle ${seeded.suffix} ${HOLD}`);
  jobs.push(middle);
  await expect.poll(async () => (await getJob(middle.id)).parentJobId).toBe(root.id);
  const leaf = await continueJob(middle.id, `Cancel cascade leaf ${seeded.suffix} ${HOLD}`);
  jobs.push(leaf);
  await expect.poll(async () => (await getJob(leaf.id)).parentJobId).toBe(middle.id);

  await page.goto(`/jobs/${encodeURIComponent(middle.id)}`);
  await page.getByRole("button", { name: "Cancel", exact: true }).locator("visible=true").first().click();

  const dialog = page.getByRole("dialog", { name: "Cancel & Clean Up?" });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("1 active child job will also be canceled:", { timeout: 15_000 });
  const children = dialog.getByRole("list", { name: "Child jobs that will also be canceled" });
  await expect(children).toContainText(leaf.id);
  await expect(children).not.toContainText(root.id);

  await dialog.getByRole("button", { name: "Cancel & Clean Up" }).click();
  await expect(dialog).toBeHidden({ timeout: 15_000 });

  await waitForState(middle.id, ["canceled"]);
  await waitForState(leaf.id, ["canceled"]);
  expect((await getJob(root.id)).state).toBe("review");
});

test("canceling a job without active children says none will be affected", async ({ page }) => {
  const root = jobs[0];
  test.skip(!root, "needs the root job seeded by the previous test");
  const lone = await continueJob(root.id, `Cancel cascade lone ${uniqueSuffix()} ${HOLD}`);
  jobs.push(lone);
  await expect.poll(async () => (await getJob(lone.id)).parentJobId).toBe(root.id);

  await page.goto(`/jobs/${encodeURIComponent(lone.id)}`);
  await page.getByRole("button", { name: "Cancel", exact: true }).locator("visible=true").first().click();

  const dialog = page.getByRole("dialog", { name: "Cancel & Clean Up?" });
  await expect(dialog).toContainText("No active child jobs will be affected.", { timeout: 15_000 });
  await expect(dialog.getByRole("list", { name: "Child jobs that will also be canceled" })).toHaveCount(0);
  await dialog.getByRole("button", { name: "Cancel & Clean Up" }).click();
  await waitForState(lone.id, ["canceled"]);
});
