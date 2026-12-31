import { expect, test, type Page } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

async function createCase(page: Page, title: string) {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("dev@example.com");
  await page.getByLabel(/password/i).fill("Password123!");
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.getByRole("link", { name: /new integration/i }).click();
  await page.getByLabel(/integration title/i).fill(title);
  await page.getByLabel(/goal & integration scope/i).fill("Connect a PHP application to a provider API.");
  await page.getByRole("button", { name: /create integration case/i }).click();
  await page.getByRole("tab", { name: /documentation/i }).click();
}

for (const source of ["zip", "github"] as const) {
  test(`Payments analysis and investigation blocker using ${source}`, async ({ page }, testInfo) => {
    test.skip(source === "github" && !process.env.E2E_PUBLIC_GITHUB, "Requires public GitHub access");
    test.setTimeout(180_000);
    const fixture = path.resolve("../backend/tests/fixtures/payments");
    await createCase(page, `Payments review · ${source}`);
    await page.getByLabel("Select documentation files").setInputFiles(path.join(fixture, "payments-api.yaml"));
    await page.getByRole("button", { name: /upload selected documentation/i }).click();
    await page.getByRole("button", { name: /run documentation analysis/i }).click();
    await page.getByRole("tab", { name: /php repo/i }).click();
    if (source === "zip") {
      await page.getByLabel("Select PHP repository ZIP archive").setInputFiles(path.join(fixture, "sample-php-app.zip"));
      await page.getByRole("button", { name: "Upload PHP ZIP" }).click();
    } else {
      await page.getByRole("button", { name: "Use repository link" }).click();
      await page.getByLabel("Public GitHub repository").fill("https://github.com/php-fig/log");
      await page.getByRole("button", { name: "Retrieve repository" }).click();
    }
    const analysed = page.waitForResponse(
      response => response.url().endsWith("/capability-map") && response.status() === 200,
      { timeout: 120_000 },
    );
    await page.getByRole("button", { name: /run php ast analysis/i }).click();
    await analysed;
    await page.getByRole("tab", { name: "Gap Analysis" }).click();
    await page.getByRole("button", { name: "Run Gap Analysis" }).click();
    const gapDownload = page.getByRole("button", { name: "Download Gap Analysis Report" });
    await expect(gapDownload).toBeVisible({timeout:45000});
    if (source === "zip") {
      await expect(page.getByLabel("Key findings in this view")).toContainText("Idempotency-Key");
      const operations = page.getByLabel("Documented operation");
      await operations.selectOption("POST /payments");
      await expect(page.getByRole("heading", { name: /Support API endpoint GET \/payments/i })).toHaveCount(0);
      const payment = page.getByRole("article").filter({
        has: page.getByRole("heading", { name: /Support API endpoint POST \/payments/i }),
      });
      await expect(payment.getByText(/PHP Code Evidence/)).toBeHidden();
      await payment.getByText("Why did we identify this?").click();
      await expect(payment.locator(".gap-evidence-grid").getByText(/PaymentClient\.php:/))
        .toBeVisible();
      const outbound = payment.locator(".outbound-evidence");
      await outbound.getByText(/Outbound call evidence/).click();
      await expect(outbound.getByText(/Runtime behavior is unverified/)).toBeVisible();
      await expect(outbound.getByText(/PaymentClient\.php:/)).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("gap-operation-desktop.png") });
      await page.getByRole("button", { name: "Clear Filters" }).click();
      await expect(operations).toHaveValue("");
    }
    const gap = page.waitForEvent("download");
    await gapDownload.click();
    const gapFile = await gap;
    expect(gapFile.suggestedFilename()).toBe("gap-analysis-v1.docx");
    await gapFile.saveAs(testInfo.outputPath(gapFile.suggestedFilename()));
    await page.setViewportSize({width:390,height:844});
    await expect(gapDownload).toBeVisible();
    expect(await page.evaluate(() => {
      const overflows = [...document.querySelectorAll(".planning-review, .planning-review .panel")]
        .filter((el) => el.scrollWidth > el.clientWidth + 1)
        .map((el) => el.className);
      return { width: document.documentElement.scrollWidth, overflows };
    })).toEqual({ width: 390, overflows: [] });
    await page.screenshot({path:testInfo.outputPath("gap-mobile.png")});
    await page.setViewportSize({width:1280,height:900});
    await page.getByRole("tab", { name: "Plan Review" }).click();
    await page.getByRole("button", {name:"Generate Integration Plan"}).click();
    await expect(page.getByText(/Pinned evidence requires human investigation before implementation\./))
      .toBeVisible({timeout:45000});
    await expect(page.getByRole("button", {name:"Download Implementation Plan"})).toHaveCount(0);
    await expect(page.getByRole("button", {name:"Submit for Review"})).toHaveCount(0);
  });
}

