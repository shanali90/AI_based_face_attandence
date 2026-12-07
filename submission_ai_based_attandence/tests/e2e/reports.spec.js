const fs = require("node:fs");
const path = require("node:path");
const { test, expect } = require("@playwright/test");

const username = "e2e-admin";
const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";
const programsDirectory = path.resolve("Programs");

async function login(page) {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
}

async function downloadReport(page, format, filenamePattern) {
  const downloadWait = page.waitForEvent("download");
  await page.getByRole("button", { name: `Export ${format === "xlsx" ? "Excel" : format.toUpperCase()}` }).click();
  const download = await downloadWait;
  expect(download.suggestedFilename()).toMatch(filenamePattern);
  expect(await download.failure()).toBeNull();
  return download;
}

test("Today shows aggregate counts in the Recent days strip", async ({ page }) => {
  await page.route("**/api/dashboard/today", async (route) => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.recent_days = [{
      date: "2026-12-04",
      present: 18,
      late: 2,
      absent: 4,
    }];
    await route.fulfill({ response, body: JSON.stringify(payload) });
  });
  await login(page);

  const recentDay = page.locator(".recent-day");
  await expect(page.getByRole("heading", { name: "Recent days" })).toBeVisible();
  await expect(recentDay).toHaveCount(1);
  await expect(recentDay.locator("time")).toHaveAttribute("datetime", "2026-12-04");
  await expect(recentDay).toContainText("18");
  await expect(recentDay).toContainText("2");
  await expect(recentDay).toContainText("4");
});

test("reports render on desktop and mobile, filter and export daily and monthly", async ({ page }) => {
  const consoleErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  fs.mkdirSync(programsDirectory, { recursive: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await page.getByRole("link", { name: "Reports" }).click();
  await expect(page.getByRole("heading", { name: "Daily attendance" })).toBeVisible();
  await expect(page.locator(".reports-table tbody tr").first()).toBeVisible();

  const dailyDate = await page.locator("#reports-period").inputValue();
  await page.screenshot({
    path: path.join(programsDirectory, "presence-daily-1440x900.png"),
    animations: "disabled",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() =>
    page.locator(".reports-table-wrap").evaluate((element) => element.scrollWidth > element.clientWidth),
  ).toBe(true);
  await expect.poll(() =>
    page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBe(true);
  await page.screenshot({
    path: path.join(programsDirectory, "presence-daily-390x844.png"),
    animations: "disabled",
  });

  for (const format of ["csv", "xlsx", "pdf"]) {
    await downloadReport(page, format, new RegExp(`presence-daily-${dailyDate.replaceAll("-", "\\-")}\\.${format}$`));
  }
  const dismissButtons = page.locator("#toast-stack button[aria-label='Dismiss notification']");
  while (await dismissButtons.count()) await dismissButtons.first().click();

  const previous = await page.locator("#reports-period").inputValue();
  const [yearText, monthText] = previous.split("-");
  const currentMonth = Number(monthText);
  const previousMonth = currentMonth === 1
    ? `${Number(yearText) - 1}-12`
    : `${yearText}-${String(currentMonth - 1).padStart(2, "0")}`;
  await page.getByRole("tab", { name: "Monthly" }).click();
  await page.locator("#reports-period").fill(previousMonth);
  await page.getByRole("button", { name: "Show report" }).click();
  await expect(page).toHaveURL(new RegExp(`month=${previousMonth}`));
  await expect(page.getByRole("heading", { name: "Monthly attendance" })).toBeVisible();
  await expect(page.locator(".monthly-reports-table tbody tr").first()).toBeVisible();
  await expect(page.locator(".report-day-strip").first()).toHaveAttribute("aria-label", /Attendance pattern/);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.screenshot({
    path: path.join(programsDirectory, "presence-monthly-1440x900.png"),
    animations: "disabled",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() =>
    page.locator(".reports-table-wrap").evaluate((element) => element.scrollWidth > element.clientWidth),
  ).toBe(true);
  await page.screenshot({
    path: path.join(programsDirectory, "presence-monthly-390x844.png"),
    animations: "disabled",
  });

  const xlsx = await downloadReport(page, "xlsx", new RegExp(`presence-monthly-${previousMonth.replace("-", "\\-")}\\.xlsx$`));
  await xlsx.saveAs(path.join(programsDirectory, "presence-monthly-demo.xlsx"));
  const pdf = await downloadReport(page, "pdf", new RegExp(`presence-monthly-${previousMonth.replace("-", "\\-")}\\.pdf$`));
  await pdf.saveAs(path.join(programsDirectory, "presence-monthly-demo.pdf"));
  await downloadReport(page, "csv", new RegExp(`presence-monthly-${previousMonth.replace("-", "\\-")}\\.csv$`));

  expect(consoleErrors).toEqual([]);
});

test("reports show skeleton, retryable error, and designed empty state", async ({ page }) => {
  await login(page);
  let firstRequest = true;
  await page.route("**/api/reports/daily?*", async (route) => {
    if (firstRequest) {
      firstRequest = false;
      await new Promise((resolve) => setTimeout(resolve, 350));
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "The server couldn’t load this report. Please try again." }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        type: "daily",
        date: "2025-01-01",
        timezone: "Asia/Karachi",
        generated_at: "2025-01-01T10:00:00+05:00",
        summary: {
          present: 0,
          late: 0,
          absent: 0,
          expected_users: 0,
          attendance_percent: "N/A",
        },
        rows: [],
      }),
    });
  });
  await page.getByRole("link", { name: "Reports" }).click();
  await expect(page.locator(".loading-surface")).toBeVisible();
  await expect(page.getByRole("heading", { name: "We couldn’t load this page" })).toBeVisible();
  await expect(page.getByText("The server couldn’t load this report. Please try again.")).toBeVisible();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { name: "No report data for this day" })).toBeVisible();
  await expect(page.getByText("N/A", { exact: true })).toBeVisible();
});
