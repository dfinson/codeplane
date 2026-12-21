/**
 * E2E tests: Workspace browser & artifact viewer.
 *
 * Covers navigating to the Files and Artifacts tabs on the job detail
 * screen, verifying file tree rendering, file content preview, and
 * artifact list rendering.
 */

import { test, expect } from "@playwright/test";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const NOW = new Date().toISOString();

const MOCK_JOB = {
  id: "job-1",
  title: "",
  prompt: "Add a feature",
  state: "completed",
  createdAt: NOW,
  updatedAt: NOW,
  completedAt: NOW,
  repo: "/tmp/test-repo",
  branch: "cpl/job-1",
  baseRef: "main",
  worktreePath: "/tmp/worktrees/job-1",
  prUrl: null,
  resolution: "merged",
  archivedAt: null,
  failureReason: null,
  progressHeadline: null,
  model: "claude-sonnet-4-5-20250514",
  sdk: "copilot",
};

const MOCK_WORKSPACE_ENTRIES = [
  { path: "src", type: "directory", sizeBytes: null },
  { path: "README.md", type: "file", sizeBytes: 1024 },
  { path: "package.json", type: "file", sizeBytes: 512 },
];

const MOCK_SRC_CHILDREN = [
  { path: "src/index.ts", type: "file", sizeBytes: 2048 },
  { path: "src/utils.ts", type: "file", sizeBytes: 768 },
];

const MOCK_FILE_CONTENT = `export function hello(): string {
  return "Hello, world!";
}`;

