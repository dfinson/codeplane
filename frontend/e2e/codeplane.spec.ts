/**
 * End-to-end tests for CodePlane UI.
 *
 * These tests verify the full stack: backend + frontend running together.
 * The Playwright config starts the CodePlane server automatically.
 */

import { test, expect } from "@playwright/test";
import type { Job, ProjectResponse } from "../src/api/types";
import { setupProjectBoardMocks, sseStreamOnce } from "./helpers";

test.describe("Health & Navigation", () => {
  test("loads the jobs dashboard", async ({ page }) => {
    await page.goto("/");
    // Should see the CodePlane header
    await expect(page.getByText("CodePlane").first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "Jobs" })).toBeVisible();
  });

  test("shows connection status", async ({ page }) => {
    await page.goto("/");
    // SSE should connect — connection status indicator should be visible
    await expect(page.getByLabel(/Connection status/)).toBeVisible({ timeout: 10_000 });
  });

  test("navigates to create job screen", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Search or navigate").click();
    await page.locator('[role="dialog"] button', { hasText: "New Job" }).first().click();
    await expect(page).toHaveURL(/\/jobs\/new/);
    await expect(page.getByRole("heading", { name: "New Job" })).toBeVisible();
  });

  test("navigates to settings screen", async ({ page }) => {
    await page.goto("/");
    // Open the nav menu slideout, then click Settings
    await page.getByLabel("Open navigation menu").click();
    await page.getByRole("dialog").getByRole("link", { name: "Settings", exact: true }).click();
    await expect(page).toHaveURL(/\/settings/);
  });
});

test.describe("Project board", () => {
  test("shows kanban columns on a project board", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupProjectBoardMocks(page, BOARD_PROJECT, () => []);
    await page.goto("/");
    await page.getByRole("link", { name: /^example-app/ }).first().click();
    await page.waitForURL(/\/projects\/id\/e2e-project-1\/board/);
    await expect(page.getByRole("heading", { name: "example-app" })).toBeVisible();
    await expect(page.getByRole("region", { name: "In Progress" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Awaiting Input" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Failed" })).toBeVisible();
  });
});

