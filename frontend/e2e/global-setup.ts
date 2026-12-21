/**
 * Playwright global setup for the live-server E2E suite.
 *
 * The suite runs against a real CodePlane server (see playwright.config.ts
 * webServer) backed by a fresh SQLite database with zero registered
 * Projects. Several specs (codeplane.spec.ts, edge-cases.spec.ts) exercise
 * the actual root "/" route rather than mocking `/api/settings/projects`,
 * so they need at least one real Project to exist for the Projects
 * overview and sidebar Project list to render their non-empty state.
 *
 * This registers the checked-out repository itself as a Project against
 * the running server, once, before any test executes.
 *
 * It also starts a human UI session the way a person does, by exchanging the
 * launch token from CODEPLANE_HOME/ui-launch-token, and saves the session
 * cookies as the storage state every spec starts from.
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { FullConfig } from "@playwright/test";

const dirname = path.dirname(fileURLToPath(import.meta.url));

// The real-backend journeys start several fake-agent jobs at once. With the
// default limit of 2, a job that lands in the queue behind follow-ups that
// never claim a slot is not dequeued again, so the suite raises the limit to
// the API's maximum for the run and restores it afterwards.
const E2E_MAX_CONCURRENT_JOBS = 10;

const STORAGE_STATE_PATH = path.join(dirname, ".auth", "ui-session.json");

function readLaunchToken(): string {
  const home = process.env.CODEPLANE_HOME ?? path.join(os.homedir(), ".codeplane");
  return readFileSync(path.join(home, "ui-launch-token"), "utf-8").trim();
}

async function saveUiSession(baseURL: string): Promise<void> {
  const res = await fetch(`${baseURL}/api/auth/csrf?ui_token=${encodeURIComponent(readLaunchToken())}`);
  if (!res.ok) {
    throw new Error(`global-setup: launch token was refused (status ${res.status})`);
  }
  const { hostname } = new URL(baseURL);
  const cookies = res.headers.getSetCookie().map((header) => {
    const [pair, ...attributes] = header.split(";").map((part) => part.trim());
    const separator = pair!.indexOf("=");
    const flags = attributes.map((attribute) => attribute.toLowerCase());
    return {
      name: pair!.slice(0, separator),
      value: pair!.slice(separator + 1),
      domain: hostname,
      path: "/",
      expires: -1,
      httpOnly: flags.includes("httponly"),
      secure: flags.includes("secure"),
      sameSite: "Strict" as const,
    };
  });
  mkdirSync(path.dirname(STORAGE_STATE_PATH), { recursive: true });
  writeFileSync(STORAGE_STATE_PATH, JSON.stringify({ cookies, origins: [] }, null, 2));
}

async function setMaxConcurrentJobs(baseURL: string, value: number): Promise<number> {
  const res = await fetch(`${baseURL}/api/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ maxConcurrentJobs: value }),
  });
  if (!res.ok) {
    const body = await res.text().catch(() => "<no body>");
    throw new Error(`global-setup: failed to set maxConcurrentJobs (status ${res.status}): ${body}`);
  }
  const settings = (await res.json()) as { maxConcurrentJobs: number };
  return settings.maxConcurrentJobs;
}

export default async function globalSetup(config: FullConfig): Promise<() => Promise<void>> {
  const baseURL = config.projects[0]?.use?.baseURL ?? "http://127.0.0.1:8080";
  const repoPath = path.resolve(dirname, "..", "..");
  await saveUiSession(baseURL);

  const res = await fetch(`${baseURL}/api/settings/projects`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: "CodePlane", repoPaths: [repoPath] }),
  });

  // 201 = created; 409 means a prior run already registered it (e.g. a
  // reused dev server outside CI) — both are fine to proceed with.
  if (!res.ok && res.status !== 409) {
    const body = await res.text().catch(() => "<no body>");
    throw new Error(
      `global-setup: failed to seed a Project for E2E (status ${res.status}): ${body}`,
    );
  }

  const current = await fetch(`${baseURL}/api/settings`);
  if (!current.ok) {
    throw new Error(`global-setup: failed to read settings (status ${current.status})`);
  }
  const original = ((await current.json()) as { maxConcurrentJobs: number }).maxConcurrentJobs;
  await setMaxConcurrentJobs(baseURL, Math.max(original, E2E_MAX_CONCURRENT_JOBS));

  return async () => {
    await setMaxConcurrentJobs(baseURL, original);
  };
}