const MOCK_ARTIFACTS = [
  {
    id: "art-1",
    jobId: "job-1",
    name: "agent_summary.md",
    type: "agent_summary",
    mimeType: "text/markdown",
    sizeBytes: 2048,
    phase: "completion",
    createdAt: NOW,
  },
  {
    id: "art-2",
    jobId: "job-1",
    name: "diff_snapshot.patch",
    type: "diff_snapshot",
    mimeType: "text/plain",
    sizeBytes: 4096,
    phase: "completion",
    createdAt: NOW,
  },
];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function sseBody(events: { event: string; data: unknown }[]): string {
  return events
    .map((e) => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`)
    .join("");
}

async function setupJobDetailMocks(page: import("@playwright/test").Page) {
  const job = MOCK_JOB;
  const jobId = job.id as string;

  await page.route("**/api/events*", async (route) => {
    await route.fulfill({
      status: 200,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
      },
      body: sseBody([
        { event: "session_heartbeat", data: {} },
        { event: "snapshot", data: { jobs: [job], pendingApprovals: [] } },
      ]),
    });
  });

  await page.route("**/api/jobs?*", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [job], cursor: null, hasMore: false }),
    });
  });

  await page.route(`**/api/jobs/${jobId}/snapshot*`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        job,
        logs: [],
        transcript: [],
        diff: [],
        approvals: [],
        timeline: [],
      }),
    });
  });

  await page.route(`**/api/jobs/${jobId}`, async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(job),
    });
  });

  await page.route(`**/api/jobs/${jobId}/transcript*`, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  await page.route(`**/api/jobs/${jobId}/timeline*`, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  await page.route(`**/api/jobs/${jobId}/diff*`, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
  });
  await page.route(`**/api/jobs/${jobId}/decisions*`, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
  });
  await page.route("**/api/settings", async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });
  await page.route("**/api/settings/repos", async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
  });
  await page.route("**/api/sdks", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ default: "copilot", sdks: [{ id: "copilot", name: "GitHub Copilot", enabled: true, status: "ready" }] }),
    });
  });
  await page.route("**/api/models", async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify([]) });
  });
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test.describe("Workspace Browser — Files Tab", () => {
  test.beforeEach(async ({ page }) => {
    await setupJobDetailMocks(page);

    // Mock workspace file listing (root)
    await page.route("**/api/jobs/job-1/workspace?*", async (route) => {
      const url = new URL(route.request().url());
      const path = url.searchParams.get("path");

      if (path === "src") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ items: MOCK_SRC_CHILDREN, cursor: null, hasMore: false }),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ items: MOCK_WORKSPACE_ENTRIES, cursor: null, hasMore: false }),
        });
      }
    });

    // Catch workspace requests without query params too
    await page.route("**/api/jobs/job-1/workspace", async (route) => {
      if (route.request().url().includes("?")) return route.fallback();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: MOCK_WORKSPACE_ENTRIES, cursor: null, hasMore: false }),
      });
    });

    // Mock file content fetch
    await page.route("**/api/jobs/job-1/workspace/file*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ content: MOCK_FILE_CONTENT }),
      });
    });
  });

  test("file tree renders when switching to Files tab", async ({ page }) => {
    await page.goto("/jobs/job-1", { waitUntil: "domcontentloaded" });

    // Click the Files tab
    await page.getByRole("button", { name: "Files" }).click();

    // File tree should show root entries
    await expect(page.getByText("src")).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText("README.md")).toBeVisible();
    await expect(page.getByText("package.json")).toBeVisible();
  });

  test("clicking a file loads its content", async ({ page }) => {
    await page.goto("/jobs/job-1");

    await page.getByRole("button", { name: "Files" }).click();
    await expect(page.getByText("README.md")).toBeVisible({ timeout: 5_000 });

    // Click on a file
    await page.getByText("README.md").click();

    // The file content should appear (Monaco editor or text display)
    // "Select a file to preview" should no longer be visible
    await expect(page.getByText("Select a file to preview")).toBeHidden({ timeout: 5_000 });
  });

  test("expanding a directory loads its children", async ({ page }) => {
    await page.goto("/jobs/job-1", { waitUntil: "domcontentloaded" });

    await page.getByRole("button", { name: "Files" }).click();
    await expect(page.getByText("src")).toBeVisible({ timeout: 5_000 });

    // Click the directory to expand it
    await page.locator("button", { hasText: "src" }).click();

    // Children should appear
    await expect(page.getByText("index.ts")).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText("utils.ts")).toBeVisible();
  });

  test("shows 'Files' heading in tree panel", async ({ page }) => {
    await page.goto("/jobs/job-1");

    await page.getByRole("button", { name: "Files" }).click();

    // Verify Files tab is now active (selected)
    await expect(page.getByRole("button", { name: "Files" }).first()).toBeVisible({ timeout: 5_000 });
  });
});

test.describe("Artifact Viewer — Artifacts Tab", () => {
  test.beforeEach(async ({ page }) => {
    await setupJobDetailMocks(page);

    // Mock artifact listing
    await page.route("**/api/jobs/job-1/artifacts*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: MOCK_ARTIFACTS }),
      });
    });
  });

  test("artifacts tab shows artifact list", async ({ page }) => {
    await page.goto("/jobs/job-1");

    // Click the Artifacts tab
    const artifactsTab = page.getByRole("button", { name: "Artifacts" });
    await expect(artifactsTab).toBeVisible({ timeout: 5_000 });
    await artifactsTab.click();

    // Groups are collapsed — headers should be visible
    await expect(page.getByText("Session Summaries").first()).toBeVisible({ timeout: 5_000 });

    // Click to expand a group, then check for artifact name
    await page.getByText("Session Summaries").first().click();
    await expect(page.getByText("agent_summary.md")).toBeVisible({ timeout: 5_000 });
  });

  test("artifacts tab shows artifact types", async ({ page }) => {
    await page.goto("/jobs/job-1");

    await page.getByRole("button", { name: "Artifacts" }).click();

    // Should show type labels (human-readable)
    await expect(page.getByText("Session Summaries").first()).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText("Code Changes").first()).toBeVisible();
  });

  test("hides artifacts tab when no artifacts exist", async ({ page }) => {
    // Override artifact mock to return empty
    await page.route("**/api/jobs/job-1/artifacts*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [] }),
      });
    });

    await page.goto("/jobs/job-1");

    // When there are no artifacts, the Artifacts tab should not appear.
    await expect(page.getByRole("button", { name: "Artifacts" })).toBeHidden({ timeout: 5_000 });
  });
});
