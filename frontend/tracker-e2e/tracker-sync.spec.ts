import { expect, test } from "@playwright/test";
import type { ChildProcess } from "node:child_process";
import { spawn, spawnSync } from "node:child_process";
import { mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { dirname, resolve } from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import type { TaskLinkInspection } from "../src/api/types";

const DEFAULT_BASE_URL = "http://127.0.0.1:18765";
const JIRA_TOKEN = "local-e2e-token";
const JIRA_EMAIL = "tracker-e2e@codeplane.local";
const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");

let backend: ChildProcess | undefined;
let backendOutput = "";
let codeplaneHome = "";
let jiraStatus = "To Do";
let jiraRequestCount = 0;
let jiraFailureMode = false;
let closeJira: (() => Promise<void>) | undefined;
let backendBaseUrl = "";
let projectId = "";
let credentialId = "";
let trackerLinkId = "";
let taskLinkId = "";
let memberRepoPath = "";
let addedRepoPath = "";
let startedJobId = "";
let backendSpawnError: Error | undefined;

interface TrackerLinksResponse {
  trackerLinks: Array<{
    id: string;
    summary: {
      tickets: Array<{ title: string; status: string }>;
      lastSyncedAt: string | null;
      lastError: string | null;
    } | null;
  }>;
}

interface TaskLinksResponse {
  items: Array<{
    id: string;
    trackerTicketRef: string | null;
    state: string;
    jobId: string | null;
  }>;
}

test.describe.configure({ mode: "serial" });

async function requestJson<T>(
  url: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: init?.body
      ? { "Content-Type": "application/json", ...init.headers }
      : init?.headers,
  });
  if (!response.ok) {
    throw new Error(
      `${init?.method ?? "GET"} ${url} failed: ${response.status} ${await response.text()}`,
    );
  }
  return response.json() as Promise<T>;
}

async function startFakeJira(): Promise<string> {
  const jiraAuthorization = `Basic ${Buffer.from(`${JIRA_EMAIL}:${JIRA_TOKEN}`).toString("base64")}`;
  const server = createServer((request, response) => {
    const url = new URL(request.url ?? "/", "http://127.0.0.1");
    if (request.method === "GET" && url.pathname === "/rest/api/3/search/jql") {
      if (jiraFailureMode) {
        response.writeHead(503, { "Content-Type": "application/json" });
        response.end(JSON.stringify({ error: "temporary Jira outage" }));
        return;
      }
      const validRequest =
        request.headers.authorization === jiraAuthorization &&
        url.searchParams.get("jql")?.includes('project = "TEST"') &&
        url.searchParams.get("fields") === "summary,status" &&
        url.searchParams.get("maxResults") === "100";
      if (!validRequest) {
        response.writeHead(400, { "Content-Type": "application/json" });
        response.end(JSON.stringify({ error: "invalid Jira request" }));
        return;
      }

      jiraRequestCount += 1;
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(
        JSON.stringify({
          issues: [
            {
              id: "10001",
              key: "TEST-1",
              fields: {
                summary: "Deterministic Jira ticket",
                status: { name: jiraStatus },
              },
            },
          ],
        }),
      );
      return;
    }
    response.writeHead(404, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ error: "not found" }));
  });

  await new Promise<void>((resolveReady, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolveReady);
  });
  const address = server.address() as AddressInfo;
  closeJira = () =>
    new Promise<void>((resolveClosed, reject) => {
      if (!server.listening) {
        resolveClosed();
        return;
      }
      server.close((error) => (error ? reject(error) : resolveClosed()));
    });
  return `http://127.0.0.1:${address.port}`;
}

function initializeGitRepo(path: string): void {
  const commands = [
    ["init"],
    ["config", "user.email", "tracker-e2e@codeplane.local"],
    ["config", "user.name", "CodePlane Tracker E2E"],
    ["add", "README.md"],
    ["commit", "-m", "Initial fixture"],
  ];
  for (const args of commands) {
    const result = spawnSync("git", args, {
      cwd: path,
      windowsHide: true,
      encoding: "utf8",
    });
    if (result.status !== 0) {
      throw new Error(
        `git ${args.join(" ")} failed in ${path}: ${result.stderr || result.stdout}`,
      );
    }
  }
}

