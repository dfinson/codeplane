/**
 * E2E journeys: History loads older archived jobs on demand.
 *
 * Runs against the real backend with the fake agent. History first reads the
 * newest 100 archived jobs, so the spec seeds 101 real archived jobs: follow-ups
 * of one parent, canceled through the API, which archives them. The oldest one
 * is then only reachable through "Load more".
 *
 * The error journey is the only place a request is intercepted: page.route
 * fails just the paged (cursor) history request, because a real backend cannot
 * be made to fail one page read on demand. The first page and every other
 * request still reach the real backend.
 */
import { test, expect, type Page } from "@playwright/test";
import {
  cancelJob,
  continueJob,
  createJob,
  createRepoProject,
  waitForState,
  type RealJob,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial" });
test.use({ viewport: { width: 1400, height: 900 } });

const SEEDED = 101;
const SEED_BATCH = 5;
let repo = "";
let parent: RealJob | undefined;
let oldest: RealJob | undefined;
let newest: RealJob | undefined;

test.beforeAll(async () => {
  test.setTimeout(240_000);
  const seeded = await createRepoProject("history");
  repo = seeded.repo;
  const created = await createJob(repo, `History parent ${seeded.suffix}`, seeded.projectId);
  parent = await waitForState(created.id, ["review"]);

  // Seed in small batches, each settled before the next, so the follow-ups never
  // exceed the run's job capacity and leave stale entries in the start queue.
  const children: RealJob[] = [];
  for (let i = 0; i < SEEDED; i += SEED_BATCH) {
    const batch: RealJob[] = [];
    for (let j = i; j < Math.min(i + SEED_BATCH, SEEDED); j += 1) {
      batch.push(await continueJob(parent.id, `History page item ${j} ${seeded.suffix}`));
    }
    await Promise.all(batch.map((child) => cancelJob(child.id)));
    await Promise.all(batch.map((child) => waitForState(child.id, ["canceled"])));
    children.push(...batch);
  }
  oldest = children[0];
  newest = children[children.length - 1];
});

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([parent], [repo]);
});

async function openHistory(page: Page) {
  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "Job History" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load more" })).toBeVisible({ timeout: 15_000 });
}

async function searchFor(page: Page, text: string) {
  await page.getByRole("textbox", { name: "Search jobs" }).fill(text);
}

const row = (page: Page, job: RealJob) => page.getByRole("button").filter({ hasText: job.id });

test("Load more brings older archived jobs into History", async ({ page }) => {
  await openHistory(page);

  await searchFor(page, newest!.id);
  await expect(row(page, newest!)).toBeVisible();
  await searchFor(page, oldest!.id);
  await expect(page.getByText("No archived jobs matching your search")).toBeVisible();

  await searchFor(page, "");
  await page.getByRole("button", { name: "Load more" }).click();
  await expect(page.getByRole("button", { name: "Loading..." })).toHaveCount(0, { timeout: 15_000 });

  await searchFor(page, oldest!.id);
  await expect(row(page, oldest!)).toBeVisible();
  await expect(row(page, oldest!)).toContainText("Canceled");
  await expect(row(page, oldest!).getByTestId("job-lineage")).toContainText("Parent job:");
});

test("a failed Load more tells the user and can be retried", async ({ page }) => {
  await openHistory(page);

  let failed = 0;
  const pagedHistory = (url: URL) => url.pathname === "/api/jobs" && url.searchParams.has("cursor");
  await page.route(
    pagedHistory,
    async (route) => {
      failed += 1;
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "History is unavailable" }) });
    },
  );

  await page.getByRole("button", { name: "Load more" }).click();
  await expect(page.getByText(/Could not load more job history/)).toBeVisible({ timeout: 15_000 });
  expect(failed).toBeGreaterThan(0);
  await searchFor(page, oldest!.id);
  await expect(page.getByText("No archived jobs matching your search")).toBeVisible();

  await page.unroute(pagedHistory);
  await searchFor(page, "");
  await page.getByRole("button", { name: "Load more" }).click();
  await searchFor(page, oldest!.id);
  await expect(row(page, oldest!)).toBeVisible({ timeout: 15_000 });
});
