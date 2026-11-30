/**
 * E2E journey: a chat lists the jobs it launched, and each launched job links
 * back to its chat.
 *
 * Runs against the real backend with the fake agent. The chat and its message
 * are created through the HTTP API, then POST /api/chats/{id}/launch-job
 * starts a real job whose chatId points at the chat.
 */
import { test, expect } from "@playwright/test";
import {
  createChat,
  createRepoProject,
  launchChatJob,
  postChatMessage,
  waitForState,
  type RealChat,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

let repo = "";
const jobs: RealJob[] = [];

function jobHref(id: string): string {
  return `a[href="/jobs/${encodeURIComponent(id)}"]`;
}

function chatPath(chat: RealChat): string {
  return `/projects/id/${encodeURIComponent(chat.projectId ?? "")}/chats/${encodeURIComponent(chat.id)}`;
}

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([...jobs].reverse(), [repo]);
});

test("a chat lists the job it launched, and the job links back to the chat", async ({ page }) => {
  const seeded = await createRepoProject("chat-jobs");
  repo = seeded.repo;
  const chat = await createChat(`E2E chat ${seeded.suffix}`, seeded.projectId);
  await postChatMessage(chat.id, `Please add a changelog entry (${seeded.suffix}).`);
  const launched = await launchChatJob(chat.id, repo);
  jobs.push(launched);
  const job = await waitForState(launched.id, ["review"]);
  expect(job.chatId).toBe(chat.id);

  await page.goto(chatPath(chat));
  const launchedList = page.getByRole("region", { name: "Jobs launched from this chat" });
  const jobLink = launchedList.locator(jobHref(job.id));
  await expect(jobLink).toBeVisible({ timeout: 15_000 });
  await expect(launchedList).toContainText("review");

  await jobLink.click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${encodeURIComponent(job.id)}$`));
  const fromChat = page.getByRole("link", { name: `From chat: ${chat.title}` });
  await expect(fromChat).toBeVisible({ timeout: 15_000 });

  await page.getByRole("button", { name: "Session details and peers" }).click();
  const tree = page.getByRole("navigation", { name: "Parent and child jobs" });
  await expect(tree).toContainText("This job has no parent or child jobs.", { timeout: 15_000 });

  await fromChat.click();
  await expect(page).toHaveURL(new RegExp(`${chatPath(chat).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`));
  await expect(page.getByRole("region", { name: "Jobs launched from this chat" }).locator(jobHref(job.id))).toBeVisible({
    timeout: 15_000,
  });
});
