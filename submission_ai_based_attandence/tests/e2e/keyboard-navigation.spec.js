const { test, expect } = require("@playwright/test");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";

test("keyboard-only sign-in and desktop/mobile navigation", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/admin/login");

  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveText("Skip to sign in");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.type("e2e-admin");
  await page.keyboard.press("Tab");
  await page.keyboard.type(password);
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/admin\/today$/);

  for (let index = 0; index < 4; index += 1) {
    await page.keyboard.press("Tab");
  }
  await expect(page.locator(":focus")).toHaveText("Attendance");
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/admin\/attendance$/);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  for (let index = 0; index < 3; index += 1) {
    await page.keyboard.press("Tab");
  }
  await expect(page.locator(":focus")).toHaveAttribute("aria-controls", "admin-sidebar");
  await page.keyboard.press("Enter");
  await expect(page.locator("#nav-toggle")).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveText("Today");
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/admin\/today$/);
});
