/**
 * E2E journey: a story file reference opens the diff at its anchored lines.
 *
 * Runs against the real backend with the fake agent, which edits README.md
 * through a file-write tool. The story loop turns that edit into a reference
 * block anchored to the README.md hunk. Clicking the file name in the Story
 * view must switch to Changes, select README.md and highlight those lines.
 */
import { test, expect } from "@playwright/test";
import {
  api,
  createReviewJobWithDiff,
  getDiff,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

interface StoryAnchor {
  filePath: string;
  hunkKey: string | null;
  side: "new" | "old";
  startLine: number;
  endLine: number;
}

interface StoryResponse {
  pending: boolean;
  version: number | null;
  blocks: { type: string; file?: string | null; anchors?: StoryAnchor[] | null }[];
}

const repos: string[] = [];
const jobs: RealJob[] = [];

test.afterAll(async () => {
  test.info().setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds(jobs, repos);
});

test("clicking a file in the story opens Changes at the anchored hunk", async ({ page }) => {
  test.setTimeout(180_000);
  const { job, repo } = await createReviewJobWithDiff("story-file-refs");
  repos.push(repo);
  jobs.push(job);
  const storyUrl = `/jobs/${encodeURIComponent(job.id)}/story`;

  let anchor: StoryAnchor | undefined;
  await expect
    .poll(async () => {
      const story = await api<StoryResponse>("GET", storyUrl);
      if (story.pending || !story.version) return null;
      const ref = story.blocks.find((b) => b.type === "reference" && b.file === "README.md");
      anchor = ref?.anchors?.find((a) => a.hunkKey);
      return anchor ?? null;
    }, { timeout: 90_000, intervals: [2_000] })
    .toMatchObject({ filePath: "README.md", side: "new" });

  const readme = (await getDiff(job.id)).find((f) => f.path === "README.md")!;
  expect(readme.hunks.map((h) => h.hunkKey)).toContain(anchor!.hunkKey);

  await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
  await page.getByRole("button", { name: "Review", exact: true }).click();
  await page.getByRole("button", { name: "Story", exact: true }).click();

  const lines = anchor!.startLine === anchor!.endLine ? `L${anchor!.startLine}` : `L${anchor!.startLine}-${anchor!.endLine}`;
  const fileLink = page.getByRole("button", { name: "README.md", exact: true }).first();
  await expect(fileLink).toHaveAttribute("title", `Open README.md at ${lines} in Changes`, { timeout: 20_000 });

  await fileLink.click();

  // Changes replaces the Story view, selects README.md and Monaco highlights exactly the anchored lines.
  await expect(page.locator('button[title^="Open README.md"]')).toHaveCount(0, { timeout: 20_000 });
  const selected = page.locator('[data-testid="diff-file-row"][aria-current="true"]');
  await expect(selected).toHaveCount(1);
  await expect(selected).toContainText("README.md");
  const lineCount = anchor!.endLine - anchor!.startLine + 1;
  await expect(page.locator(".story-anchor-line")).toHaveCount(lineCount, { timeout: 20_000 });
  await expect(page.locator(".story-anchor-line-margin")).toHaveCount(lineCount);
  await expect(page.locator(".story-anchor-line").first()).toBeVisible();
});
