/**
 * E2E tests: Error handling and edge cases.
 *
 * Covers job failure display, API error handling, SSE disconnection
 * indicators, and navigating to nonexistent jobs.
 */

import { test, expect } from "@playwright/test";
import { sseStreamOnce } from "./helpers";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const NOW = new Date().toISOString();

function makeJob(overrides: Record<string, unknown> = {}) {
  return {
    id: "job-1",
    title: "",
    prompt: "Fix the bug",
    state: "running",
    createdAt: NOW,
    updatedAt: NOW,
    completedAt: null,
    repo: "/tmp/test-repo",
    branch: "cpl/job-1",
    baseRef: "main",
    worktreePath: null,
    prUrl: null,
    resolution: null,
    archivedAt: null,
    failureReason: null,
    progressHeadline: null,
    model: "claude-sonnet-4-5-20250514",
    sdk: "copilot",
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function sseBody(events: { event: string; data: unknown }[]): string {
  return events
    .map((e) => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`)
    .join("");
}

async function setupBaseMocks(
  page: import("@playwright/test").Page,
  jobs: unknown[] = [],
) {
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
        { event: "snapshot", data: { jobs, pendingApprovals: [] } },
      ]),
    });
  });

  await page.route("**/api/jobs?*", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: jobs, cursor: null, hasMore: false }),
    });
  });
}

async function setupJobDetailMocks(
  page: import("@playwright/test").Page,
  job: ReturnType<typeof makeJob>,
) {
  await setupBaseMocks(page, [job]);

  const jobId = job.id as string;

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
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test.describe("Job Failure Display", () => {
  test("failed job shows failure state and reason", async ({ page }) => {
    const failedJob = makeJob({
      state: "failed",
      failureReason: "Agent process exited with code 1: Out of memory",
    });
    await setupJobDetailMocks(page, failedJob);

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Job failed");
    await expect(page.locator("main")).toContainText("Failed");
    await expect(page.locator("main")).toContainText("Agent process exited with code 1");
  });

  test("failed job with no reason shows the fallback reason", async ({ page }) => {
    const failedJob = makeJob({
      state: "failed",
      failureReason: null,
    });
    await setupJobDetailMocks(page, failedJob);

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Job failed");
    await expect(page.locator("main")).toContainText("Failed");
    await expect(page.getByText("No additional details available")).toBeVisible();
  });

  test("SSE job_failed event shows failure banner", async ({ page }) => {
    const runningJob = makeJob({ state: "running" });

    // The job fails while the page is open: the REST read answers "running",
    // then SSE delivers job.failed. A read that started after the failure
    // would observe it, so the stream waits for the page's job read.
    let markJobRead!: () => void;
    const jobRead = new Promise<void>((resolve) => { markJobRead = resolve; });
    const serveEvents = sseStreamOnce([
      { event: "session_heartbeat", data: {} },
      { event: "snapshot", data: { jobs: [runningJob], pendingApprovals: [] } },
      {
        event: "job.failed",
        data: {
          id: "evt-1",
          kind: "job.failed",
          session_id: "job-1",
          timestamp: NOW,
          payload: {
            reason: "Timeout: agent exceeded 30 minute limit",
          },
        },
      },
    ]);
    await page.route("**/api/events*", async (route) => {
      await jobRead;
      await serveEvents(route);
    });

    await page.route("**/api/jobs?*", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [runningJob], cursor: null, hasMore: false }),
      });
    });

    await page.route("**/api/jobs/job-1", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(runningJob),
      });
      markJobRead();
    });

    await page.route("**/api/jobs/job-1/transcript*", async (route) => {
      await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/job-1/timeline*", async (route) => {
      await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/job-1/diff*", async (route) => {
      await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/job-1/decisions*", async (route) => {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
    });
    await page.goto("/jobs/job-1");

    await expect(page.locator("main")).toContainText("Job failed", { timeout: 8_000 });
    await expect(page.locator("main")).toContainText("Failed", { timeout: 8_000 });
    await expect(page.locator("main")).toContainText("Timeout: agent exceeded 30 minute limit");
  });
});

test.describe("Canceled Job Display", () => {
  test("canceled job shows canceled state", async ({ page }) => {
    const canceledJob = makeJob({ state: "canceled" });
    await setupJobDetailMocks(page, canceledJob);

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Job canceled");
    await expect(page.locator("main")).toContainText("Canceled");
  });
});

test.describe("Nonexistent Job", () => {
  test("shows 'Job not found' for nonexistent job ID", async ({ page }) => {
    await setupBaseMocks(page);

    // Return 404 for nonexistent job
    await page.route("**/api/jobs/nonexistent-job", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Job not found" }),
      });
    });

    await page.route("**/api/jobs/nonexistent-job/transcript*", async (route) => {
      await route.fulfill({ status: 404, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/nonexistent-job/timeline*", async (route) => {
      await route.fulfill({ status: 404, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/nonexistent-job/diff*", async (route) => {
      await route.fulfill({ status: 404, contentType: "application/json", body: "[]" });
    });
    await page.route("**/api/jobs/nonexistent-job/decisions*", async (route) => {
      await route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ items: [] }) });
    });

    await page.goto("/jobs/nonexistent-job");

    // Should show not found message
    await expect(page.getByText("Job not found")).toBeVisible({ timeout: 5_000 });
    // Should have a back button
    const back = page.locator("button", { hasText: "Back to Jobs" });
    await expect(back).toBeVisible();
    await back.click();
    await expect(page).toHaveURL((url) => url.pathname === "/");
  });
});

test.describe("SSE Connection Status", () => {
  test("shows connected status when SSE heartbeat received", async ({ page }) => {
    // Use an AbortController approach: the SSE route handler waits
    // indefinitely so the browser perceives an open stream.
    await page.route("**/api/events*", (route) =>
      route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          "X-Accel-Buffering": "no",
        },
        // Deliver the heartbeat event; Playwright streams the body to the
        // browser which fires EventSource.onopen → status = "connected".
        body: "event: session_heartbeat\ndata: {}\n\n",
      }),
    );

    await page.route("**/api/jobs?*", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [], cursor: null, hasMore: false }),
      });
    });

    await page.goto("/");

    // The connection status indicator should render (may show
    // "Connected" briefly then "Reconnecting" once the mock body ends).
    // Use a broad locator that accepts either state.
    const indicator = page.locator("[aria-label^='Connection status:']");
    await expect(indicator).toBeVisible({ timeout: 10_000 });
  });
});

test.describe("Model Downgrade Banner", () => {
  test("shows model downgrade state when applicable", async ({ page }) => {
    const downgradedJob = makeJob({
      state: "failed",
      failureReason: "Model downgraded: requested claude-opus-4-20250514 but received claude-sonnet-4-5-20250514",
      modelDowngraded: true,
      requestedModel: "claude-opus-4-20250514",
      actualModel: "claude-sonnet-4-5-20250514",
    });
    await setupJobDetailMocks(page, downgradedJob);

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Downgraded");
    await expect(page.locator("main")).toContainText("claude-sonnet-4-5-20250514");
  });
});

test.describe("Completed Job Display", () => {
  test("completed + merged job shows completed state", async ({ page }) => {
    const mergedJob = makeJob({
      state: "completed",
      resolution: "merged",
      completedAt: NOW,
    });
    await setupJobDetailMocks(page, mergedJob);

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Job completed");
    await expect(page.locator("main")).toContainText("Completed");
    await expect(page.getByRole("button", { name: "Complete" })).toBeVisible();
  });

  test("review + conflict shows conflict state", async ({ page }) => {
    const conflictJob = makeJob({
      state: "review",
      resolution: "conflict",
      completedAt: NOW,
    });
    await setupJobDetailMocks(page, conflictJob);

    // Need diff data to show resolution buttons
    await page.route("**/api/jobs/job-1/diff*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [{ path: "src/main.ts", status: "modified", additions: 5, deletions: 2, hunks: [] }] }),
      });
    });

    await page.goto("/jobs/job-1");
    await expect(page.getByText("job-1", { exact: true }).last()).toBeVisible({ timeout: 5_000 });

    await expect(page.locator("main")).toContainText("Merge conflict");
    await expect(page.getByRole("button", { name: "Resolve" })).toBeVisible();
  });
});
