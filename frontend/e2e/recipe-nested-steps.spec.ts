/**
 * E2E journey: a recipe step that runs a block shows the block's own steps
 * nested underneath it, so the user can tell which outer step they belong to.
 *
 * Runs against the real backend with the fake agent. A block with one command
 * step is published, then a recipe whose only step runs that block. The run
 * records the block's step with a parentStepInstanceId pointing at the outer
 * step. The command step is refused by the capability grant, so the run ends
 * failed, which is the case where a user most needs to see where a nested
 * step sits.
 */
import { test, expect } from "@playwright/test";
import {
  createRepoProject,
  createRecipeJob,
  getRecipeSteps,
  publishRecipe,
  waitForState,
  type RealJob,
  REAL_BACKEND_TEST_MS,
  cleanupSeeds,
  CLEANUP_TIMEOUT_MS,
} from "./real-api";

test.describe.configure({ mode: "serial", timeout: REAL_BACKEND_TEST_MS });
test.use({ viewport: { width: 1400, height: 900 } });

let repo = "";
const jobs: RealJob[] = [];

test.afterAll(async ({}, testInfo) => {
  testInfo.setTimeout(CLEANUP_TIMEOUT_MS);
  await cleanupSeeds([...jobs].reverse(), [repo]);
});

const routes = { succeeded: { terminal: "succeeded" }, failed: { terminal: "failed" } };

test("a block step lists the block's own steps nested inside it", async ({ page }) => {
  const seeded = await createRepoProject("recipe-nested");
  repo = seeded.repo;
  const blockRevision = await publishRecipe({
    name: `E2E checks block ${seeded.suffix}`,
    kind: "block",
    entrySteps: ["check"],
    steps: [
      {
        id: "check",
        title: "Check git version",
        capabilities: ["shell"],
        routes,
        runner: { kind: "command", argv: ["git", "--version"], timeoutSeconds: 60 },
      },
    ],
  });
  const recipeRevision = await publishRecipe({
    name: `E2E nested recipe ${seeded.suffix}`,
    entrySteps: ["wrap"],
    steps: [
      {
        id: "wrap",
        title: "Run checks block",
        capabilities: ["shell"],
        routes,
        runner: { kind: "block", revisionId: blockRevision },
      },
    ],
  });
  const created = await createRecipeJob(repo, `Nested recipe ${seeded.suffix}`, recipeRevision);
  jobs.push(created);
  await waitForState(created.id, ["failed", "review", "completed"]);
  await expect
    .poll(async () => (await getRecipeSteps(created.id)).map((step) => step.stepPath).sort())
    .toEqual(["wrap", "wrap@1/check"]);

  await page.goto(`/jobs/${encodeURIComponent(created.id)}`);
  const recipe = page.getByRole("region", { name: "Job recipe" });
  await expect(recipe.getByRole("heading", { name: `E2E nested recipe ${seeded.suffix}` })).toBeVisible({
    timeout: 15_000,
  });
  const steps = recipe.getByRole("complementary", { name: "Recipe steps" });
  const outer = steps.getByRole("button", { name: /^Run checks block/ });
  const inner = steps.getByRole("button", { name: /^Check git version/ });
  await expect(outer).toHaveAttribute("data-step-depth", "0");
  await expect(outer).not.toContainText("Inside");
  await expect(inner).toHaveAttribute("data-step-depth", "1");
  await expect(inner).toContainText("Inside Run checks block");
  await expect(inner).toContainText("command / failed");

  await inner.click();
  await expect(inner).toHaveAttribute("aria-current", "step");
  await expect(outer).not.toHaveAttribute("aria-current", "step");
  await outer.click();
  await expect(outer).toHaveAttribute("aria-current", "step");
  await expect(inner).not.toHaveAttribute("aria-current", "step");
});
