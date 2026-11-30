/**
 * Task-link chain journey (U9 task chains in the Task inspector).
 *
 * Owns its own CodePlane server on a scratch CODEPLANE_HOME. Story ingestion
 * is the only producer of task-link dependency edges and no HTTP route writes
 * them, so the three-task chain is written through TaskLinkRepository.upsert_many,
 * the same call ingestion makes. Everything after that is real: the inspector,
 * Start, the fake agent run, the merge and the dependent task spawning, with
 * the chain view following along over SSE without a reload.
 */
import { expect, test, type Locator } from "@playwright/test";
import { createRepoAndProject, getJob, uniqueTag, waitForState, type SeededProject } from "./orchestration-support";
import { OwnServer } from "./own-server";

const PORT = 18771;

const SEED_CHAIN = String.raw`
import asyncio, json, os
from pathlib import Path
from backend.persistence.database import create_engine, create_session_factory
from backend.persistence.task_link_repo import TaskLinkRepository

async def main():
    engine = create_engine(Path(os.environ["CPL_DB"]))
    try:
        repo = os.environ["CPL_REPO"]
        tag = os.environ["CPL_TAG"]
        async with create_session_factory(engine)() as session:
            links = await TaskLinkRepository(session).upsert_many(os.environ["CPL_PROJECT"], [
                {"repo_path": repo, "story_node_id": f"{tag}-1-design", "epic_id": f"epic-{tag}"},
                {"repo_path": repo, "story_node_id": f"{tag}-2-build", "epic_id": f"epic-{tag}",
                 "depends_on": [f"{repo}::{tag}-1-design"]},
                {"repo_path": repo, "story_node_id": f"{tag}-3-ship", "epic_id": f"epic-{tag}",
                 "depends_on": [f"{repo}::{tag}-2-build"]},
            ])
            await session.commit()
            print(json.dumps({link.story_node_id: {"id": link.id, "chainRootId": link.chain_root_id} for link in links}))
    finally:
        await engine.dispose()

asyncio.run(main())
`;

interface SeededLink {
  id: string;
  chainRootId: string;
}

function chainEntry(chain: Locator, label: string): Locator {
  return chain.locator("ol > li").filter({ hasText: label });
}

