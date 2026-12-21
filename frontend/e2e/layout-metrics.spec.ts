/**
 * Layout guards for the Project and Chats surfaces.
 *
 * These assert the measurable layout properties that regressed before: page
 * overflow, a single page heading, content aligned with its header, a chat
 * pane that fills the viewport with the composer reachable, a usable phone
 * layout and consistent control sizing. All API traffic is mocked and any
 * non-GET request is aborted, so the spec never writes to the server.
 */
import { test, expect, type Page } from "@playwright/test";
import { NOW, makeJob, setupBaseMocks } from "./helpers";

const PROJECT = {
  id: "layout-project",
  name: "Layout Project",
  repoPaths: ["/tmp/layout-repo"],
  createdAt: NOW,
  updatedAt: NOW,
};
const CHAT = {
  id: "layout-chat",
  projectId: PROJECT.id,
  title: "Layout conversation",
  createdAt: NOW,
  lastMessageAt: NOW,
};
const MESSAGES = Array.from({ length: 50 }, (_, index) => ({
  id: `message-${index}`,
  chatId: CHAT.id,
  role: index % 2 === 0 ? "user" : "assistant",
  content: index % 2 === 0
    ? `Question ${index} about the queue?`
    : `${index === 1 ? "# Summary\n\n" : ""}Answer ${index}: use **the queue** and \`retry()\`.`,
  createdAt: NOW,
}));
// Enough launched jobs to wrap across several rows, which must not squeeze the transcript.
const LAUNCHED_JOBS = Array.from({ length: 24 }, (_, index) => makeJob({
  id: `layout-job-${index}`,
  title: `Launched job number ${index} with a long title`,
  chatId: CHAT.id,
}));

const VIEWPORTS = [
  { name: "desktop-1920", width: 1920, height: 1080 },
  { name: "laptop-1280", width: 1280, height: 800 },
  { name: "phone-390", width: 390, height: 844 },
] as const;

async function mockChatApi(page: Page) {
  await page.route("**/api/**", async (route) => {
    if (route.request().method() !== "GET") return route.abort();
    return route.fallback();
  });
  await setupBaseMocks(page);
  await page.route("**/api/settings/projects", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({ json: { items: [PROJECT] } });
  });
  await page.route(`**/api/settings/projects/${PROJECT.id}`, async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({ json: PROJECT });
  });
  await page.route(`**/api/settings/projects/${PROJECT.id}/task-links`, async (route) => {
    await route.fulfill({ json: { items: [] } });
  });
  await page.route("**/api/chats?*", async (route) => {
    await route.fulfill({ json: { items: [CHAT] } });
  });
  await page.route("**/api/chats", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({ json: { items: [CHAT] } });
  });
  await page.route(`**/api/chats/${CHAT.id}/messages`, async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({ json: MESSAGES });
  });
  await page.route(`**/api/chats/${CHAT.id}/jobs`, async (route) => {
    await route.fulfill({ json: LAUNCHED_JOBS });
  });
}

async function expectSharedLayout(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow, "page must not scroll horizontally").toBeLessThanOrEqual(0);
  await expect(page.locator("h1:visible")).toHaveCount(1);
}

async function expectComposerUsable(page: Page, viewportHeight: number) {
  const conversation = page.getByRole("region", { name: "Conversation" });
  await expect(conversation).toBeVisible();
  await expect(conversation.getByText("Answer 49:", { exact: false })).toBeInViewport();

  const composer = page.getByLabel("Message", { exact: true });
  const box = await composer.boundingBox();
  expect(box, "composer must render").not.toBeNull();
  expect(box!.y + box!.height, "composer must be inside the viewport").toBeLessThanOrEqual(viewportHeight);

  const text = await conversation.innerText();
  expect(text, "assistant markdown must render, not leak markers").not.toContain("**");
  await expect(conversation.locator("strong", { hasText: "the queue" }).first()).toBeVisible();
}