test.describe("Job Creation", () => {
  test("shows repo selector and prompt input", async ({ page }) => {
    await page.goto("/jobs/new");
    // Should have the prompt textarea
    const textarea = page.locator("textarea").first();
    await expect(textarea).toBeVisible();
  });

  test("has a create button", async ({ page }) => {
    await page.goto("/jobs/new");
    const createBtn = page.locator("button", { hasText: "Create Job" });
    await expect(createBtn).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// React #185 — Kanban board must not crash when job cards appear
// ---------------------------------------------------------------------------

/**
 * Reproduces the "Too many re-renders" (React error #185) that occurred when
 * Zustand store updates from SSE events were dispatched via queueMicrotask.
 *
 * Root cause: EventSource fires multiple SSE events in the same browser
 * macrotask when they arrive in the same TCP chunk. Each event handler queued
 * a queueMicrotask(() => dispatchSSEEvent(...)). All those microtasks land in
 * a single microtask checkpoint. Each Zustand set() causes React's
 * useSyncExternalStore to schedule its own queueMicrotask(flushSyncWork).
 * These interleaved microtasks make React's getSnapshot() return a different
 * value from what was captured at the start of the render, triggering the
 * "tearing" detection loop → React #185.
 *
 * Fix: dispatch SSE store updates via setTimeout(fn, 0) (macrotask) so they
 * can never land in the same microtask checkpoint as React's flush scheduling.
 */

const REPOSITORY = "/repos/example-app";
const JOB_FIXTURE: Job = {
  id: "e2e-job-running-01",
  repo: REPOSITORY,
  projectId: "e2e-project-1",
  prompt: "Refactor the authentication module",
  state: "running",
  sdk: "copilot",
  source: "managed",
  mode: "standard",
  observationOnly: false,
  sessionCount: 1,
  role: "worker",
  openDecisionCount: 0,
  baseRef: "main",
  worktreePath: null,
  branch: "refactor/auth",
  createdAt: new Date(Date.now() - 120_000).toISOString(),
  updatedAt: new Date(Date.now() - 10_000).toISOString(),
  completedAt: null,
  prUrl: null,
};

const COMPLETED_JOB_FIXTURE: Job = {
  ...JOB_FIXTURE,
  id: "e2e-job-done-02",
  state: "failed",
  failureReason: "Out of memory",
  completedAt: new Date(Date.now() - 5_000).toISOString(),
};

const BOARD_PROJECT_URL = "/projects/id/e2e-project-1/board";
const BOARD_PROJECT: ProjectResponse = {
  id: "e2e-project-1", name: "example-app", repoPaths: [REPOSITORY],
  createdAt: JOB_FIXTURE.createdAt, updatedAt: JOB_FIXTURE.updatedAt,
};

test.describe("React #185 – kanban renders job cards without infinite loop", () => {
  test("project board renders job cards fetched via REST without crashing", async ({
    page,
  }) => {
    // Capture console errors — React logs caught errors to console even when
    // an ErrorBoundary handles them (both in dev and prod builds).
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    // Send one buffered heartbeat, then keep the disconnected state stable
    // so the cards can only come from the REST job list.
    let streams = 0;
    await page.route("**/api/events*", async (route) => {
      if (streams++ > 0) return route.abort();
      await route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          "X-Accel-Buffering": "no",
        },
        body: "event: session_heartbeat\ndata: {}\n\n",
      });
    });

    // The first job-list read fails: the alert appears over an empty board.
    let jobs: Job[] | number = 503;
    await setupProjectBoardMocks(page, BOARD_PROJECT, () => jobs);
    await page.goto(BOARD_PROJECT_URL);
    const boardAlert = page.getByRole("alert").filter({ hasText: "Couldn't load jobs" });
    await expect(boardAlert).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole("region", { name: "In Progress" }).getByText("No jobs running")).toBeVisible();
    await expect(page.getByRole("region", { name: "Failed" }).getByText("All clear")).toBeVisible();
    await expect(page.getByText("Something went wrong")).not.toBeVisible();

    jobs = [JOB_FIXTURE, COMPLETED_JOB_FIXTURE];
    await boardAlert.getByRole("button", { name: "Retry" }).click();
    await expect(boardAlert).toHaveCount(0);

    await expect(page.getByRole("region", { name: "In Progress" }).getByRole("button", { name: `Job: ${JOB_FIXTURE.id}, Running` }))
      .toBeVisible({ timeout: 5_000 });
    await expect(page.getByRole("region", { name: "Failed" }).getByRole("button", { name: `Job: ${COMPLETED_JOB_FIXTURE.id}, Failed` }))
      .toBeVisible({ timeout: 5_000 });

    // If React #185 fires the ErrorBoundary catches it and shows this heading.
    // Check AFTER the job cards have appeared so we catch late-firing crashes
    // triggered by SSE reconnection events.
    await expect(page.getByText("Something went wrong")).not.toBeVisible();

    // No React loop error in the console.
    const reactLoopError = consoleErrors.find(
      (m) =>
        m.includes("Too many re-renders") ||
        m.includes("Minified React error #185") ||
        (m.includes("185") && m.includes("react.dev/errors")),
    );
    expect(
      reactLoopError,
      `React infinite-render error found in console: ${reactLoopError}`,
    ).toBeUndefined();
  });

  test("SSE snapshot event transitions empty kanban to job cards without crash", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    await setupProjectBoardMocks(page, BOARD_PROJECT, () => []);
    let releaseEvents!: () => void;
    const released = new Promise<void>((resolve) => { releaseEvents = resolve; });
    await page.route(`**/api/jobs/${JOB_FIXTURE.id}`, async (route) => {
      await route.fulfill({ json: JOB_FIXTURE });
    });
    const serveEvents = sseStreamOnce([
      { event: "session.heartbeat", data: {} },
      { event: "snapshot", data: { jobs: [JOB_FIXTURE, COMPLETED_JOB_FIXTURE], pendingApprovals: [] } },
      { event: "job.state_changed", data: {
        id: "board-state-1", session_id: JOB_FIXTURE.id, kind: "job.state_changed",
        timestamp: JOB_FIXTURE.updatedAt, payload: { state: "running", new_state: "running" }, metadata: {},
      } },
    ]);
    await page.route("**/api/events*", async (route) => {
      await released;
      await serveEvents(route);
    });

    await page.goto(BOARD_PROJECT_URL);
    await expect(page.getByRole("region", { name: "In Progress" }).getByText("No jobs running")).toBeVisible();
    await expect(page.getByRole("region", { name: "Failed" }).getByText("All clear")).toBeVisible();
    releaseEvents();

    // The buffered snapshot fills the board without a REST reload.
    await expect(page.getByRole("region", { name: "In Progress" }).getByRole("button", { name: `Job: ${JOB_FIXTURE.id}, Running` }))
      .toBeVisible({ timeout: 8_000 });
    await expect(page.getByRole("region", { name: "Failed" }).getByRole("button", { name: `Job: ${COMPLETED_JOB_FIXTURE.id}, Failed` }))
      .toBeVisible({ timeout: 8_000 });

    // Check for ErrorBoundary AFTER the transition, so we catch late crashes.
    await expect(page.getByText("Something went wrong")).not.toBeVisible();

    const reactLoopError = consoleErrors.find(
      (m) =>
        m.includes("Too many re-renders") ||
        m.includes("Minified React error #185") ||
        (m.includes("185") && m.includes("react.dev/errors")),
    );
    expect(
      reactLoopError,
      `React infinite-render error in console: ${reactLoopError}`,
    ).toBeUndefined();
  });
});

test.describe("API Health", () => {
  test("health endpoint returns healthy", async ({ request }) => {
    const response = await request.get("/api/health");
    expect(response.status()).toBe(200);
    const body = await response.json();
    expect(body.status).toBe("healthy");
    expect(body.version).toBeDefined();
  });

  test("jobs endpoint returns list", async ({ request }) => {
    const response = await request.get("/api/jobs");
    expect(response.status()).toBe(200);
    const body = await response.json();
    expect(body.items).toBeDefined();
    expect(Array.isArray(body.items)).toBe(true);
  });

  test("repos endpoint returns list", async ({ request }) => {
    const response = await request.get("/api/settings/repos");
    expect(response.status()).toBe(200);
    const body = await response.json();
    expect(body.items).toBeDefined();
  });
});
