/**
 * Orchestration acceptance journeys (PR #96) against the real backend.
 *
 * Requires the server Playwright starts (or reuses) on the baseURL with
 * CODEPLANE_E2E_FAKE_AGENT=1. No route is mocked. Each journey seeds its
 * own throwaway git repo and project through the public REST API.
 */
import { expect, test, type APIRequestContext } from "@playwright/test";
import {
  continueJob,
  createJobAndWaitReview,
  createRepoAndProject,
  getJob,
  openLineage,
  seedDiffViaResume,
  uniqueTag,
  waitForState,
  type JobRecord,
  type SeededProject,
} from "./orchestration-support";

const BASE = "";

interface GraphResponse {
  rootJobId: string;
  nodes: { id: string; parentJobId: string | null; depth: number; childCount: number }[];
  edges: { kind: string; sourceJobId: string; targetJobId: string }[];
}

let project: SeededProject | null = null;

test.afterEach(() => {
  project?.cleanup();
  project = null;
});

async function parentWithChildren(api: APIRequestContext, tag: string, count: number): Promise<{
  parent: JobRecord;
  children: JobRecord[];
}> {
  project = await createRepoAndProject(api, BASE, tag);
  const parent = await createJobAndWaitReview(api, BASE, project.repoPath, `Orchestration parent ${tag}`);
  const children: JobRecord[] = [];
  for (let i = 1; i <= count; i++) {
    children.push(await continueJob(api, BASE, parent.id, `Follow-up ${i} for ${tag}`));
  }
  return { parent, children };
}

