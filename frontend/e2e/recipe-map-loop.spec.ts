/**
 * E2E journey: author map and loop steps in the recipe editor against the
 * real backend, then reload and confirm the saved draft round-trips.
 *
 * No route mocks: every request reaches the running CodePlane server.
 */

import { test, expect, type Page } from "@playwright/test";
import {
  cancelJob,
  createRepoProject,
  createRecipeJob,
  getRecipeSteps,
  publishRecipe,
  removeRepo,
  waitForState,
  type RealJob,
  REAL_BACKEND_TEST_MS,
} from "./real-api";

test.describe.configure({ timeout: REAL_BACKEND_TEST_MS });

const repos: string[] = [];
const jobs: RealJob[] = [];

test.afterAll(async () => {
  for (const job of [...jobs].reverse()) await cancelJob(job.id).catch(() => undefined);
  for (const repo of repos) removeRepo(repo);
});

const routes = { succeeded: { terminal: "succeeded" }, failed: { terminal: "failed" } };

function agentTemplate(id: string, title: string, inputs: Record<string, unknown>) {
  return {
    id,
    title,
    instructions: "Review the bound value and reply with a short note.",
    capabilities: ["read"],
    inputs,
    outputs: { result: { type: "string" } },
    routes,
    runner: { kind: "agent" },
  };
}

function fact(page: Page, label: string) {
  return page.locator(`dt:text-is("${label}") + dd`);
}

async function openOutput(page: Page) {
  await page.getByRole("navigation", { name: "Step inspector views" }).getByRole("button", { name: "Output" }).click();
}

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
  await page.goto("/workflows/new");
  await expect(page.getByRole("heading", { name: "Step definition" })).toBeVisible();
  await page.getByLabel("Workflow name", { exact: true }).fill(recipeName);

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
  await page.waitForURL(/\/workflows\/[^/]+$/);
  await expect(page.getByText("Saved (v1)")).toBeVisible();
  const definitionId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  expect(definitionId).not.toBe("");

  const stored = await request.get(`/api/workflows/${encodeURIComponent(definitionId)}`);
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
  await expect(page.getByLabel("Workflow name", { exact: true })).toHaveValue(recipeName);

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
  await page.goto("/workflows/new");
  await expect(page.getByRole("heading", { name: "Step definition" })).toBeVisible();
  await addStep(page, "Bad map");
  await page.getByLabel("Runner kind", { exact: true }).selectOption("map");
  await page.getByLabel("Map items", { exact: true }).fill('{"not": "an array"}');
  await expect(page.getByText(/Map items must be a JSON array/).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Save draft" })).toBeDisabled();
});

test("a map step runs each item as a nested iteration", async ({ page }) => {
  const seeded = await createRepoProject("recipe-map");
  repos.push(seeded.repo);
  const recipeName = `E2E map run ${seeded.suffix}`;
  const revision = await publishRecipe({
    name: recipeName,
    entrySteps: ["fan"],
    steps: [
      {
        id: "fan",
        title: "Review each item",
        capabilities: ["read"],
        outputs: { result: { type: "array" } },
        routes,
        runner: {
          kind: "map",
          items: ["alpha", "beta"],
          maxIterations: 2,
          step: agentTemplate("review_one", "Review one item", {
            item: { type: "string", binding: { source: "parameter", parameter: "item" } },
            position: { type: "integer", binding: { source: "parameter", parameter: "index" } },
          }),
        },
      },
    ],
  });
  const created = await createRecipeJob(seeded.repo, `Map run ${seeded.suffix}`, revision);
  jobs.push(created);
  await expect
    .poll(async () => (await getRecipeSteps(created.id)).map((step) => `${step.stepPath}:${step.state}`).sort(), {
      timeout: 120_000,
    })
    .toEqual(["fan:succeeded", "fan@1#0:succeeded", "fan@1#1:succeeded"]);

  await page.goto(`/jobs/${encodeURIComponent(created.id)}`);
  const recipe = page.getByRole("region", { name: "Job recipe" });
  await expect(recipe.getByRole("heading", { name: recipeName })).toBeVisible({ timeout: 15_000 });
  const steps = recipe.getByRole("complementary", { name: "Recipe steps" });
  const outer = steps.getByRole("button", { name: /^Review each item/ });
  const iterations = steps.getByRole("button", { name: /^Review one item/ });
  await expect(outer).toHaveAttribute("data-step-depth", "0");
  await expect(iterations).toHaveCount(2);
  for (const [index, label] of ["Iteration 1", "Iteration 2"].entries()) {
    const iteration = iterations.nth(index);
    await expect(iteration).toHaveAttribute("data-step-depth", "1");
    await expect(iteration.getByTestId("step-iteration")).toHaveText(label);
    await expect(iteration).toContainText("Inside Review each item");
  }

  await outer.click();
  await expect(outer).toHaveAttribute("aria-current", "step");
  await expect(fact(page, "Items")).toHaveText("2 literal items");
  await expect(fact(page, "Iteration label field")).toHaveText("Item position");
  await expect(fact(page, "Nested step")).toHaveText("Review one item");
  await expect(fact(page, "Iteration limit")).toHaveText("2");
  await openOutput(page);
  await expect(fact(page, "Iterations run")).toHaveText("2");
});

test("a loop that never meets its stop condition fails after its iteration limit", async ({ page }) => {
  const seeded = await createRepoProject("recipe-loop");
  repos.push(seeded.repo);
  const recipeName = `E2E loop run ${seeded.suffix}`;
  const revision = await publishRecipe({
    name: recipeName,
    entrySteps: ["again"],
    steps: [
      {
        id: "again",
        title: "Repeat until done",
        capabilities: ["read"],
        outputs: { result: { type: "string" } },
        routes,
        runner: {
          kind: "loop",
          until: { output: "result", equals: "never produced" },
          maxIterations: 2,
          body: agentTemplate("attempt_once", "Attempt once", {
            round: { type: "integer", binding: { source: "parameter", parameter: "index" } },
          }),
        },
      },
    ],
  });
  const created = await createRecipeJob(seeded.repo, `Loop run ${seeded.suffix}`, revision);
  jobs.push(created);
  await waitForState(created.id, ["failed", "review", "completed"]);
  await expect
    .poll(async () => (await getRecipeSteps(created.id)).map((step) => `${step.stepPath}:${step.state}`).sort(), {
      timeout: 60_000,
    })
    .toEqual(["again:failed", "again@1#0:succeeded", "again@1#1:succeeded"]);

  await page.goto(`/jobs/${encodeURIComponent(created.id)}`);
  const recipe = page.getByRole("region", { name: "Job recipe" });
  await expect(recipe.getByRole("heading", { name: recipeName })).toBeVisible({ timeout: 15_000 });
  const steps = recipe.getByRole("complementary", { name: "Recipe steps" });
  const outer = steps.getByRole("button", { name: /^Repeat until done/ });
  const rounds = steps.getByRole("button", { name: /^Attempt once/ });
  await expect(outer).toContainText("loop / failed");
  await expect(rounds).toHaveCount(2);
  await expect(rounds.nth(1).getByTestId("step-iteration")).toHaveText("Iteration 2");
  await expect(rounds.nth(1)).toHaveAttribute("data-step-depth", "1");

  await outer.click();
  await expect(fact(page, "Stops when")).toHaveText('result equals "never produced"');
  await expect(page.getByText(/Loop reached maxIterations 2 without until condition/).first()).toBeVisible();
  await openOutput(page);
  await expect(fact(page, "Iterations run")).toHaveText("2");
});