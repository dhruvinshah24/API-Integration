import { expect, test } from "@playwright/test";
import path from "node:path";

for (const source of ["zip", "github", "folder"] as const) {
  test(`Analyses a PHP repository supplied by ${source}`, async ({ page }, testInfo) => {
    test.skip(source === "github" && !process.env.E2E_PUBLIC_GITHUB, "Requires public GitHub access");
    test.skip(source === "folder" && !process.env.NORTHSTAR_LARAVEL_DEMO, "Requires the Northstar Laravel demo folder");
    test.setTimeout(150_000);
    await page.goto("/login");
    await page.getByLabel(/email/i).fill("dev@example.com");
    await page.getByLabel(/password/i).fill("Password123!");
    await page.getByRole("button", { name: /sign in/i }).click();
    await page.getByRole("link", { name: /new integration/i }).click();
    await page.getByLabel(/integration title/i).fill(`Repository analysis using ${source}`);
    await page.getByLabel(/goal & integration scope/i).fill("Inspect a PHP repository snapshot.");
    await page.getByRole("button", { name: /create integration case/i }).click();
    await page.getByRole("tab", { name: /php repo/i }).click();

    if (source === "zip") {
      await page.getByLabel("Select PHP repository ZIP archive")
        .setInputFiles(path.resolve("../backend/tests/fixtures/payments/sample-php-app.zip"));
      await page.getByRole("button", { name: "Upload PHP ZIP" }).click();
      await expect(page.getByText("sample-php-app.zip", { exact: true })).toBeVisible();
    } else if (source === "folder") {
      await page.getByRole("button", { name: "Select local folder" }).click();
      const picker = page.getByLabel("Select PHP project folder");
      await expect(picker).toHaveAttribute("webkitdirectory", "");
      await expect(picker).toBeEnabled();
      await picker.setInputFiles(path.join(process.env.NORTHSTAR_LARAVEL_DEMO!, "laravel-app"));
      await expect(page.getByText(/laravel-app · \d+ files ·/)).toBeVisible();
      await page.getByRole("button", { name: "Upload folder", exact: true }).click();
      await expect(page.getByText(/Uploaded folder 'laravel-app'/)).toBeVisible();
      await expect(page.getByRole("row").filter({ hasText: "laravel-app" })).toContainText(/Folder [a-f0-9]{12}/);
    } else {
      await page.getByRole("button", { name: "Use repository link" }).click();
      await page.getByLabel("Public GitHub repository").fill("https://github.com/php-fig/log");
      await page.getByRole("button", { name: "Retrieve repository" }).click();
      const snapshot = page.getByRole("row").filter({ hasText: "php-fig/log" });
      await expect(snapshot).toContainText(/Commit [a-f0-9]{12}/, {timeout: 45000});
    }

    const result = page.waitForResponse(async (response) => {
      if (response.status() !== 200 || !response.url().includes("/capability-map")) return false;
      const data = await response.json();
      return data.map_json?.coverage.analyzed_php_files > 0;
    });
    await page.getByRole("button", { name: "Run PHP AST Analysis" }).click();
    const response = await result;
    const data = await response.json();
    expect(data.map_json.coverage.syntax_error_files).toEqual([]);
    if (source === "zip") {
      expect(data.map_json.external_http_clients[0].http_method).toBe("POST");
    } else if (source === "folder") {
      expect(data.primary_framework).toBe("laravel");
      expect(data.map_json.framework_detection.php_version_constraint).toBe("^8.3");
      expect(data.map_json.routes.length).toBeGreaterThan(0);
      expect(data.map_json.controllers.length).toBeGreaterThan(0);
      expect(data.map_json.external_http_clients.some((call: { client_library: string }) =>
        call.client_library === "laravel_http")).toBe(true);
    } else {
      expect(data.map_json.coverage.limitations.join(" ")).not.toContain("No PHP version constraint");
    }
    await expect(page.getByText("succeeded", { exact: true }).first()).toBeVisible();
    if (source === "folder") {
      await page.getByLabel("Application Code Map summary").scrollIntoViewIfNeeded();
      await page.screenshot({ path: testInfo.outputPath("php-evidence-desktop.png") });
    }
  });
}