test("downloads a saved grounded plan and opens its approval review", async ({ page }, testInfo) => {
    test.setTimeout(180_000);
    const project = testInfo.outputPath("demopay");
    await mkdir(project, { recursive: true });
    await writeFile(path.join(project, "Client.php"), String.raw`<?php
final class DemoPayClient {
    public function send(string $customerId) {
        return \Illuminate\Support\Facades\Http::post(
            'https://api.demopay.test/v1/orders',
            ['customer_id' => $customerId]
        );
    }
}
`);
    await createCase(page, "Grounded DemoPay plan");
    const contract = {
        openapi: "3.0.3",
        info: {title: "DemoPay", version: "1.0.0"},
        servers: [{url: "https://api.demopay.test"}],
        components: {securitySchemes: {BearerAuth: {type: "http", scheme: "bearer"}}},
        paths: {"/v1/orders": {post: {
            operationId: "createOrder",
            security: [{BearerAuth: []}],
            responses: {"201": {description: "Created"}},
        }}},
    };
    await page.getByLabel("Select documentation files").setInputFiles({
        name: "demopay.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(contract)),
    });
    await page.getByRole("button", { name: /upload selected documentation/i }).click();
    await page.getByRole("button", { name: /run documentation analysis/i }).click();
    await page.getByRole("tab", { name: /php repo/i }).click();
    await page.getByRole("button", { name: "Select local folder" }).click();
    await page.getByLabel("Select PHP project folder").setInputFiles(project);
    await page.getByRole("button", { name: "Upload folder", exact: true }).click();
    const analysed = page.waitForResponse(
        response => response.url().endsWith("/capability-map") && response.status() === 200,
        { timeout: 120_000 },
    );
    await page.getByRole("button", { name: "Run PHP AST Analysis" }).click();
    await analysed;
    await page.getByRole("tab", { name: "Gap Analysis" }).click();
    await page.getByRole("button", { name: "Run Gap Analysis" }).click();
    await expect(page.getByRole("button", { name: "Download Gap Analysis Report" }))
        .toBeVisible({ timeout: 45_000 });
    await page.getByRole("tab", { name: "Plan Review" }).click();
    await page.getByRole("button", {name:"Generate Integration Plan"}).click();
    const planDownload = page.getByRole("button", {name:"Download Implementation Plan"});
    await expect(planDownload).toBeVisible({timeout:45000});
    const pending = page.waitForEvent("download");
    await planDownload.click();
    const file = await pending;
    expect(file.suggestedFilename()).toBe("implementation-plan-v1.docx");
    await file.saveAs(testInfo.outputPath(file.suggestedFilename()));
    await page.getByRole("heading", { name: "Implementation steps" }).scrollIntoViewIfNeeded();
    const firstStep = page.getByRole("article", { name: /^Plan step/ }).first();
    const verifiedScope = firstStep.getByRole("list", { name: "Verified symbol scope and behavior checks" });
    await expect(verifiedScope).toBeHidden();
    await firstStep.getByText(/file scope and behavior checks/).click();
    await expect(verifiedScope).toContainText("DemoPayClient::send");
    await page.setViewportSize({width:390,height:844});
    const overflowing = await page.evaluate(() => [...document.querySelectorAll(".planning-review *")]
      .filter((el) => el.getBoundingClientRect().right > window.innerWidth + 1)
      .map((el) => el.className || el.tagName));
    expect(overflowing).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    await firstStep.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath("roadmap.png")});
    await page.getByRole("link", {name: "Review and approval"}).click();
    await expect(page.getByRole("button", {name: "Submit for Review"})).toBeVisible();
    await expect(page.getByText("Requires separate authorization")).toBeVisible();
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("button", { name: "Submit for Review" }).click();
    await page.getByRole("button", { name: "Confirm Submit Plan v1" }).click();
    await page.getByRole("button", { name: "Approve Plan" }).click();
    await page.getByRole("button", { name: "Confirm approved" }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath("approval-desktop.png") });
    await page.getByRole("button", { name: "Confirm approved" }).click();
    await expect(page.getByText('Recorded "approved" decision for Plan v1.')).toBeVisible();
});
