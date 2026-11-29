/**
 * Restart journey (PR #96, G14 + story heading level + G12 file blocks).
 *
 * Owns its own CodePlane server on a scratch CODEPLANE_HOME so it can stop and
 * restart it mid-journey. Nothing is mocked. The story version is inserted
 * straight into the server's own SQLite store while the server is stopped,
 * because the fake agent never emits `###` headings or file references; the
 * read path (story API, anchors, Story view) is exercised for real.
 */
import { spawn, execFileSync, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import process from "node:process";
import { expect, test } from "@playwright/test";
import {
  createJobAndWaitReview,
  createRepoAndProject,
  getDiff,
  seedDiffViaResume,
  uniqueTag,
  type DiffFile,
  type SeededProject,
} from "./orchestration-support";

const PORT = 18770;
const BASE = `http://127.0.0.1:${PORT}`;
const REPO_ROOT = path.resolve("..");

let server: ChildProcess | null = null;
let output = "";

async function startServer(home: string): Promise<void> {
  server = spawn("uv", ["run", "--frozen", "cpl", "up", "--skip-preflight", "--dev", "--port", String(PORT)], {
    cwd: REPO_ROOT,
    env: { ...process.env, CODEPLANE_HOME: home, CODEPLANE_E2E_FAKE_AGENT: "1" },
    stdio: ["ignore", "pipe", "pipe"],
    detached: process.platform !== "win32",
  });
  const owned = server;
  owned.stdout?.on("data", (chunk: { toString(): string }) => { output += chunk.toString(); });
  owned.stderr?.on("data", (chunk: { toString(): string }) => { output += chunk.toString(); });
  for (let count = 0; count < 240; count++) {
    if (owned.exitCode !== null) throw new Error(`Server exited early:\n${output}`);
    try {
      if ((await fetch(`${BASE}/api/health`)).ok) return;
    } catch {
      /* Wait for this journey's own server. */
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Server did not become ready:\n${output}`);
}

async function stopServer(): Promise<void> {
  const owned = server;
  server = null;
  if (!owned || owned.exitCode !== null || owned.pid === undefined) return;
  const exited = new Promise<void>((resolve) => owned.once("exit", () => resolve()));
  if (process.platform === "win32") {
    execFileSync("taskkill", ["/PID", String(owned.pid), "/T", "/F"], { stdio: "pipe" });
  } else {
    process.kill(-owned.pid, "SIGTERM");
    const timer = setTimeout(() => { try { process.kill(-owned.pid!, "SIGKILL"); } catch { /* already gone */ } }, 15_000);
    await exited;
    clearTimeout(timer);
  }
  await exited;
  // The port must be free before the restart reuses it.
  await expect
    .poll(async () => {
      try {
        await fetch(`${BASE}/api/health`);
        return "listening";
      } catch {
        return "stopped";
      }
    }, { timeout: 20_000 })
    .toBe("stopped");
}

/** Run a Python snippet against the stopped server's SQLite store. */
function sqlite(home: string, script: string, env: Record<string, string>): string {
  return execFileSync("uv", ["run", "--frozen", "python", "-"], {
    cwd: REPO_ROOT,
    input: script,
    env: { ...process.env, CPL_DB: path.join(home, "data.db"), ...env },
    encoding: "utf8",
  });
}

const SEED_STORY_VERSION = String.raw`
import json, os, sqlite3, uuid
from datetime import datetime, timezone
db = sqlite3.connect(os.environ["CPL_DB"])
job = os.environ["CPL_JOB"]
snapshots = db.execute("SELECT count(*) FROM diff_snapshots WHERE job_id = ?", (job,)).fetchone()[0]
if snapshots < 1:
    raise SystemExit(f"no diff_snapshots row for {job}")
removed = db.execute("DELETE FROM events WHERE job_id = ? AND kind = 'diff.updated'", (job,)).rowcount
version = db.execute("SELECT coalesce(max(version), 0) + 1 FROM job_story_versions WHERE job_id = ?", (job,)).fetchone()[0]
db.execute(
    "INSERT INTO job_story_versions (id, job_id, version, story_json, model, created_at) VALUES (?, ?, ?, ?, ?, ?)",
    (str(uuid.uuid4()), job, version, os.environ["CPL_STORY"], "e2e", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")),
)
db.execute("UPDATE jobs SET story_refresh_requested_at = NULL WHERE id = ?", (job,))
db.commit()
print(json.dumps({"snapshots": snapshots, "removedDiffEvents": removed, "version": version}))
`;

interface StoryBlockOut {
  type: string;
  text: string | null;
  level?: number | null;
  file?: string | null;
  anchors?: { filePath: string; hunkKey: string | null; side: string }[];
}

test.describe("Orchestration restart journey (own server)", () => {
  test("diff-snapshot-restart: diff, level-3 heading and file anchors survive a backend restart", async ({ page }) => {
    test.setTimeout(300_000);
    const home = mkdtempSync(path.join(tmpdir(), "cpl-orch-restart-home-"));
    writeFileSync(path.join(home, "config.yaml"), `server:\n  host: 127.0.0.1\n  port: ${PORT}\n`);
    let project: SeededProject | null = null;
    try {
      await startServer(home);
      const api = page.request;
      const tag = uniqueTag();
      project = await createRepoAndProject(api, BASE, tag);
      const job = await createJobAndWaitReview(api, BASE, project.repoPath, `Restart journey ${tag}`);
      const fileName = `restart-${tag}.txt`;
      const before = await seedDiffViaResume(api, BASE, job, fileName, "persisted\nacross\nrestart\n");
      const seeded = before.find((f) => f.path === fileName)!;
      expect(seeded.hunks).toHaveLength(1);
      const hunkKey = seeded.hunks[0].hunkKey;
      expect(hunkKey).toBeTruthy();

      // Let the background loop write its own story first so it does not append after ours.
      const storyUrl = `${BASE}/api/jobs/${encodeURIComponent(job.id)}/story`;
      await expect
        .poll(async () => {
          const body = (await (await api.get(storyUrl)).json()) as { pending: boolean; version: number | null };
          return !body.pending && (body.version ?? 0) >= 1;
        }, { timeout: 120_000, intervals: [2_000] })
        .toBe(true);

      await stopServer();

      const heading = `Sub-heading ${tag}`;
      const story = {
        blocks: [
          { type: "heading", text: `Overview ${tag}`, level: 2 },
          { type: "heading", text: heading, level: 3 },
          { type: "narrative", text: `Restart narrative ${tag}.` },
          { type: "reference", text: "seeded file", file: fileName, snippet: null },
        ],
        beat_count: 0,
        has_decisions: false,
        has_backtracks: false,
      };
      const seededDb = JSON.parse(sqlite(home, SEED_STORY_VERSION, { CPL_JOB: job.id, CPL_STORY: JSON.stringify(story) })) as {
        snapshots: number;
        removedDiffEvents: number;
        version: number;
      };
      expect(seededDb.snapshots).toBeGreaterThanOrEqual(1);

      await startServer(home);

      // G14: with diff.updated events gone and the worktree not live, only diff_snapshots can serve this.
      const after: DiffFile[] = await getDiff(api, BASE, job.id);
      expect(after).toEqual(before);

      const storyRes = await api.get(storyUrl);
      expect(storyRes.status()).toBe(200);
      const served = (await storyRes.json()) as { version: number; blocks: StoryBlockOut[] };
      expect(served.version).toBe(seededDb.version);
      expect(served.blocks).toContainEqual(expect.objectContaining({ type: "heading", text: heading, level: 3 }));
      const reference = served.blocks.find((b) => b.type === "reference" && b.file === fileName);
      expect(reference?.anchors?.[0]).toMatchObject({ filePath: fileName, hunkKey, side: "new" });

      await page.goto(`${BASE}/jobs/${encodeURIComponent(job.id)}`);
      await page.getByRole("button", { name: "Review", exact: true }).click();
      await page.getByRole("button", { name: "Changes", exact: true }).click();
      await page.getByText(fileName).first().click();
      await expect(page.getByText("persisted").first()).toBeVisible({ timeout: 15_000 });

      await page.getByRole("button", { name: "Story", exact: true }).click();
      await expect(page.locator("h5", { hasText: heading })).toBeVisible({ timeout: 20_000 });
      await expect(page.locator("h4", { hasText: `Overview ${tag}` })).toBeVisible();
      await expect(page.getByText("Files · 1")).toBeVisible();
      await expect(page.getByText(fileName).first()).toBeVisible();
    } finally {
      await stopServer();
      const serverLog = test.info().outputPath("restart-server.log");
      writeFileSync(serverLog, output);
      await test.info().attach("restart-server.log", { path: serverLog, contentType: "text/plain" });
      project?.cleanup();
      rmSync(home, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
    }
  });
});
