import { expect, test, type Page } from "@playwright/test";
import { createHash } from "node:crypto";

const source = "<?php\nuse Illuminate\\Support\\Facades\\Route;\n"
  + "use App\\Http\\Controllers\\OrderController;\n"
  + "Route::middleware('auth:sanctum')->post('/v1/orders', [OrderController::class, 'store']);\n";
const firstChange = "<?php\nfunction delivery_fixture(): int { return 7; }\n";
function patch(before: string, after: string) {
  return { patches: [{
    operation: "modify",
    file_path: "routes/api.php",
    expected_before_sha256: createHash("sha256").update(before).digest("hex"),
    hunks: [{ search_block: before, replace_block: after }],
  }] };
}

async function signIn(page: Page, email: string) {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill(email);
  await page.getByLabel(/password/i).fill("Password123!");
  await page.getByRole("button", { name: /sign in/i }).click();
  await expect(page.getByRole("link", { name: "Integrations", exact: true })).toBeVisible();
}

test("starts, validates, reviews and decides delivery in the browser", async ({ page, browser }, testInfo) => {
  test.skip(process.env.E2E_EXECUTION_FIXTURE !== "1", "Requires the isolated execution fixture");
  test.setTimeout(300_000);
  await signIn(page, "dev@example.com");
  await page.getByRole("link", { name: "Integrations", exact: true }).click();
  await page.getByRole("link", { name: "Execution browser fixture" }).click();
  await page.getByRole("tab", { name: "Execution & Delivery" }).click();

  async function prepareRun() {
    await page.getByRole("button", { name: "Start execution" }).click();
    await expect(page.getByRole("group", { name: "Confirm execution" })).toContainText(/Approval digest [0-9a-f]{64}/);
    const started = page.waitForResponse((response) => response.url().endsWith("/executions")
      && response.request().method() === "POST");
    await page.getByRole("button", { name: "Confirm start" }).click();
    const response = await started;
    expect(response.status(), await response.text()).toBe(201);
    const run = await response.json();
    expect(response.request().postDataJSON().expected_approval_digest).toBe(run.approval_digest);
    await expect(page.getByText("0 of 2 steps validated")).toBeVisible();
    const cards = page.getByRole("list", { name: "Approved execution steps" }).locator(":scope > li");
    for (const [index, change] of [patch(source, firstChange), patch(firstChange, firstChange.replace("7", "8"))].entries()) {
      const card = cards.nth(index);
      await card.getByText("Step files and checks", { exact: true }).click();
      await card.getByLabel(/Structured patch for/).setInputFiles({
        name: "fixture-patch.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(change)),
      });
      await card.getByRole("button", { name: "Apply patch" }).click();
      if (index === 0) {
        await expect(cards.nth(1).getByText("Waiting for head validation")).toBeVisible();
        await expect(cards.nth(1).getByLabel(/Structured patch for/)).toHaveCount(0);
      }
      const validation = page.waitForResponse((receipt) => receipt.url().endsWith("/validate")
        && receipt.request().method() === "POST");
      await card.getByRole("button", { name: "Validate step", exact: true }).click();
      expect((await (await validation).json()).status).toBe("passed");
      await expect(page.getByText(`${index + 1} of 2 steps validated`)).toBeVisible();
    }
    await expect(page.getByText("No offline tests were found.").first()).toBeVisible();
    await page.getByRole("button", { name: "Prepare delivery" }).click();
    await page.getByText("Review unified diff", { exact: true }).click();
    await expect(page.getByLabel("Unified diff")).toContainText("+function delivery_fixture()");
    await page.getByLabel("Implementation step").selectOption("STEP-01");
    await page.getByLabel("Changed file").selectOption("routes/api.php");
    await expect(page.getByLabel("Unified diff")).toContainText("routes/api.php");
    await expect(page.getByRole("button", { name: "Accept delivery" })).toHaveCount(0);
    await page.getByRole("button", { name: "Mark diff reviewed" }).click();
    return run.id as string;
  }

  const rejected = await prepareRun();
  await page.getByText("Delivery artifacts", { exact: true }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Change matrix", exact: true }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe("change-matrix.json");
  expect(await file.failure()).toBeNull();
  await page.getByRole("button", { name: "Reject delivery" }).click();
  await expect(page.getByRole("button", { name: "Confirm rejection" })).toBeDisabled();
  await page.getByLabel("Rejection reason").fill("Record an explicit rejection before a second run.");
  await page.getByRole("button", { name: "Confirm rejection" }).click();
  await expect(page.getByText("Delivery decision recorded: rejected")).toBeVisible();

  const accepted = await prepareRun();
  expect(accepted).not.toBe(rejected);
  await page.getByRole("list", { name: "Approved execution steps" }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("execution-desktop.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    overflows: [...document.querySelectorAll(".execution-tab, .execution-tab .panel")]
      .filter((item) => item.scrollWidth > item.clientWidth + 1).map((item) => item.className),
  }))).toEqual({ width: 390, overflows: [] });
  await page.getByLabel("Unified diff").scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("execution-mobile.png") });
  await page.getByRole("button", { name: "Accept delivery" }).click();
  await page.getByRole("checkbox", { name: /Accept only/ }).check();
  await page.getByRole("button", { name: "Confirm acceptance" }).click();
  await expect(page.getByText("Delivery decision recorded: accepted")).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByText("Delivery decision recorded: accepted").scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("delivery-desktop.png") });
  await page.getByRole("tab", { name: "Workflow", exact: true }).click();
  await expect(page.getByText("Stage 10 of 10")).toBeVisible();

  const viewer = await browser.newContext();
  try {
    const readOnly = await viewer.newPage();
    await signIn(readOnly, "viewer@example.com");
    await readOnly.getByRole("link", { name: "Integrations", exact: true }).click();
    await readOnly.getByRole("link", { name: "Execution browser fixture" }).click();
    await readOnly.getByRole("tab", { name: "Execution & Delivery" }).click();
    await expect(readOnly.getByText("Delivery decision recorded: accepted")).toBeVisible();
    await expect(readOnly.getByText(/Read-only access/)).toBeVisible();
    await expect(readOnly.getByRole("button", { name: /start execution|accept delivery|reject delivery|close run/i })).toHaveCount(0);
    await readOnly.getByText("Review unified diff", { exact: true }).click();
    await expect(readOnly.getByLabel("Unified diff")).toContainText("+function delivery_fixture()");
  } finally {
    await viewer.close();
  }
});
