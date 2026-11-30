/**
 * A CodePlane server owned by one journey, on its own port and scratch
 * CODEPLANE_HOME, for journeys that must restart the backend or write state
 * that no HTTP route can produce. The UI and API are still driven for real.
 */
import { spawn, execFileSync, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import { expect, type TestInfo } from "@playwright/test";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

async function answers(url: string): Promise<boolean> {
  try {
    await fetch(url);
    return true;
  } catch {
    return false;
  }
}

function signalGroup(pid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(-pid, signal);
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "ESRCH") throw err;
  }
}

export class OwnServer {
  readonly base: string;
  readonly home: string;
  private server: ChildProcess | null = null;
  private output = "";

  constructor(readonly port: number, label: string) {
    this.base = `http://127.0.0.1:${port}`;
    this.home = mkdtempSync(path.join(tmpdir(), `cpl-${label}-home-`));
    writeFileSync(path.join(this.home, "config.yaml"), `server:\n  host: 127.0.0.1\n  port: ${port}\n`);
  }

  async start(): Promise<void> {
    if (await answers(`${this.base}/api/health`)) {
      throw new Error(`Port ${this.port} already answers, so this journey cannot own a server there.`);
    }
    this.output = "";
    const owned = spawn("uv", ["run", "--frozen", "cpl", "up", "--skip-preflight", "--dev", "--port", String(this.port)], {
      cwd: REPO_ROOT,
      env: { ...process.env, CODEPLANE_HOME: this.home, CODEPLANE_E2E_FAKE_AGENT: "1" },
      stdio: ["ignore", "pipe", "pipe"],
      detached: process.platform !== "win32",
    });
    this.server = owned;
    owned.stdout?.on("data", (chunk: { toString(): string }) => { this.output += chunk.toString(); });
    owned.stderr?.on("data", (chunk: { toString(): string }) => { this.output += chunk.toString(); });
    for (let count = 0; count < 240; count++) {
      if (owned.exitCode !== null) throw new Error(`Server exited early:\n${this.output}`);
      try {
        if ((await fetch(`${this.base}/api/health`)).ok) return;
      } catch {
        /* Wait for this journey's own server. */
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    throw new Error(`Server did not become ready:\n${this.output}`);
  }

  async stop(): Promise<void> {
    const owned = this.server;
    this.server = null;
    // Nothing was spawned (for example start() found the port busy), so there is no port of ours to wait on.
    if (!owned) return;
    if (owned.pid !== undefined) {
      const pid = owned.pid;
      const exited = owned.exitCode !== null || owned.signalCode !== null
        ? Promise.resolve()
        : new Promise<void>((resolve) => owned.once("exit", () => resolve()));
      if (process.platform === "win32") {
        // Kill the tree even when the uv parent already exited, so a surviving server child stops too.
        try {
          execFileSync("taskkill", ["/PID", String(pid), "/T", "/F"], { stdio: "pipe" });
        } catch {
          // taskkill /T exits non-zero when a tree member is already gone or refuses termination.
          // The port poll below is the real check that the server stopped.
        }
        await Promise.race([exited, new Promise<void>((resolve) => setTimeout(resolve, 15_000))]);
      } else {
        // Signal the whole group even when the uv parent already exited, so a surviving server child stops too.
        signalGroup(pid, "SIGTERM");
        const timer = setTimeout(() => signalGroup(pid, "SIGKILL"), 15_000);
        await exited;
        clearTimeout(timer);
      }
    }
    // The port must be free before a restart reuses it.
    await expect
      .poll(async () => ((await answers(`${this.base}/api/health`)) ? "listening" : "stopped"), { timeout: 20_000 })
      .toBe("stopped");
  }

  /** Run a Python snippet in the backend environment with CPL_DB pointing at this server's store. */
  python(script: string, env: Record<string, string>): string {
    return execFileSync("uv", ["run", "--frozen", "python", "-"], {
      cwd: REPO_ROOT,
      input: script,
      env: { ...process.env, CODEPLANE_HOME: this.home, CPL_DB: path.join(this.home, "data.db"), ...env },
      encoding: "utf8",
    });
  }

  /** Stop the server, attach its log to the test and delete the scratch home. */
  async dispose(info: TestInfo, logName: string): Promise<void> {
    try {
      await this.stop();
    } finally {
      try {
        const serverLog = info.outputPath(logName);
        writeFileSync(serverLog, this.output);
        await info.attach(logName, { path: serverLog, contentType: "text/plain" });
      } finally {
        rmSync(this.home, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
      }
    }
  }
}