async function waitForBackend(url: string): Promise<void> {
  const deadline = Date.now() + 120_000;
  let lastError: unknown;
  while (Date.now() < deadline) {
    if (backendSpawnError) {
      throw new Error(`CodePlane failed to start: ${backendSpawnError.message}`);
    }
    if (backend && (backend.exitCode !== null || backend.signalCode !== null)) {
      throw new Error(
        `CodePlane exited before becoming ready (${backend.exitCode ?? backend.signalCode}).\n${backendOutput}`,
      );
    }
    try {
      const response = await fetch(`${url}/api/health`);
      if (response.ok) return;
      lastError = `${response.status} ${await response.text()}`;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 500));
  }
  throw new Error(
    `CodePlane did not become ready: ${String(lastError)}\n${backendOutput}`,
  );
}

async function assertPortAvailable(port: number): Promise<void> {
  const probe = createServer();
  await new Promise<void>((resolveReady, reject) => {
    probe.once("error", reject);
    probe.listen(port, "127.0.0.1", resolveReady);
  });
  await new Promise<void>((resolveClosed, reject) => {
    probe.close((error) => (error ? reject(error) : resolveClosed()));
  });
}

async function stopProcess(child: ChildProcess): Promise<void> {
  if (
    child.exitCode !== null ||
    child.signalCode !== null ||
    child.pid === undefined
  ) {
    return;
  }
  const exited = new Promise<void>((resolveExit) =>
    child.once("exit", () => resolveExit()),
  );
  let taskkillOutput = "";
  if (process.platform === "win32") {
    // taskkill /T exits non-zero when a child is already exiting, so the exit
    // of the backend itself decides success.
    const result = spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
      windowsHide: true,
      encoding: "utf8",
    });
    if (result.status !== 0) {
      taskkillOutput = result.stderr || result.stdout;
    }
  } else {
    process.kill(-child.pid, "SIGTERM");
  }

  const exitedPromptly = await Promise.race([
    exited.then(() => true),
    new Promise<false>((resolveTimeout) =>
      setTimeout(() => resolveTimeout(false), 5_000),
    ),
  ]);
  if (!exitedPromptly && process.platform !== "win32") {
    process.kill(-child.pid, "SIGKILL");
    await exited;
  } else if (!exitedPromptly) {
    throw new Error(
      `CodePlane process ${child.pid} did not exit after taskkill: ${taskkillOutput}`,
    );
  }
}

const SETTLED_JOB_STATES = new Set(["completed", "failed", "canceled", "review"]);

// A started job owns an agent process tree. Let CodePlane end it through the
// cancel route before the backend is killed, so no orphaned agent outlives the run.
async function settleStartedJob(): Promise<void> {
  if (!startedJobId || !backendBaseUrl) {
    return;
  }
  const jobUrl = `${backendBaseUrl}/api/jobs/${startedJobId}`;
  let job = await requestJson<{ state: string }>(jobUrl);
  if (!SETTLED_JOB_STATES.has(job.state)) {
    job = await requestJson<{ state: string }>(`${jobUrl}/cancel`, { method: "POST" });
  }
  const deadline = Date.now() + 30_000;
  while (!SETTLED_JOB_STATES.has(job.state)) {
    if (Date.now() > deadline) {
      throw new Error(`Job ${startedJobId} stayed ${job.state} after cancel`);
    }
    await new Promise((resolveDelay) => setTimeout(resolveDelay, 500));
    job = await requestJson<{ state: string }>(jobUrl);
  }
}

async function cleanup(): Promise<void> {
  const results = await Promise.allSettled([settleStartedJob()]);
  results.push(
    ...(await Promise.allSettled([
      backend ? stopProcess(backend) : Promise.resolve(),
    ])),
  );
  results.push(
    ...(await Promise.allSettled([
      closeJira ? closeJira() : Promise.resolve(),
      codeplaneHome
        ? rm(codeplaneHome, { recursive: true, force: true })
        : Promise.resolve(),
    ])),
  );
  const failures = results.filter(
    (result): result is PromiseRejectedResult => result.status === "rejected",
  );
  if (failures.length > 0) {
    const reasons = failures.map((failure) => failure.reason);
    throw new AggregateError(
      reasons,
      `Tracker E2E cleanup failed: ${reasons.map((reason) => String(reason)).join("; ")}`,
    );
  }
}

