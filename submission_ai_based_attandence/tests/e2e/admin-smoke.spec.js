const { test, expect } = require("@playwright/test");

const username = "e2e-admin";
const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";

test("admin login, attendance filters, manual record, and audit history", async ({ page }) => {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Arrivals", exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Attendance" }).click();
  await expect(page.getByRole("heading", { name: "Attendance", exact: true })).toBeVisible();
  await page.getByLabel("Search").fill("DEMO-001");
  await page.getByLabel("Source").selectOption("manual");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page).toHaveURL(/q=DEMO-001/);
  await expect(page).toHaveURL(/source=manual/);

  await page.getByRole("button", { name: "Add manual record" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Add manual attendance" })).toBeVisible();
  await dialog.getByLabel("Find a person").fill("DEMO-001");
  const person = dialog.locator("#manual-user");
  await expect(person.locator("option")).toHaveCount(2);
  await person.selectOption({ index: 1 });
  await dialog.locator("#manual-status").selectOption("present");
  await dialog.locator("#manual-check-in").fill("09:00");
  await dialog.locator("#manual-reason").fill("Approved supervisor correction.");
  await dialog.getByLabel("I reviewed these details and confirm this manual record.").check();

  const saveResponse = page.waitForResponse((response) =>
    response.url().endsWith("/api/attendance/manual") && response.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Confirm and save" }).click();
  expect((await saveResponse).status()).toBeLessThan(300);
  await expect(page.getByText("Manual attendance record added.")).toBeVisible();
  await expect(page.getByRole("cell", { name: "DEMO-001" })).toBeVisible();

  await page.getByRole("link", { name: "Audit log" }).click();
  await page.getByLabel("Actor").fill("admin:e2e-admin");
  await page.getByLabel("Action").fill("attendance.manual_");
  await page.getByRole("button", { name: "Filter" }).click();
  await expect(
    page.getByRole("cell", { name: /attendance\.manual_(create|update)/ }),
  ).toBeVisible();
});
