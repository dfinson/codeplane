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
import { expect, type TestInfo } from "@playwright/test";

const REPO_ROOT = path.resolve("..");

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
    if (!owned || owned.exitCode !== null || owned.pid === undefined) return;
    const exited = new Promise<void>((resolve) => owned.once("exit", () => resolve()));
    if (process.platform === "win32") {
      try {
        execFileSync("taskkill", ["/PID", String(owned.pid), "/T", "/F"], { stdio: "pipe" });
      } catch {
        // taskkill /T exits non-zero when a tree member is already gone or refuses termination.
        // The port poll below is the real check that the server stopped.
        if (owned.exitCode === null) {
          try { execFileSync("taskkill", ["/PID", String(owned.pid), "/F"], { stdio: "pipe" }); } catch { /* already gone */ }
        }
      }
    } else {
      process.kill(-owned.pid, "SIGTERM");
      const timer = setTimeout(() => { try { process.kill(-owned.pid!, "SIGKILL"); } catch { /* already gone */ } }, 15_000);
      await exited;
      clearTimeout(timer);
    }
    await exited;
    // The port must be free before a restart reuses it.
    await expect
      .poll(async () => {
        try {
          await fetch(`${this.base}/api/health`);
          return "listening";
        } catch {
          return "stopped";
        }
      }, { timeout: 20_000 })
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
    await this.stop();
    const serverLog = info.outputPath(logName);
    writeFileSync(serverLog, this.output);
    await info.attach(logName, { path: serverLog, contentType: "text/plain" });
    rmSync(this.home, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
  }
}