async function waitForScheduledSummary(): Promise<TrackerLinksResponse> {
  const deadline = Date.now() + 80_000;
  let lastObserved: TrackerLinksResponse | undefined;
  while (Date.now() < deadline) {
    lastObserved = await requestJson<TrackerLinksResponse>(
      `${backendBaseUrl}/api/projects/${projectId}/tracker-links`,
    );
    const ticket = lastObserved.trackerLinks[0]?.summary?.tickets[0];
    if (
      ticket?.title === "Deterministic Jira ticket" &&
      ticket.status === "To Do"
    ) {
      return lastObserved;
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 750));
  }
  throw new Error(
    `Scheduled tracker summary was not persisted. Last response: ${JSON.stringify(lastObserved)}`,
  );
}

test.beforeAll(async () => {
  backendBaseUrl =
    process.env.CODEPLANE_TRACKER_E2E_BASE_URL ?? DEFAULT_BASE_URL;
  const parsedBaseUrl = new URL(backendBaseUrl);
  backendBaseUrl = parsedBaseUrl.origin;
  const backendPort = Number(parsedBaseUrl.port);

  try {
    if (
      parsedBaseUrl.protocol !== "http:" ||
      parsedBaseUrl.hostname !== "127.0.0.1" ||
      parsedBaseUrl.pathname !== "/" ||
      parsedBaseUrl.search !== "" ||
      parsedBaseUrl.hash !== "" ||
      !Number.isInteger(backendPort) ||
      backendPort < 1
    ) {
      throw new Error(
        "CODEPLANE_TRACKER_E2E_BASE_URL must be an http://127.0.0.1 URL with an explicit port",
      );
    }
    await assertPortAvailable(backendPort);
    const jiraBaseUrl = await startFakeJira();
    // The backend stores canonical paths. On Windows tmpdir() can be an 8.3 short path.
    codeplaneHome = await realpath(await mkdtemp(resolve(tmpdir(), "codeplane-tracker-e2e-")));
    memberRepoPath = resolve(codeplaneHome, "member-repo");
    addedRepoPath = resolve(codeplaneHome, "added-repo");
    await Promise.all([
      mkdir(memberRepoPath, { recursive: true }),
      mkdir(addedRepoPath, { recursive: true }),
    ]);
    await Promise.all([
      writeFile(resolve(memberRepoPath, "README.md"), "# Member repository\n"),
      writeFile(resolve(addedRepoPath, "README.md"), "# Added repository\n"),
    ]);
    initializeGitRepo(memberRepoPath);
    initializeGitRepo(addedRepoPath);

    const launchScript = [
      "import uvicorn",
      "from backend.app_factory import create_app",
      `uvicorn.run(create_app(), host="127.0.0.1", port=${backendPort}, log_level="warning")`,
    ].join("; ");

    backend = spawn(
      "uv",
      ["run", "--no-sync", "python", "-c", launchScript],
      {
        cwd: repoRoot,
        detached: true,
        env: {
          ...process.env,
          CODEPLANE_HOME: codeplaneHome,
          CODEPLANE_E2E_FAKE_AGENT: "1",
          PYTHONIOENCODING: "utf-8",
          PYTHONUTF8: "1",
        },
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      },
    );
    backend.once("error", (error) => {
      backendSpawnError = error;
    });
    backend.stdout?.on("data", (chunk) => {
      backendOutput += chunk.toString();
    });
    backend.stderr?.on("data", (chunk) => {
      backendOutput += chunk.toString();
    });

    await waitForBackend(backendBaseUrl);
    const project = await requestJson<{ id: string }>(
      `${backendBaseUrl}/api/settings/projects`,
      {
        method: "POST",
        body: JSON.stringify({
          name: "Tracker E2E Project",
          repoPaths: [repoRoot, memberRepoPath],
        }),
      },
    );
    projectId = project.id;
    const credential = await requestJson<{ id: string }>(
      `${backendBaseUrl}/api/settings/credentials`,
      {
        method: "POST",
        body: JSON.stringify({
          provider: "jira",
          label: "Local Jira",
          baseUrl: jiraBaseUrl,
          pat: JIRA_TOKEN,
          email: JIRA_EMAIL,
        }),
      },
    );
    credentialId = credential.id;
  } catch (error) {
    try {
      await cleanup();
    } catch (cleanupError) {
      throw new AggregateError(
        [error, cleanupError],
        "Tracker E2E setup and cleanup failed",
      );
    }
    throw error;
  }
});

