/**
 * E2E journey: the story version picker.
 *
 * Runs against the real backend with the fake agent. The background story
 * loop writes version 1 once the job reaches review; Regenerate asks it for
 * version 2, and the picker then lets the reviewer read either version.
 */
import { test, expect } from "@playwright/test";
import {
  api,
  createReviewJobWithDiff,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

interface StoryResponse {
  blocks: unknown[];
  pending: boolean;
  version: number | null;
  versionCount: number;
}

const repos: string[] = [];
const jobs: RealJob[] = [];

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds(jobs, repos);
});

test("a reviewer regenerates the story and switches between its versions", async ({ page }) => {
  test.setTimeout(180_000);
  const { job, repo } = await createReviewJobWithDiff("story-versions");
  repos.push(repo);
  jobs.push(job);
  const storyUrl = `/jobs/${encodeURIComponent(job.id)}/story`;

  await expect
    .poll(async () => (await api<StoryResponse>("GET", storyUrl)).version, { timeout: 90_000, intervals: [2_000] })
    .toBe(1);

  await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
  await page.getByRole("button", { name: "Review", exact: true }).click();
  await page.getByRole("button", { name: "Story", exact: true }).click();

  const regenerate = page.getByRole("button", { name: "Regenerate", exact: true });
  await expect(regenerate).toBeEnabled({ timeout: 15_000 });
  const picker = page.getByRole("combobox", { name: "Story version" });
  await expect(picker).toHaveCount(0);

  await regenerate.click();

  await expect(picker).toBeVisible({ timeout: 90_000 });
  await expect(picker).toHaveValue("2");
  await expect(page.getByText("of 2", { exact: true })).toBeVisible();
  await expect(picker.locator("option")).toHaveText([/^v2 \(latest\)/, /^v1(?! \(latest\))/]);

  await picker.selectOption("1");
  await expect(picker).toHaveValue("1");
  const showLatest = page.getByRole("button", { name: "Show latest" });
  await expect(showLatest).toBeVisible();

  await showLatest.click();
  await expect(picker).toHaveValue("2");
  await expect(showLatest).toHaveCount(0);

  const latest = await api<StoryResponse>("GET", storyUrl);
  expect(latest.version).toBe(2);
  expect(latest.versionCount).toBe(2);
});