test.describe("Orchestration journeys (real backend)", () => {
  test.describe.configure({ mode: "serial" });

  test("lineage-graph: parent and follow-up children form a tree in the API and the session panel", async ({ page }) => {
    test.setTimeout(120_000);
    const api = page.request;
    const { parent, children } = await parentWithChildren(api, uniqueTag(), 2);

    const graphRes = await api.get(`/api/jobs/${encodeURIComponent(parent.id)}/graph`);
    expect(graphRes.status()).toBe(200);
    const graph = (await graphRes.json()) as GraphResponse;
    expect(graph.rootJobId).toBe(parent.id);
    const root = graph.nodes.find((n) => n.id === parent.id);
    expect(root?.depth).toBe(0);
    expect(root?.childCount).toBe(2);
    for (const child of children) {
      const node = graph.nodes.find((n) => n.id === child.id);
      expect(node?.parentJobId).toBe(parent.id);
      expect(node?.depth).toBe(1);
      expect(graph.edges).toContainEqual(
        expect.objectContaining({ kind: "parent", sourceJobId: parent.id, targetJobId: child.id }),
      );
    }

    // A child's graph resolves to the same root.
    const childGraph = (await (await api.get(`/api/jobs/${encodeURIComponent(children[0].id)}/graph`)).json()) as GraphResponse;
    expect(childGraph.rootJobId).toBe(parent.id);

    await page.goto(`/jobs/${encodeURIComponent(parent.id)}`);
    const parentNav = await openLineage(page, parent.id);
    const parentTree = parentNav.getByRole("list", { name: "Job tree" });
    // The parent is the tree root, so nothing sits above the current job.
    await expect(parentTree.locator(":scope > li > [data-testid='job-graph-node'] [aria-current='page']")).toContainText("(this job)");
    for (const child of children) {
      await expect(parentNav.locator(`a[href="/jobs/${encodeURIComponent(child.id)}"]`)).toBeVisible();
    }

    await parentNav.locator(`a[href="/jobs/${encodeURIComponent(children[0].id)}"]`).click();
    await expect(page).toHaveURL(new RegExp(`/jobs/${children[0].id}$`));
    const childNav = await openLineage(page, children[0].id);
    const childTree = childNav.getByRole("list", { name: "Job tree" });
    await expect(childTree.getByTestId("job-graph-node")).toHaveCount(3, { timeout: 15_000 });
    await expect(childTree.locator(":scope > li > [data-testid='job-graph-node']").locator(`a[href="/jobs/${encodeURIComponent(parent.id)}"]`)).toBeVisible();
    // The child has no children of its own.
    const currentItem = childTree.locator("li:has(> [data-testid='job-graph-node'] [aria-current='page'])");
    await expect(currentItem).toHaveCount(1);
    await expect(currentItem.locator("ul")).toHaveCount(0);
  });

  test("cascade-cancel: preview lists descendants, cancelling the parent cancels them, the panel shows canceled", async ({ page }) => {
    test.setTimeout(120_000);
    const api = page.request;
    const { parent, children } = await parentWithChildren(api, uniqueTag(), 2);

    const previewRes = await api.get(`/api/jobs/${encodeURIComponent(parent.id)}/cancel-preview`);
    expect(previewRes.status()).toBe(200);
    const preview = (await previewRes.json()) as { rootJobId: string; cascade: { id: string }[] };
    expect(preview.rootJobId).toBe(parent.id);
    const cascadeIds = preview.cascade.map((n) => n.id);
    for (const child of children) expect(cascadeIds).toContain(child.id);

    // Preview is read-only: nothing is canceled yet.
    for (const child of children) expect((await getJob(api, BASE, child.id)).state).not.toBe("canceled");

    const cancelRes = await api.post(`/api/jobs/${encodeURIComponent(parent.id)}/cancel`);
    expect(cancelRes.status(), await cancelRes.text()).toBeLessThan(300);
    await waitForState(api, BASE, parent.id, "canceled", 30_000);
    for (const child of children) await waitForState(api, BASE, child.id, "canceled", 30_000);

    await page.goto(`/jobs/${encodeURIComponent(parent.id)}`);
    const nav = await openLineage(page, parent.id);
    for (const child of children) {
      const row = nav.getByTestId("job-graph-node").filter({ has: page.locator(`a[href="/jobs/${encodeURIComponent(child.id)}"]`) });
      await expect(row).toContainText("Canceled");
    }
  });

  test("story-versions: regenerating keeps the prior version and the Story view renders it", async ({ page }) => {
    test.setTimeout(240_000);
    const api = page.request;
    const tag = uniqueTag();
    project = await createRepoAndProject(api, BASE, tag);
    const job = await createJobAndWaitReview(api, BASE, project.repoPath, `Story versions ${tag}`);
    await seedDiffViaResume(api, BASE, job, `story-${tag}.txt`, "story versions\n");

    const storyUrl = `/api/jobs/${encodeURIComponent(job.id)}/story`;
    const versionsUrl = `${storyUrl}/versions`;
    const countVersions = async () => ((await (await api.get(versionsUrl)).json()) as unknown[]).length;

    await expect
      .poll(async () => {
        const body = (await (await api.get(storyUrl)).json()) as { pending: boolean; version: number | null };
        return !body.pending && (body.version ?? 0) >= 1;
      }, { timeout: 120_000, intervals: [2_000] })
      .toBe(true);
    const before = await countVersions();

    const regen = await api.get(`${storyUrl}?regenerate=true`);
    expect(regen.status()).toBe(200);
    expect(((await regen.json()) as { pending: boolean }).pending).toBe(true);
    await expect.poll(countVersions, { timeout: 120_000, intervals: [2_000] }).toBeGreaterThan(before);

    const versions = (await (await api.get(versionsUrl)).json()) as { version: number }[];
    expect(versions.length).toBeGreaterThanOrEqual(2);
    expect(versions[0].version).toBeGreaterThan(versions[versions.length - 1].version);

    await expect
      .poll(async () => ((await (await api.get(storyUrl)).json()) as { pending: boolean }).pending, { timeout: 30_000 })
      .toBe(false);
    const latest = (await (await api.get(storyUrl)).json()) as {
      version: number;
      versionCount: number;
      blocks: { type: string; text: string | null }[];
    };
    expect(latest.version).toBe(versions[0].version);
    expect(latest.versionCount).toBe(versions.length);
    const first = await api.get(`${storyUrl}?version=1`);
    expect(first.status()).toBe(200);
    expect(((await first.json()) as { version: number }).version).toBe(1);
    expect((await api.get(`${storyUrl}?version=9999`)).status()).toBe(404);

    const narrative = latest.blocks.find((b) => b.type === "narrative" && b.text)?.text;
    expect(narrative).toBeTruthy();

    await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
    await page.getByRole("button", { name: "Review", exact: true }).click();
    await page.getByRole("button", { name: "Story", exact: true }).click();
    await expect(page.getByRole("button", { name: /Regenerat/ })).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText(narrative!).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText("No story available yet.")).toHaveCount(0);
  });

  test("review-comments: threads anchor to diff hunks with one reply level and root-only resolve", async ({ page }) => {
    test.setTimeout(150_000);
    const api = page.request;
    const tag = uniqueTag();
    project = await createRepoAndProject(api, BASE, tag);
    const job = await createJobAndWaitReview(api, BASE, project.repoPath, `Review comments ${tag}`);
    const fileName = `review-${tag}.txt`;
    const diff = await seedDiffViaResume(api, BASE, job, fileName, "alpha\nbeta\ngamma\n");
    const file = diff.find((f) => f.path === fileName)!;
    const hunkKey = file.hunks[0].hunkKey;
    expect(hunkKey).toBeTruthy();

    const url = `/api/jobs/${encodeURIComponent(job.id)}/review-comments`;
    const rootRes = await api.post(url, { data: { filePath: fileName, hunkKey, side: "new", line: 2, body: `Root ${tag}` } });
    expect(rootRes.status(), await rootRes.text()).toBe(201);
    const root = (await rootRes.json()) as { id: string; hunkKey: string; outdated: boolean; resolved: boolean };
    expect(root.hunkKey).toBe(hunkKey);
    expect(root.outdated).toBe(false);

    const replyRes = await api.post(url, { data: { parentCommentId: root.id, body: "Reply", author: "agent" } });
    expect(replyRes.status(), await replyRes.text()).toBe(201);
    const reply = (await replyRes.json()) as { id: string; parentCommentId: string; filePath: string; hunkKey: string; line: number };
    expect(reply).toMatchObject({ parentCommentId: root.id, filePath: fileName, hunkKey, line: 2 });

    expect((await api.post(url, { data: { parentCommentId: reply.id, body: "too deep" } })).status()).toBe(409);
    expect((await api.post(url, { data: { filePath: fileName, hunkKey: "not-a-hunk", body: "x" } })).status()).toBe(409);
    expect((await api.post(url, { data: { filePath: "missing-file.txt", body: "x" } })).status()).toBe(409);
    expect((await api.post(url, { data: { body: "no anchor" } })).status()).toBe(422);
    expect((await api.post(url, { data: { parentCommentId: root.id, filePath: fileName, body: "x" } })).status()).toBe(422);

    const listed = (await (await api.get(`${url}?filePath=${encodeURIComponent(fileName)}`)).json()) as { id: string }[];
    expect(listed.map((c) => c.id).sort()).toEqual([root.id, reply.id].sort());

    const resolved = await api.patch(`${url}/${root.id}`, { data: { resolved: true } });
    expect(resolved.status()).toBe(200);
    expect(((await resolved.json()) as { resolved: boolean }).resolved).toBe(true);
    expect((await api.patch(`${url}/${reply.id}`, { data: { resolved: true } })).status()).toBe(409);

    const edited = await api.patch(`${url}/${reply.id}`, { data: { body: "Edited reply" } });
    expect(edited.status()).toBe(200);
    expect(((await edited.json()) as { body: string }).body).toBe("Edited reply");

    expect((await api.delete(`${url}/${reply.id}`)).status()).toBe(204);
    expect((await api.patch(`${url}/${reply.id}`, { data: { body: "gone" } })).status()).toBe(404);

    // review-comments.spec.ts drives the comment UI. Here the anchored hunk must still render.
    await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
    await page.getByRole("button", { name: "Review", exact: true }).click();
    await page.getByRole("button", { name: "Changes", exact: true }).click();
    await page.getByText(fileName).first().click();
    await expect(page.getByText("beta").first()).toBeVisible({ timeout: 15_000 });
  });

  test("chat-launched-job: a job launched from the Chats page carries chatId and is listed by the chat", async ({ page }) => {
    test.setTimeout(120_000);
    const api = page.request;
    const tag = uniqueTag();
    project = await createRepoAndProject(api, BASE, tag);
    const title = `Chat ${tag}`;

    await page.goto("/chats");
    await page.getByPlaceholder("New chat title").fill(title);
    await page.getByLabel("Chat Project").selectOption({ label: project.name });
    await page.getByRole("button", { name: "Start", exact: true }).click();
    await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible({ timeout: 15_000 });

    // The Project stores a normalized path, so match the option by the repo folder name.
    const repoSelect = page.getByLabel("Repository for launched Job");
    const repoName = project.repoPath.split(/[\\/]/).pop()!;
    const repoOption = repoSelect.locator("option", { hasText: repoName });
    await expect(repoOption).toHaveCount(1, { timeout: 15_000 });
    const repoValue = (await repoOption.getAttribute("value"))!;
    const launch = page.getByRole("button", { name: /Launch Job/ });
    // Selecting a chat or loading its task links resets the chosen repository, so reselect until it holds.
    await expect(async () => {
      await repoSelect.selectOption(repoValue);
      await expect(launch).toBeEnabled({ timeout: 1_000 });
      await page.waitForTimeout(500);
      await expect(repoSelect).toHaveValue(repoValue, { timeout: 500 });
    }).toPass({ timeout: 20_000 });
    await launch.click();
    await expect(page.getByText("Job launched from Chat")).toBeVisible({ timeout: 15_000 });
    await expect(page).toHaveURL(/\/jobs\/[^/]+$/, { timeout: 15_000 });
    const jobId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop()!);

    const chats = (await (await api.get("/api/chats")).json()) as { items: { id: string; title: string }[] } | { id: string; title: string }[];
    const chatList = Array.isArray(chats) ? chats : chats.items;
    const chat = chatList.find((c) => c.title === title);
    expect(chat, "chat created through the UI").toBeTruthy();

    const job = await getJob(api, BASE, jobId);
    expect(job.chatId).toBe(chat!.id);
    const chatJobs = await api.get(`/api/chats/${encodeURIComponent(chat!.id)}/jobs`);
    expect(chatJobs.status()).toBe(200);
    expect(((await chatJobs.json()) as { id: string }[]).map((j) => j.id)).toContain(jobId);

    // The job page the UI navigated to renders this job.
    const nav = await openLineage(page, jobId);
    await expect(nav.getByText("This job has no parent or child jobs.")).toBeVisible();
    await waitForState(api, BASE, jobId, "review");
  });

  test("orchestration-events-replay: child_created events are in the snapshot and lineage survives a reload", async ({ page }) => {
    test.setTimeout(120_000);
    const api = page.request;
    const { parent, children } = await parentWithChildren(api, uniqueTag(), 2);

    const snapshot = (await (await api.get(`/api/jobs/${encodeURIComponent(parent.id)}/snapshot`)).json()) as {
      orchestrationEvents?: { kind: string; payload: { child_job_id?: string; origin?: string } }[];
    };
    const created = (snapshot.orchestrationEvents ?? []).filter((e) => e.kind === "job.child_created");
    for (const child of children) {
      expect(created).toContainEqual(
        expect.objectContaining({ payload: expect.objectContaining({ child_job_id: child.id, origin: "follow_up" }) }),
      );
    }

    await page.goto(`/jobs/${encodeURIComponent(parent.id)}`);
    let nav = await openLineage(page, parent.id);
    for (const child of children) await expect(nav.locator(`a[href="/jobs/${encodeURIComponent(child.id)}"]`)).toBeVisible();

    await page.reload();
    nav = await openLineage(page, parent.id);
    for (const child of children) await expect(nav.locator(`a[href="/jobs/${encodeURIComponent(child.id)}"]`)).toBeVisible();
  });

  test("recipe-review-rationale: evidence retained and rationale recorded from the Review panel persist across reload", async ({ page }) => {
    test.setTimeout(150_000);
    const api = page.request;
    const tag = uniqueTag();
    project = await createRepoAndProject(api, BASE, tag);
    const job = await createJobAndWaitReview(api, BASE, project.repoPath, `Review rationale ${tag}`);
    await seedDiffViaResume(api, BASE, job, `rationale-${tag}.txt`, "rationale\n");
    const rationale = `Accepting revision ${tag}`;

    await page.goto(`/jobs/${encodeURIComponent(job.id)}`);
    await page.getByRole("button", { name: "Review", exact: true }).click();
    const panel = page.getByRole("complementary", { name: "Evidence for this decision" });
    await expect(panel).toBeVisible({ timeout: 15_000 });
    await expect(panel.getByText("Legacy Job: no recipe identity is invented.")).toBeVisible({ timeout: 15_000 });

    await panel.getByRole("button", { name: "Retain selected review evidence" }).click();
    await expect(panel.getByRole("status")).toHaveText("Selected code and evidence retained. Rationale has not been recorded.", { timeout: 15_000 });
    await panel.getByLabel("Review rationale").fill(rationale);
    await panel.getByRole("button", { name: "Record review rationale" }).click();
    await expect(panel.getByRole("status")).toContainText("Review rationale recorded as", { timeout: 15_000 });
    const eventId = ((await panel.getByRole("status").textContent()) ?? "").match(/recorded as (\S+)\./)?.[1];
    expect(eventId).toBeTruthy();

    const reviews = (await (await api.get(`/api/jobs/${encodeURIComponent(job.id)}/reviews?after=0&limit=10`)).json()) as {
      items: { eventId: string; rationale: string }[];
    };
    expect(reviews.items).toContainEqual(expect.objectContaining({ eventId, rationale }));

    await page.reload();
    await page.getByRole("button", { name: "Review", exact: true }).click();
    const reloaded = page.getByRole("complementary", { name: "Evidence for this decision" });
    const entry = reloaded.locator("details", { hasText: eventId! });
    await expect(entry).toHaveCount(1, { timeout: 15_000 });
    await entry.locator("summary").click();
    await expect(entry.getByText(rationale)).toBeVisible();
  });
});