test.afterAll(async () => {
  await cleanup();
});

test("navigates project-first scope and manages membership and tracker attachment", async ({
  page,
}) => {
  await page.goto(`${backendBaseUrl}/projects`);

  await expect(page.getByRole("heading", { name: "Projects" })).toBeVisible();
  await page.getByRole("button", { name: "Open Tracker E2E Project" }).click();
  // A project opens on its board, the same board as the global scope filtered to its repositories.
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/board`,
  );
  await expect(page.getByRole("region", { name: "In Progress" })).toBeVisible();

  const views = page.getByRole("navigation", { name: "Views" });
  await views.getByRole("link", { name: "History", exact: true }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/history`,
  );
  await views.getByRole("link", { name: "Board", exact: true }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/board`,
  );

  // Repositories are a filter inside the project scope, kept in the URL.
  await page.getByRole("button", { name: "Repository: All repos" }).click();
  await page.getByRole("menuitemradio", { name: "member-repo" }).click();
  await expect(page.getByRole("button", { name: "Repository: member-repo" })).toBeVisible();
  expect(new URL(page.url()).searchParams.get("repo")).toBe(memberRepoPath);
  await page.reload();
  await expect(page.getByRole("button", { name: "Repository: member-repo" })).toBeVisible();

  await page.getByRole("link", { name: "Tracker E2E Project settings" }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/settings`,
  );
  await expect(
    page.getByRole("heading", { name: "Project configuration" }),
  ).toBeVisible();

  await page.getByPlaceholder("/absolute/path/to/repo").fill(addedRepoPath);
  await page.getByRole("button", { name: "Add" }).click();
  await page.getByRole("button", { name: "Save project" }).click();
  await expect(page.getByText("Project updated")).toBeVisible();
  await expect(page.getByText("3 total")).toBeVisible();

  await page.getByRole("button", { name: "Remove added-repo" }).click();
  await page.getByRole("button", { name: "Save project" }).click();
  await expect(
    page.getByRole("heading", {
      name: "Remove repositories from this Project?",
    }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Remove repositories" }).click();
  await expect(page.getByText("2 total")).toBeVisible();

  await expect(page.getByLabel("Select tracker credential")).toHaveValue(
    credentialId,
  );
  await page.getByLabel("Board or org ref").fill("TEST");
  await page.getByRole("button", { name: "Attach" }).click();
  await expect(page.getByText("Board link attached")).toBeVisible();
  await expect(page.getByText("Local Jira").last()).toBeVisible();

  const links = await requestJson<TrackerLinksResponse>(
    `${backendBaseUrl}/api/projects/${projectId}/tracker-links`,
  );
  expect(links.trackerLinks).toHaveLength(1);
  trackerLinkId = links.trackerLinks[0]?.id ?? "";
  expect(trackerLinkId).not.toBe("");
});

test("retries provider refresh and assigns a tracker ticket through the UI", async ({
  page,
}) => {
  await waitForScheduledSummary();
  expect(jiraRequestCount).toBeGreaterThanOrEqual(2);

  await page.goto(`${backendBaseUrl}/settings`);
  await expect(
    page.getByText("Deterministic Jira ticket", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("To Do", { exact: true })).toBeVisible();

  jiraFailureMode = true;
  await page.getByRole("button", { name: "Refresh TEST" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Tracker provider read failed" }),
  ).toBeVisible();
  await expect(page.getByText("Deterministic Jira ticket", { exact: true })).toBeVisible();
  await expect(page.getByText("To Do", { exact: true })).toBeVisible();

  jiraFailureMode = false;
  jiraStatus = "In Progress";
  const requestsBeforeRetry = jiraRequestCount;
  await page.getByRole("button", { name: "Refresh TEST" }).click();
  await expect(page.getByText("In Progress", { exact: true })).toBeVisible();
  expect(jiraRequestCount).toBeGreaterThanOrEqual(requestsBeforeRetry + 1);

  await page.getByRole("button", { name: "Assign task for TEST-1" }).click();
  await page.getByLabel("Task repository").selectOption(memberRepoPath);
  await page.getByLabel("Task prompt").fill("Implement TEST-1 from the synced Jira ticket");
  await page.getByRole("button", { name: "Create TaskLink" }).click();
  await expect(page.getByText("Assigned TEST-1 as a task.")).toBeVisible();

  let assigned: TaskLinksResponse["items"][number] | undefined;
  await expect
    .poll(async () => {
      const taskLinks = await requestJson<TaskLinksResponse>(
        `${backendBaseUrl}/api/settings/projects/${projectId}/task-links`,
      );
      assigned = taskLinks.items.find((item) => item.trackerTicketRef === "TEST-1");
      return assigned?.state;
    })
    .toBe("ready");
  taskLinkId = assigned?.id ?? "";
  expect(taskLinkId).not.toBe("");
});

test("starts the assigned TaskLink from the project board and returns through its breadcrumb", async ({
  page,
}) => {
  await page.goto(`${backendBaseUrl}/projects/id/${projectId}/board`);
  const taskCard = page.locator('[aria-label^="Task recipe: TEST-1"]');
  await expect(taskCard).toHaveAttribute("aria-label", /ready$/);
  // The card names the repository by its folder, never by its absolute path.
  await expect(taskCard).toContainText("member-repo");
  await expect(taskCard).not.toContainText(memberRepoPath);

  const inspectionResponsePromise = page.waitForResponse(
    (response) => response.url().endsWith(`/api/settings/projects/${projectId}/task-links/${taskLinkId}`) &&
      response.request().method() === "GET",
  );
  await taskCard.getByRole("button", { name: "Inspect task" }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/board/task/${taskLinkId}`,
  );
  const inspectionResponse = await inspectionResponsePromise;
  expect(inspectionResponse.ok()).toBe(true);
  const inspection: TaskLinkInspection = await inspectionResponse.json();
  expect(inspection.task).toMatchObject({
    id: taskLinkId, projectId, state: "ready", trackerTicketRef: "TEST-1", trackerLinkId, repoPath: memberRepoPath,
  });
  const inspector = page.getByRole("region", { name: "Task inspector" });
  await expect(inspector).toContainText("Implement TEST-1 from the synced Jira ticket");

  const startResponsePromise = page.waitForResponse(
    (response) =>
      response.url().endsWith(
        `/api/settings/projects/${projectId}/task-links/${taskLinkId}/start`,
      ) && response.request().method() === "POST",
  );
  await inspector.getByRole("button", { name: "Start inspected task" }).click();
  const startResponse = await startResponsePromise;
  expect(startResponse.status()).toBe(200);
  const started = (await startResponse.json()) as {
    state: string;
    jobId: string | null;
  };
  startedJobId = started.jobId ?? "";
  expect(started.state).toBe("running");
  expect(started.jobId).toBeTruthy();
  await expect(page).toHaveURL(`${backendBaseUrl}/jobs/${started.jobId}`);

  // A started task is no longer planned work: the board shows its Job instead of the task card.
  const open = await requestJson<TaskLinksResponse>(
    `${backendBaseUrl}/api/task-links?projectId=${encodeURIComponent(projectId)}`,
  );
  expect(open.items.map((item) => item.id)).not.toContain(taskLinkId);
  await page.goto(`${backendBaseUrl}/projects/id/${projectId}/board`);
  await expect(page.locator('[aria-label^="Task recipe: TEST-1"]')).toHaveCount(0);

  // The task stays inspectable by deep link and leads to the Job it started.
  await page.goto(`${backendBaseUrl}/projects/id/${projectId}/board/task/${taskLinkId}`);
  const startedInspector = page.getByRole("region", { name: "Task inspector" });
  const openJob = startedInspector.getByRole("link", { name: "Open linked Job" });
  await expect(openJob).toHaveAttribute("href", `/jobs/${started.jobId}`);
  await openJob.click();
  await expect(page).toHaveURL(`${backendBaseUrl}/jobs/${started.jobId}`);

  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  await expect(
    breadcrumb.getByRole("link", { name: "Tracker E2E Project" }),
  ).toBeVisible();
  await expect(
    breadcrumb.getByRole("link", { name: "member-repo" }),
  ).toBeVisible();
  await expect(breadcrumb.getByRole("link", { name: "TEST-1" })).toBeVisible();

  await breadcrumb.getByRole("link", { name: "TEST-1" }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/board/task/${taskLinkId}`,
  );
  await page.goBack();
  await breadcrumb.getByRole("link", { name: "Tracker E2E Project" }).click();
  await expect(page).toHaveURL(
    `${backendBaseUrl}/projects/id/${projectId}/board`,
  );
});
