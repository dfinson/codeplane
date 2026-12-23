/**
 * E2E journeys: job lineage (parent and child jobs) across the Project Board,
 * the job detail breadcrumb and the repository-filtered History.
 *
 * Runs against the real backend with the fake agent. The parent is a real job
 * that reached review; the child is a real follow-up started through
 * POST /api/jobs/{id}/continue, which records the parent on the child.
 */
import { test, expect } from "@playwright/test";
import {
  cancelJob,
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
let parent: RealJob;
let child: RealJob;

test.beforeAll(async () => {
  test.info().setTimeout(REAL_BACKEND_TEST_MS);
  ({ projectId, repo, suffix } = await createRepoProject("lineage"));
  const created = await createJob(repo, `Lineage parent ${suffix}`, projectId);
  parent = await waitForState(created.id, ["review"]);
  const followUp = await continueJob(parent.id, `Lineage child ${suffix}`);
  await expect.poll(async () => (await getJob(followUp.id)).parentJobId).toBe(parent.id);
  child = await getJob(followUp.id);
});

test.afterAll(async () => {
  test.info().setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([child, parent], [repo]);
});

test("Project Board shows the parent job but not its child, and inspects the parent", async ({ page }) => {
  await page.goto(`/projects/id/${encodeURIComponent(projectId)}/board`);

  const parentCard = page.getByRole("button", { name: boardCardName(parent) });
  await expect(parentCard).toBeVisible({ timeout: 15_000 });
  // Child jobs are reached through their parent, never as top-level board cards.
  await expect(page.getByRole("button", { name: boardCardName(child) })).toHaveCount(0);

  await parentCard.click();
  await expect(page).toHaveURL(new RegExp(`[?&]inspect=${parent.id}`));
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toBeVisible({ timeout: 15_000 });
});

test("job detail breadcrumb shows the parent job and navigates to it", async ({ page }) => {
  await page.goto(`/jobs/${encodeURIComponent(child.id)}`);

  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  const toParent = breadcrumb.getByRole("link", { name: /^Parent job:/ });
  await expect(toParent).toBeVisible({ timeout: 15_000 });
  await expect(toParent).toHaveAttribute("href", `/jobs/${encodeURIComponent(parent.id)}`);

  await toParent.click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${parent.id}$`));
  // The parent itself has no parent, so its breadcrumb ends at its own title.
  await expect(breadcrumb.getByRole("link", { name: /^Parent job:/ })).toHaveCount(0);
});

test("breadcrumb repository link opens the project History filtered to that repository", async ({ page }) => {
  await page.goto(`/jobs/${encodeURIComponent(child.id)}`);
  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  await breadcrumb.getByRole("link", { name: /^Parent job:/ }).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${parent.id}$`));
  await breadcrumb.getByRole("link", { name: /^cpl-e2e-lineage-/ }).click();

  await expect(page).toHaveURL(new RegExp(`/projects/id/${projectId}/history\\?repo=`));
  await expect(page.getByRole("button", { name: /^Clear repository filter cpl-e2e-lineage-/ })).toBeVisible();
});

test("History shows the parent and child of finished jobs and opens them", async ({ page }) => {
  await cancelJob(child.id);
  await cancelJob(parent.id);
  await waitForState(child.id, ["canceled"]);
  await waitForState(parent.id, ["canceled"]);

  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "Job History" })).toBeVisible();
  await page.getByLabel("Search jobs").fill(suffix);

  const rows = page.getByRole("button").filter({ has: page.getByTestId("job-lineage") });
  const childRow = rows.filter({ hasText: "Parent job:" });
  await expect(childRow).toHaveCount(1, { timeout: 15_000 });
  const parentRow = rows.filter({ hasText: "1 child job" });
  await expect(parentRow).toHaveCount(1);

  await childRow.click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${child.id}$`));
});
