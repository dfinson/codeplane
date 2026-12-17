/**
 * E2E test: Shared Job View route remains disabled.
 *
 * The app currently keeps /shared/:token commented out, so navigating there
 * falls through to the not-found page instead of a shared-view shell.
 */

import { test, expect } from "@playwright/test";

const SHARE_TOKEN = "abc-share-token-123";

test("shared job view route stays disabled", async ({ page }) => {
  await page.goto(`/shared/${SHARE_TOKEN}`);

  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await expect(page.getByText("Shared Test Job")).toHaveCount(0);
  await expect(page.getByText("Share link unavailable")).toHaveCount(0);
});