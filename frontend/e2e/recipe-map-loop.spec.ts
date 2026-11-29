/**
 * E2E journey: author map and loop steps in the recipe editor against the
 * real backend, then reload and confirm the saved draft round-trips.
 *
 * No route mocks: every request reaches the running CodePlane server.
 */

import { test, expect, type Page } from "@playwright/test";

const NESTED_STEP = {
  id: "lint_one",
  title: "Lint one file",
  instructions: "",
  runner: { kind: "command", argv: ["true"], timeoutSeconds: 60 },
};

async function addStep(page: Page, title: string) {
  await page.getByRole("button", { name: /Add step \/ insert block/ }).click();
  const name = page.getByLabel("Step name", { exact: true });
  await name.fill(title);
}

test("map and loop steps persist through save and reload", async ({ page, request }) => {
  const recipeName = `E2E map loop ${Date.now()}`;
  await page.goto("/recipes");
  await expect(page.getByRole("heading", { name: "Step definition" })).toBeVisible();
  await page.getByLabel("Recipe name", { exact: true }).fill(recipeName);

  await addStep(page, "Lint each file");
  await page.getByLabel("Runner kind", { exact: true }).selectOption("map");
  await page.getByLabel("Map items", { exact: true }).fill('["src/a.py", "src/b.py"]');
  await page.getByLabel("Map item key field", { exact: true }).fill("path");
  await page.getByLabel("Maximum iterations", { exact: true }).fill("2");
  await page.getByLabel("Nested step template", { exact: true }).fill(JSON.stringify(NESTED_STEP));

  await addStep(page, "Retry until green");
  await page.getByLabel("Runner kind", { exact: true }).selectOption("loop");
  await page.getByLabel("Loop stop output", { exact: true }).fill("passed");
  await page.getByLabel("Loop stop value", { exact: true }).fill("true");
  await page.getByLabel("Maximum iterations", { exact: true }).fill("3");
  await page.getByLabel("Loop body step", { exact: true }).fill(JSON.stringify(NESTED_STEP));

  const save = page.getByRole("button", { name: "Save draft" });
  await expect(save).toBeEnabled();
  await save.click();
  await page.waitForURL(/\/recipes\/[^/]+$/);
  await expect(page.getByText("Draft version 1")).toBeVisible();
  const definitionId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  expect(definitionId).not.toBe("");

  const stored = await request.get(`/api/recipes/${encodeURIComponent(definitionId)}`);
  expect(stored.ok()).toBeTruthy();
  const body = await stored.json();
  const runners = Object.fromEntries(
    (body.definition.steps as { title: string; runner: Record<string, unknown> }[]).map(
      (step) => [step.title, step.runner],
    ),
  );
  expect(runners["Lint each file"]).toMatchObject({
    kind: "map",
    items: ["src/a.py", "src/b.py"],
    itemKey: "path",
    maxIterations: 2,
    step: NESTED_STEP,
  });
  expect(runners["Retry until green"]).toMatchObject({
    kind: "loop",
    until: { output: "passed", equals: true },
    maxIterations: 3,
    body: NESTED_STEP,
  });

  await page.reload();
  await expect(page.getByLabel("Recipe name", { exact: true })).toHaveValue(recipeName);

  await page.getByRole("button", { name: /Lint each file/ }).click();
  await expect(page.getByLabel("Runner kind", { exact: true })).toHaveValue("map");
  expect(JSON.parse(await page.getByLabel("Map items", { exact: true }).inputValue())).toEqual([
    "src/a.py",
    "src/b.py",
  ]);
  await expect(page.getByLabel("Map item key field", { exact: true })).toHaveValue("path");
  await expect(page.getByLabel("Maximum iterations", { exact: true })).toHaveValue("2");
  expect(JSON.parse(await page.getByLabel("Nested step template", { exact: true }).inputValue())).toMatchObject(
    NESTED_STEP,
  );

  await page.getByRole("button", { name: /Retry until green/ }).click();
  await expect(page.getByLabel("Runner kind", { exact: true })).toHaveValue("loop");
  await expect(page.getByLabel("Loop stop output", { exact: true })).toHaveValue("passed");
  expect(JSON.parse(await page.getByLabel("Loop stop value", { exact: true }).inputValue())).toBe(true);
  await expect(page.getByLabel("Maximum iterations", { exact: true })).toHaveValue("3");
  expect(JSON.parse(await page.getByLabel("Loop body step", { exact: true }).inputValue())).toMatchObject(
    NESTED_STEP,
  );
});

test("malformed map items block saving with an inline error", async ({ page }) => {
  await page.goto("/recipes");
  await expect(page.getByRole("heading", { name: "Step definition" })).toBeVisible();
  await addStep(page, "Bad map");
  await page.getByLabel("Runner kind", { exact: true }).selectOption("map");
  await page.getByLabel("Map items", { exact: true }).fill('{"not": "an array"}');
  await expect(page.getByText(/Map items must be a JSON array/).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Save draft" })).toBeDisabled();
});
