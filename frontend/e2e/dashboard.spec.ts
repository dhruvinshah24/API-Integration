import { expect, test } from "@playwright/test";

test.describe("Integration Automation Platform Dashboard E2E", () => {
  test("full authenticated workflow: login, workspaces, create case, transition, dummy job polling, audit, logout", async ({
    page,
  }) => {
    // 1. Unauthenticated route redirects to /login
    await page.goto("/integrations");
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("button", { name: /sign in/i })).toBeVisible();

    // 2. Login with seeded user and verify in-memory session (no localStorage token)
    await page.getByLabel(/email/i).fill("dev@example.com");
    await page.getByLabel(/password/i).fill("Password123!");
    await page.getByRole("button", { name: /sign in/i }).click();

    await expect(page).toHaveURL(/\/integrations$/);
    await expect(page.getByText("API Health")).toBeVisible();

    await page.getByRole("link", { name: /^overview$/i }).click();
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole("heading", { name: /overview/i })).toBeVisible();

    const localStorageKeys = await page.evaluate(() => Object.keys(window.localStorage));
    expect(localStorageKeys).toHaveLength(0);

    // 3. Create an integration case in Workspace Alpha
    await page.getByRole("link", { name: /^integrations$/i }).click();
    await expect(page).toHaveURL(/\/integrations$/);

    await page.getByRole("link", { name: /new integration/i }).click();
    await expect(page).toHaveURL(/\/integrations\/new$/);

    await page.getByLabel(/integration title/i).fill("Stripe E2E Sync");
    await page.getByLabel(/goal & integration scope/i).fill("Sync Stripe invoices end-to-end.");
    await page.getByRole("button", { name: /create integration case/i }).click();

    await expect(page).toHaveURL(/\/integrations\/[0-9a-f-]+$/);
    await expect(page.getByRole("heading", { name: "Stripe E2E Sync" })).toBeVisible();

    // 4. Switch workspace to Workspace Beta (viewer role, isolated cases) and back
    const workspaceSelect = page.getByLabel("Workspace selector");
    const betaOption = workspaceSelect.locator("option", { hasText: "Workspace Beta" });
    const betaValue = await betaOption.getAttribute("value");
    expect(betaValue).toBeTruthy();

    await workspaceSelect.selectOption(betaValue!);
    await page.getByRole("link", { name: /^integrations$/i }).click();
    await expect(page.getByText("Stripe E2E Sync")).toHaveCount(0);
    await expect(page.getByRole("link", { name: /new integration/i })).toHaveCount(0);

    const alphaOption = workspaceSelect.locator("option", { hasText: "Workspace Alpha" });
    const alphaValue = await alphaOption.getAttribute("value");
    expect(alphaValue).toBeTruthy();

    await workspaceSelect.selectOption(alphaValue!);
    await expect(page.getByText("Stripe E2E Sync")).toBeVisible();

    // 5. Open case detail and execute workflow transition
    await page.getByRole("link", { name: "Stripe E2E Sync" }).click();
    await page.getByRole("tab", { name: /^workflow$/i }).click();
    await page.getByLabel(/transition reason/i).fill("OpenAPI spec uploaded");
    await page.getByRole("button", { name: /docs ingested/i }).click();
    await expect(page.getByText(/docs_ingested|docs ingested/i).first()).toBeVisible();

    // 6. Enqueue a dummy job and observe real worker polling completion
    await page.getByRole("tab", { name: /^jobs$/i }).click();
    await page.getByLabel(/steps/i).fill("2");
    await page.getByRole("button", { name: /run dummy job/i }).click();

    await expect(page.getByText("succeeded")).toBeVisible({ timeout: 20_000 });

    // 7. Verify immutable audit trail in Case Audit tab and global Audit page
    await page.getByRole("tab", { name: /^audit$/i }).click();
    await expect(page.getByText(/case\.created|integration_case\.created/i)).toBeVisible();
    await expect(page.getByText(/state_transitioned|transitioned/i)).toBeVisible();

    await page.getByRole("link", { name: /activity \/ audit/i }).click();
    await expect(page).toHaveURL(/\/audit$/);
    await expect(page.getByText(/case\.created|integration_case\.created/i)).toBeVisible();

    // 8. Logout clears session and blocks protected routes
    await page.getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/login$/);
    await page.goto("/integrations");
    await expect(page).toHaveURL(/\/login$/);
  });
});
