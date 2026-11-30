/**
 * E2E journey: the job tree shows the whole parent and child family of a job
 * and lets the user move between its members.
 *
 * Runs against the real backend with the fake agent. The tree is read from
 * GET /api/jobs/{id}/graph. A job in review gets a follow-up, and the
 * follow-up gets its own follow-up, giving a three-level family.
 */
import { test, expect } from "@playwright/test";
import {
  continueJob,
  createJob,
  createRepoProject,
  getJob,
  waitForState,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

let repo = "";
const jobs: RealJob[] = [];

function jobHref(id: string): string {
  return `a[href="/jobs/${encodeURIComponent(id)}"]`;
}

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([...jobs].reverse(), [repo]);
});

test("the job tree shows three generations and navigates from the root to a child", async ({ page }) => {
  const seeded = await createRepoProject("job-graph");
  repo = seeded.repo;
  const created = await createJob(repo, `Job graph root ${seeded.suffix}`, seeded.projectId);
  const root = await waitForState(created.id, ["review"]);
  jobs.push(root);
  const child = await continueJob(root.id, `Job graph child ${seeded.suffix}`);
  jobs.push(child);
  await expect.poll(async () => (await getJob(child.id)).parentJobId).toBe(root.id);
  const grandchild = await continueJob(child.id, `Job graph grandchild ${seeded.suffix}`);
  jobs.push(grandchild);
  await expect.poll(async () => (await getJob(grandchild.id)).parentJobId).toBe(child.id);

  await page.goto(`/jobs/${encodeURIComponent(root.id)}`);
  await page.getByRole("button", { name: "Session details and peers" }).click();
  const panel = page.getByRole("navigation", { name: "Parent and child jobs" });
  const tree = panel.getByRole("list", { name: "Job tree" });
  await expect(tree.getByTestId("job-graph-node")).toHaveCount(3, { timeout: 15_000 });
  await expect(tree.locator('[aria-current="page"]')).toContainText("(this job)");
  await expect(tree.locator(jobHref(root.id))).toHaveCount(0);
  await expect(tree.locator(jobHref(child.id))).toBeVisible();
  await expect(tree.locator(jobHref(grandchild.id))).toBeVisible();
  await expect(panel).toContainText("levels below the first job");

  await tree.locator(jobHref(child.id)).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${encodeURIComponent(child.id)}$`));

  await page.getByRole("button", { name: "Session details and peers" }).click();
  const childTree = page
    .getByRole("navigation", { name: "Parent and child jobs" })
    .getByRole("list", { name: "Job tree" });
  await expect(childTree.getByTestId("job-graph-node")).toHaveCount(3, { timeout: 15_000 });
  await expect(childTree.locator(jobHref(root.id))).toBeVisible();
  await expect(childTree.locator(jobHref(grandchild.id))).toBeVisible();
  await expect(childTree.locator(jobHref(child.id))).toHaveCount(0);
  await expect(childTree.locator('[aria-current="page"]')).toContainText("(this job)");

  await childTree.locator(jobHref(root.id)).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${encodeURIComponent(root.id)}$`));
});
