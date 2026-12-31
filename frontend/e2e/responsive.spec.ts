import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const VIEWPORTS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "mobile", width: 390, height: 844 },
] as const;

async function assertNoHorizontalOverflow(page: Page, contextLabel: string) {
  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(
    overflow.scrollWidth,
    `${contextLabel}: scrollWidth (${overflow.scrollWidth}) > clientWidth (${overflow.clientWidth})`
  ).toBeLessThanOrEqual(overflow.clientWidth);
}

test.describe("Responsive layout, sidebar, keyboard focus, and overflow audit", () => {
  test("verifies all 9 screens at desktop (1440x900), tablet (768x1024), and mobile (390x844)", async ({
    page,
  }, testInfo) => {
    const SCREENSHOT_DIR = testInfo.outputPath("screenshots");
    fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

    // 1. Login screen across all 3 viewports + keyboard focus check
    await page.goto("/login");
    await expect(page.getByRole("button", { name: /sign in/i })).toBeVisible();
    await page.keyboard.press("Tab");
    const focusedTag = await page.evaluate(() => document.activeElement?.tagName ?? "");
    expect(["INPUT", "BUTTON", "A"]).toContain(focusedTag);

    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `login-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `01-login-${vp.name}.png`),
        fullPage: true,
      });
    }

    // Authenticate
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByLabel(/email/i).fill("dev@example.com");
    await page.getByLabel(/password/i).fill("Password123!");
    await page.getByRole("button", { name: /sign in/i }).click();
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole("heading", { name: /overview/i })).toBeVisible();

    // Verify mobile sidebar toggle open/close behaviour
    await page.setViewportSize({ width: 390, height: 844 });
    const sidebar = page.getByLabel("Main navigation");
    await expect(sidebar).toBeHidden();
    await page.getByRole("button", { name: /open navigation menu/i }).click();
    await expect(sidebar).toBeVisible();
    await expect(page.getByRole("button", { name: /close navigation menu/i })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(sidebar).toBeHidden();
    await expect(page.getByRole("button", { name: /open navigation menu/i })).toBeFocused();

    // 2. Overview across all 3 viewports
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `overview-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `02-overview-${vp.name}.png`),
        fullPage: true,
      });
    }

    // 3. Integrations empty state (Workspace Beta) across all 3 viewports
    await page.setViewportSize({ width: 1440, height: 900 });
    const wsSelect = page.getByLabel("Workspace selector");
    const betaVal = await wsSelect.locator("option", { hasText: "Workspace Beta" }).getAttribute("value");
    const alphaVal = await wsSelect.locator("option", { hasText: "Workspace Alpha" }).getAttribute("value");
    await wsSelect.selectOption(betaVal!);
    await page.getByRole("link", { name: /^integrations$/i }).click();
    await expect(page.getByText(/no integration cases found/i)).toBeVisible();
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `integrations-empty-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `03-integrations-empty-${vp.name}.png`),
        fullPage: true,
      });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await wsSelect.selectOption(alphaVal!);

    // 5. New Integration form + Guided Constraints Editor across all 3 viewports
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("link", { name: /new integration/i }).click();
    await expect(page).toHaveURL(/\/integrations\/new$/);

    await page.getByLabel(/integration title/i).fill("Responsive Audit Sync");
    await page
      .getByLabel(/goal & integration scope/i)
      .fill("Verify responsive layout, guided constraints, and structured job JSON viewer.");
    await page.getByRole("button", { name: /add constraint/i }).click();
    await page.getByLabel(/constraint 1 key/i).fill("timeout_s");
    await page.getByLabel(/constraint 1 type/i).selectOption("number");
    await page.getByLabel(/constraint 1 value/i).fill("15");

    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `new-integration-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `04-new-integration-${vp.name}.png`),
        fullPage: true,
      });
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("button", { name: /create integration case/i }).click();
    await expect(page).toHaveURL(/\/integrations\/[0-9a-f-]+$/);

    // 6. Integration detail Overview across all 3 viewports
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `detail-overview-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `05-detail-overview-${vp.name}.png`),
        fullPage: true,
      });
    }

    // 7. Workflow tab across all 3 viewports
    await page.setViewportSize({ width: 1440, height: 900 });
    const overview = page.getByRole("tab", { name: "Overview", exact: true });
    await overview.focus();
    await page.keyboard.press("ArrowRight");
    const docs = page.getByRole("tab", { name: "Documentation & Spec" });
    await expect(docs).toBeFocused();
    await expect(page.getByRole("tabpanel", { name: "Documentation & Spec" })).toBeVisible();
    await page.keyboard.press("End");
    await expect(page.getByRole("tab", { name: "Audit", exact: true })).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowLeft");
    await expect(page.getByRole("tab", { name: "Workflow", exact: true })).toBeFocused();
    await page.getByLabel(/transition reason/i).fill("Docs verified");
    await page.getByRole("button", { name: /docs ingested/i }).click();
    await expect(page.getByText(/docs_ingested|docs ingested/i).first()).toBeVisible();
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `workflow-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `06-workflow-${vp.name}.png`),
        fullPage: true,
      });
    }

    // Enqueue dummy job & wait for completion
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("tab", { name: /^jobs$/i }).click();
    await page.getByLabel(/steps/i).fill("2");
    await page.getByRole("button", { name: /run dummy job/i }).click();
    await expect(page.getByText("succeeded")).toBeVisible({ timeout: 20_000 });

    // 4. Integrations populated state across all 3 viewports
    await page.getByRole("link", { name: /^integrations$/i }).click();
    await expect(page.getByText("Responsive Audit Sync")).toBeVisible();
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `integrations-populated-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `07-integrations-populated-${vp.name}.png`),
        fullPage: true,
      });
    }

    // 8. Jobs screen across all 3 viewports
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("link", { name: /^jobs$/i }).click();
    await expect(page.getByText("dummy_noop", { exact: true }).first()).toBeVisible();
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `jobs-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `08-jobs-${vp.name}.png`),
        fullPage: true,
      });
    }

    // 9. Activity / Audit screen across all 3 viewports
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("link", { name: /activity \/ audit/i }).click();
    await expect(page.getByText(/case\.created/i)).toBeVisible();
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertNoHorizontalOverflow(page, `audit-${vp.name}`);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `09-audit-${vp.name}.png`),
        fullPage: true,
      });
    }
  });
});