for (const viewport of VIEWPORTS) {
  test.describe(`chat layout at ${viewport.name}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });
    const desktop = viewport.width >= 768;

    test("Project chat fills the pane and keeps the composer reachable", async ({ page }) => {
      await mockChatApi(page);
      await page.goto(`/projects/id/${PROJECT.id}/chats/${CHAT.id}`, { waitUntil: "load" });
      await expect(page.getByRole("heading", { level: 1, name: PROJECT.name })).toBeVisible();
      await expect(page.getByRole("heading", { level: 2, name: CHAT.title })).toBeVisible();

      await expectSharedLayout(page);
      await expectComposerUsable(page, viewport.height);

      const heading = await page.getByRole("heading", { level: 1, name: PROJECT.name }).boundingBox();
      const conversation = await page.getByRole("region", { name: "Conversation" }).boundingBox();
      if (desktop) {
        const list = await page.getByRole("complementary", { name: "Chat list" }).boundingBox();
        expect(Math.abs(list!.x - heading!.x), "chat list must align with the Project heading").toBeLessThanOrEqual(2);
        expect(conversation!.height, "chat pane must fill most of the viewport").toBeGreaterThanOrEqual(viewport.height * 0.6);
      } else {
        await expect(page.getByRole("complementary", { name: "Chat list" })).toBeHidden();
        await expect(page.getByRole("link", { name: "All chats" })).toBeVisible();
        expect(Math.abs(conversation!.x - heading!.x), "conversation must align with the Project heading").toBeLessThanOrEqual(2);
      }

      const sizes = await page.evaluate(() => {
        const select = document.querySelector('[aria-label="Repository for launched Job"]');
        const composer = document.querySelector('[aria-label="Message"]');
        return [select, composer].map((element) => (element ? getComputedStyle(element).fontSize : null));
      });
      expect(sizes[0], "launch repository select must render").not.toBeNull();
      expect(sizes[0], "select and composer text must match").toBe(sizes[1]);
    });

    test("global Chats page keeps one heading and a reachable composer", async ({ page }) => {
      await mockChatApi(page);
      await page.goto(`/chats/${CHAT.id}`, { waitUntil: "load" });
      await expect(page.getByRole("heading", { level: 2, name: CHAT.title })).toBeVisible();

      await expectSharedLayout(page);
      await expect(page.getByRole("heading", { level: 1, name: "Chats" })).toBeVisible();
      await expectComposerUsable(page, viewport.height);

      if (desktop) {
        const conversation = await page.getByRole("region", { name: "Conversation" }).boundingBox();
        expect(conversation!.height, "chat pane must fill most of the viewport").toBeGreaterThanOrEqual(viewport.height * 0.6);
        const sizes = await page.evaluate(() => {
          const select = document.querySelector('[aria-label="Chat Project"]');
          const input = document.querySelector('input[placeholder="New chat title"]');
          return [select, input].map((element) => (element ? getComputedStyle(element).fontSize : null));
        });
        expect(sizes[0], "Chat Project select must render").not.toBeNull();
        expect(sizes[0], "select and input text must match").toBe(sizes[1]);
      }
    });
  });
}

test.describe("chat on a phone with an unknown chat id", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("falls back to the chat list instead of an empty pane", async ({ page }) => {
    await mockChatApi(page);
    await page.goto(`/projects/id/${PROJECT.id}/chats/missing-chat`, { waitUntil: "load" });
    const list = page.getByRole("complementary", { name: "Chat list" });
    await expect(list).toBeVisible();
    await expect(list.getByRole("link", { name: new RegExp(CHAT.title) })).toBeVisible();
    await expect(page.getByRole("region", { name: "Conversation" })).toBeHidden();
  });
});

const SHORT_VIEWPORTS = [
  { name: "phone-landscape-667x375", width: 667, height: 375 },
  { name: "short-laptop-1280x600", width: 1280, height: 600 },
] as const;

for (const viewport of SHORT_VIEWPORTS) {
  test.describe(`chat on a short screen ${viewport.name}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    for (const route of [
      { name: "Project chat", path: `/projects/id/${PROJECT.id}/chats/${CHAT.id}` },
      { name: "global chat", path: `/chats/${CHAT.id}` },
    ]) {
      test(`${route.name} keeps a usable message area and a reachable composer`, async ({ page }) => {
        await mockChatApi(page);
        await page.goto(route.path, { waitUntil: "load" });
        await expect(page.getByRole("heading", { level: 2, name: CHAT.title })).toBeVisible();

        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        expect(overflow, "page must not scroll horizontally").toBeLessThanOrEqual(0);

        const messages = await page.getByTestId("chat-messages").boundingBox();
        expect(messages, "message area must render").not.toBeNull();
        expect(messages!.height, "message area must not collapse").toBeGreaterThanOrEqual(120);

        const composer = page.getByLabel("Message", { exact: true });
        await composer.scrollIntoViewIfNeeded();
        await expect(composer).toBeInViewport();
        await composer.fill("hello");
        await expect(composer).toHaveValue("hello");
      });
    }
  });
}
