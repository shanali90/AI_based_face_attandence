const { test, expect } = require("@playwright/test");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";

async function signIn(page, username = "e2e-admin") {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
}

test("changing TIME_FORMAT in Settings updates Today and Kiosk clock immediately", async ({ page }) => {
  const consoleErrors = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  await signIn(page);

  // Verify browser-side PresenceTime edge cases (12:00 AM & 12:00 PM)
  const edgeCases = await page.evaluate(() => ({
    midnight12: window.PresenceTime.formatTime("00:00", { format: "12h" }),
    noon12: window.PresenceTime.formatTime("12:00", { format: "12h" }),
    morning12: window.PresenceTime.formatTime("09:04", { format: "12h" }),
    evening12: window.PresenceTime.formatTime("17:30", { format: "12h" }),
    midnight24: window.PresenceTime.formatTime("00:00", { format: "24h" }),
    noon24: window.PresenceTime.formatTime("12:00", { format: "24h" }),
  }));
  expect(edgeCases).toEqual({
    midnight12: "12:00 AM",
    noon12: "12:00 PM",
    morning12: "9:04 AM",
    evening12: "5:30 PM",
    midnight24: "00:00",
    noon24: "12:00",
  });

  // Default 12h on Today and Kiosk
  await expect(page.locator("#updated-label")).toContainText(/\b(AM|PM)\b/);
  await expect(page.locator(".arrival-chart")).toContainText("8:00 AM");
  await expect(page.locator(".arrival-chart")).toContainText("12:00 PM");

  await page.goto("/kiosk?mock=1&state=verified");
  await expect(page.locator("#kiosk-clock-time")).toContainText(/\b(AM|PM)\b/);
  await expect(page.locator("#outcome-primary")).toContainText("9:04 AM");

  // Open Settings and switch TIME_FORMAT to 24h
  await page.goto("/admin/settings");
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  await expect(page.locator("#setting-work-start")).toHaveValue("9:00");
  await expect(page.locator("#setting-work-start-period")).toHaveValue("AM");
  await expect(page.locator("#setting-work-end")).toHaveValue("5:00");
  await expect(page.locator("#setting-work-end-period")).toHaveValue("PM");

  await page.locator("#setting-time-format").selectOption("24h");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Settings saved.")).toBeVisible();
  await expect(page.locator("#setting-work-start")).toHaveValue("09:00");
  await expect(page.locator("#setting-work-end")).toHaveValue("17:00");

  // Verify Today now renders 24-hour times
  await page.getByRole("link", { name: "Today" }).click();
  await expect(page.locator("#updated-label")).not.toContainText(/\b(AM|PM)\b/);
  await expect(page.locator(".arrival-chart")).toContainText("08:00");
  await expect(page.locator(".arrival-chart")).not.toContainText("8:00 AM");

  // Verify Kiosk clock and success screen now render 24-hour times
  await page.goto("/kiosk?mock=1&state=verified");
  await expect(page.locator("#kiosk-clock-time")).not.toContainText(/\b(AM|PM)\b/);
  await expect(page.locator("#outcome-primary")).toContainText("09:04");
  await expect(page.locator("#outcome-primary")).not.toContainText("9:04 AM");

  // Reset Display group back to default (12h) with confirmation so other tests see default 12h
  await page.goto("/admin/settings");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator('[data-reset-group="display"]').click();
  await expect(page.getByText("Display reset to defaults.")).toBeVisible();
  await expect(page.locator("#setting-time-format")).toHaveValue("12h");

  await page.getByRole("link", { name: "Today" }).click();
  await expect(page.locator("#updated-label")).toContainText(/\b(AM|PM)\b/);
  expect(consoleErrors).toEqual([]);
});