test.describe("Task-link chain journey (own server)", () => {
  test("task-link-chain: levels, unblocks and predecessor links follow a live chain from Start to dependent spawn", async ({ page }) => {
    test.setTimeout(300_000);
    const own = new OwnServer(PORT, "task-chain");
    const BASE = own.base;
    let project: SeededProject | null = null;
    try {
      await own.start();
      const api = page.request;
      const tag = uniqueTag();
      project = await createRepoAndProject(api, BASE, tag);
      const projectRes = await api.get(`${BASE}/api/settings/projects/${encodeURIComponent(project.id)}`);
      expect(projectRes.status()).toBe(200);
      // Seed against the path exactly as the project stored it.
      const repoPath = ((await projectRes.json()) as { repoPaths: string[] }).repoPaths[0];

      const seeded = JSON.parse(
        own.python(SEED_CHAIN, { CPL_PROJECT: project.id, CPL_REPO: repoPath, CPL_TAG: tag }),
      ) as Record<string, SeededLink>;
      const design = seeded[`${tag}-1-design`];
      const build = seeded[`${tag}-2-build`];
      const ship = seeded[`${tag}-3-ship`];
      expect(build.chainRootId).toBe(design.id);
      expect(ship.chainRootId).toBe(design.id);

      const taskUrl = (id: string) => `${BASE}/projects/id/${encodeURIComponent(project!.id)}/board/task/${encodeURIComponent(id)}`;

      // The middle task shows the whole chain by level, itself marked as the current step.
      await page.goto(taskUrl(build.id));
      const inspector = page.locator('section[aria-label="Task inspector"]');
      const chain = inspector.locator('section[aria-label="Task chain"]');
      await expect(chain.getByText(`3 tasks share chain root ${tag}-1-design.`, { exact: false })).toBeVisible({ timeout: 20_000 });
      await expect(chain.locator("ol > li")).toHaveCount(3);
      await expect(chain.locator("ol > li").nth(0)).toContainText("Level 1");
      await expect(chain.locator("ol > li").nth(0)).toContainText(`${tag}-1-design`);
      await expect(chain.locator("ol > li").nth(1)).toContainText("Level 2");
      await expect(chain.locator("ol > li").nth(2)).toContainText("Level 3");
      const current = chain.locator('li[aria-current="step"]');
      await expect(current).toHaveCount(1);
      await expect(current).toContainText(`${tag}-2-build (this task)`);
      await expect(current.getByText("waiting", { exact: true })).toBeVisible();
      await expect(chainEntry(chain, `${tag}-1-design`).getByText("ready", { exact: true })).toBeVisible();
      await expect(chainEntry(chain, `${tag}-1-design`).getByRole("link", { name: "Open Job" })).toHaveCount(0);

      // Unblocks lists the successor, and the predecessor card shows the unmet delivery condition.
      const unblocks = inspector.locator('section[aria-label="Unblocks"]');
      await expect(unblocks.getByRole("link", { name: `${tag}-3-ship` })).toBeVisible();
      await expect(unblocks.getByText("waiting", { exact: true })).toBeVisible();
      await expect(inspector.getByText("Not satisfied / No Job / No delivery resolution")).toBeVisible();
      await expect(inspector.getByRole("button", { name: "Start inspected task" })).toBeDisabled();

      // Chain links navigate between members, and the last task unblocks nothing.
      await chainEntry(chain, `${tag}-3-ship`).getByRole("link", { name: `${tag}-3-ship` }).click();
      await expect(page).toHaveURL(taskUrl(ship.id));
      await expect(chain.locator('li[aria-current="step"]')).toContainText(`${tag}-3-ship (this task)`);
      await expect(unblocks.getByText("No task waits on this one.")).toBeVisible();

      // The predecessor link goes back to the build task.
      await inspector.getByRole("link", { name: "Inspect predecessor task" }).click();
      await expect(page).toHaveURL(taskUrl(build.id));
      await expect(chain.locator('li[aria-current="step"]')).toContainText(`${tag}-2-build (this task)`);

      // Start the root outside this page. The open chain view picks the change up live, without a reload.
      await page.evaluate(() => { (window as unknown as { __chainNoReload?: boolean }).__chainNoReload = true; });
      const startRes = await api.post(
        `${BASE}/api/settings/projects/${encodeURIComponent(project.id)}/task-links/${encodeURIComponent(design.id)}/start`,
      );
      expect(startRes.status(), await startRes.text()).toBe(200);
      const designJobId = ((await startRes.json()) as { jobId: string | null }).jobId;
      expect(designJobId).toBeTruthy();
      const designEntry = chainEntry(chain, `${tag}-1-design`);
      await expect(designEntry.getByRole("link", { name: "Open Job" })).toHaveAttribute(
        "href",
        `/jobs/${encodeURIComponent(designJobId!)}`,
        { timeout: 30_000 },
      );
      await expect(designEntry.getByText("ready", { exact: true })).toHaveCount(0);
      await expect(inspector.getByRole("link", { name: "Open predecessor Job" })).toBeVisible({ timeout: 30_000 });
      await expect(page).toHaveURL(taskUrl(build.id));
      expect(await page.evaluate(() => (window as unknown as { __chainNoReload?: boolean }).__chainNoReload)).toBe(true);

      // Merging the root's Job is the delivery that unblocks the build task, which then spawns its own Job.
      await waitForState(api, BASE, designJobId!, "review", 120_000);
      const resolveRes = await api.post(`${BASE}/api/jobs/${encodeURIComponent(designJobId!)}/resolve`, {
        data: { action: "merge" },
      });
      expect(resolveRes.status(), await resolveRes.text()).toBe(200);
      expect(((await resolveRes.json()) as { resolution: string }).resolution).toBe("merged");
      expect((await getJob(api, BASE, designJobId!)).state).toBe("completed");

      await expect(designEntry.getByText("completed", { exact: true })).toBeVisible({ timeout: 60_000 });
      await expect(inspector.getByText("Satisfied / completed / merged")).toBeVisible({ timeout: 60_000 });
      const linkedJob = inspector.getByRole("link", { name: "Open linked Job" });
      await expect(linkedJob).toBeVisible({ timeout: 60_000 });
      await expect(chain.locator('li[aria-current="step"]').getByRole("link", { name: "Open Job" })).toBeVisible();

      // The spawned Job is the build task's own, reached from the inspector.
      await linkedJob.click();
      await expect(page).toHaveURL(/\/jobs\/[^/]+$/);
      const buildJobId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop()!);
      expect(buildJobId).not.toBe(designJobId);
      const tasks = (await (await api.get(`${BASE}/api/settings/projects/${encodeURIComponent(project.id)}/task-links`)).json()) as {
        items: { id: string; jobId: string | null }[];
      };
      expect(tasks.items.find((t) => t.id === build.id)?.jobId).toBe(buildJobId);
    } finally {
      try {
        await own.dispose(test.info(), "task-chain-server.log");
      } finally {
        project?.cleanup();
      }
    }
  });
});
