const { test, expect } = require("@playwright/test");
const fs = require("node:fs");
const path = require("node:path");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";
const screenshotDirectory = process.env.PRESENCE_MODEL_LOADER_SCREENSHOT_DIR;

async function saveScreenshot(page, testInfo, filename) {
  const directory = screenshotDirectory || testInfo.outputPath("model-loader-screenshots");
  fs.mkdirSync(directory, { recursive: true });
  await page.screenshot({
    path: path.join(directory, filename),
    fullPage: false,
  });
}

async function attachErrorCollectors(page) {
  const pageErrors = [];
  const consoleErrors = [];
  const cspViolations = [];

  await page.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      window.__cspViolations.push({
        violatedDirective: event.violatedDirective,
        effectiveDirective: event.effectiveDirective,
        blockedURI: event.blockedURI,
      });
    });
  });

  page.on("pageerror", (error) => {
    pageErrors.push(error.message);
  });
  page.on("console", (message) => {
    if (message.type() === "error") {
      consoleErrors.push(message.text());
    }
  });

  return {
    async assertZeroErrors({ allowedConsolePatterns = [] } = {}) {
      const pageViolations = await page.evaluate(() => window.__cspViolations || []);
      cspViolations.push(...pageViolations);
      const unexpectedConsoleErrors = consoleErrors.filter(
        (text) => !allowedConsolePatterns.some((pattern) => text.includes(pattern)),
      );
      expect(pageErrors, "Expected zero uncaught page errors").toEqual([]);
      expect(unexpectedConsoleErrors, "Expected zero console errors").toEqual([]);
      expect(cspViolations, "Expected zero CSP violations").toEqual([]);
    },
  };
}

async function signIn(page) {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill("e2e-admin");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();
}

async function mockSequenceAndAssertLifecycle(page, url, expectedTheme, testInfo, screenshotPrefix) {
  let pollCount = 0;
  let inFlightCount = 0;
  let maxConcurrent = 0;

  await page.route("**/api/model-status", async (route) => {
    pollCount += 1;
    inFlightCount += 1;
    maxConcurrent = Math.max(maxConcurrent, inFlightCount);

    let payload;
    if (pollCount === 1) {
      payload = {
        state: "downloading",
        percent: 43,
        message: "Downloading face recognition model",
        downloaded_mb: 120,
        total_mb: 280,
      };
    } else if (pollCount === 2) {
      payload = {
        state: "loading",
        percent: 97,
        message: "Loading face recognition into memory",
        downloaded_mb: 280,
        total_mb: 280,
      };
    } else {
      payload = {
        state: "ready",
        percent: 100,
        message: "Face recognition is ready",
        downloaded_mb: 280,
        total_mb: 280,
      };
    }

    inFlightCount -= 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });

  await page.goto(url);

  const overlay = page.locator("#model-loader-overlay");
  const card = overlay.locator(".model-loader-card");
  await expect(overlay).toBeVisible();
  await expect(overlay).toHaveAttribute("role", "dialog");
  await expect(overlay).toHaveAttribute("aria-modal", "true");
  await expect(overlay).toHaveAttribute("aria-labelledby", "model-loader-title");

  await expect(page.locator("#model-loader-title")).toHaveText("Preparing face recognition");
  await expect(page.locator("#model-loader-notice")).toContainText(
    "This one-time setup downloads the AI model. It only happens once and may take a few minutes. Please keep this page open.",
  );
  await expect(page.locator("#model-loader-bytes")).toHaveText("120 of 280 MB");
  await expect(page.locator("#model-loader-percent")).toHaveText("43%");
  await expect(page.locator("#model-loader-progress")).toHaveAttribute("aria-valuenow", "43");

  const surfaceStyles = await card.evaluate((element) => {
    const computed = getComputedStyle(element);
    return {
      backgroundColor: computed.backgroundColor,
      color: computed.color,
      boxShadow: computed.boxShadow,
    };
  });
  expect(surfaceStyles.boxShadow).toBe("none");
  if (expectedTheme === "light") {
    expect(surfaceStyles.backgroundColor).toBe("rgb(255, 255, 255)");
    expect(surfaceStyles.color).toBe("rgb(21, 24, 27)");
  } else {
    expect(surfaceStyles.backgroundColor).toBe("rgb(22, 26, 29)");
    expect(surfaceStyles.color).toBe("rgb(242, 239, 232)");
  }

  await expect(page.locator("#model-loader-step-checking")).toHaveClass(/is-complete/);
  await expect(page.locator("#model-loader-step-downloading")).toHaveClass(/is-active/);
  await expect(page.locator("#model-loader-step-loading")).toHaveClass(/is-pending/);

  const backgroundInertWhileOpen = await page.evaluate(() => ({
    main: document.querySelector("body > main")?.inert ?? false,
    header: document.querySelector("body > header")?.inert ?? false,
    aside: document.querySelector("body > aside")?.inert ?? null,
  }));
  expect(backgroundInertWhileOpen.main).toBe(true);
  expect(backgroundInertWhileOpen.header).toBe(true);
  if (backgroundInertWhileOpen.aside !== null) {
    expect(backgroundInertWhileOpen.aside).toBe(true);
  }

  if (screenshotPrefix) {
    await saveScreenshot(page, testInfo, `${screenshotPrefix}-downloading.png`);
  }

  // Next poll transitions to loading
  await expect(page.locator("#model-loader-step-downloading")).toHaveClass(/is-complete/, {
    timeout: 5000,
  });
  await expect(page.locator("#model-loader-step-loading")).toHaveClass(/is-active/);
  await expect(page.locator("#model-loader-percent")).toHaveText("97%");
  await expect(page.locator("#model-loader-bytes")).toHaveText("280 of 280 MB");

  // Final poll transitions to ready with checkmark + auto-dismiss
  await expect(page.locator("#model-loader-step-loading")).toHaveClass(/is-complete/, {
    timeout: 5000,
  });
  await expect(page.locator("#model-loader-percent")).toHaveText("100%");
  await expect(page.locator("#model-loader-ready")).toBeVisible();
  await expect(page.locator("#model-loader-ready svg.model-loader-ready-icon")).toBeVisible();
  await expect(page.locator("#model-loader-ready-text")).toHaveText("Face recognition is ready");
  await expect(page.locator("#model-loader-live")).toHaveText("Face recognition is ready");

  if (screenshotPrefix) {
    await saveScreenshot(page, testInfo, `${screenshotPrefix}-ready.png`);
  }

  await expect(overlay).toBeHidden({ timeout: 4000 });
  const backgroundInertAfterClose = await page.evaluate(() => ({
    main: document.querySelector("body > main")?.inert ?? false,
    header: document.querySelector("body > header")?.inert ?? false,
    aside: document.querySelector("body > aside")?.inert ?? null,
  }));
  expect(backgroundInertAfterClose.main).toBe(false);
  expect(backgroundInertAfterClose.header).toBe(false);
  if (backgroundInertAfterClose.aside !== null) {
    expect(backgroundInertAfterClose.aside).toBe(false);
  }
  expect(maxConcurrent).toBe(1);
}

test("admin shell displays light-theme model-loading sequence and restores page access", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors = await attachErrorCollectors(page);

  await signIn(page);
  await mockSequenceAndAssertLifecycle(page, "/admin/today", "light", testInfo, "admin-shell");

  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Attendance" }).click();
  await expect(page.getByRole("heading", { name: "Attendance", exact: true })).toBeVisible();

  await errors.assertZeroErrors();
});

test("registration wizard displays model-loading sequence and restores wizard form", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors = await attachErrorCollectors(page);

  await signIn(page);
  await mockSequenceAndAssertLifecycle(page, "/admin/people/register", "light", testInfo, null);

  await expect(page.getByRole("heading", { name: "Person details" })).toBeVisible();
  await page.getByLabel("Full name").fill("Model Ready Verification");
  await expect(page.getByLabel("Full name")).toHaveValue("Model Ready Verification");

  await errors.assertZeroErrors();
});

test("kiosk displays dark-theme model-loading sequence and restores provisioning view", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors = await attachErrorCollectors(page);

  await mockSequenceAndAssertLifecycle(page, "/kiosk", "dark", testInfo, "kiosk");

  await expect(page.getByRole("heading", { name: "Connect this device" })).toBeVisible();
  await expect(page.locator("#kiosk-token-input")).toBeEnabled();

  await errors.assertZeroErrors();
});

test("admin error state displays plain-language message, retries with CSRF, and recovers", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors = await attachErrorCollectors(page);

  await signIn(page);

  let retried = false;
  let retryCsrfHeader = "";

  await page.route("**/api/model-status", async (route) => {
    const payload = retried
      ? {
          state: "ready",
          percent: 100,
          message: "Face recognition is ready",
          downloaded_mb: 280,
          total_mb: 280,
        }
      : {
          state: "error",
          percent: 35,
          message: "No internet connection",
          downloaded_mb: 98,
          total_mb: 280,
        };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });

  await page.route("**/api/model-retry", async (route) => {
    expect(route.request().method()).toBe("POST");
    retryCsrfHeader = route.request().headers()["x-csrftoken"] || "";
    retried = true;
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ state: "checking", message: "Retrying model setup" }),
    });
  });

  await page.goto("/admin/today");

  const overlay = page.locator("#model-loader-overlay");
  const errorBox = page.locator("#model-loader-error");
  const retryBtn = page.locator("#model-loader-retry");

  await expect(overlay).toBeVisible();
  await expect(errorBox).toBeVisible();
  await expect(page.locator("#model-loader-error-message")).toHaveText("No internet connection");
  await expect(page.locator("#model-loader-bytes")).toHaveText("98 of 280 MB");
  await expect(overlay).not.toContainText("Request failed");

  const box = await retryBtn.boundingBox();
  expect(box).not.toBeNull();
  expect(box.height).toBeGreaterThanOrEqual(44);

  await saveScreenshot(page, testInfo, "admin-error.png");

  await retryBtn.click();

  await expect.poll(() => retried).toBe(true);
  expect(retryCsrfHeader.length).toBeGreaterThan(0);

  await expect(page.locator("#model-loader-ready-text")).toHaveText("Face recognition is ready");
  await expect(overlay).toBeHidden({ timeout: 4000 });
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();

  await errors.assertZeroErrors();
});

test("kiosk retry 401 shows calm administrator guidance, unknown bytes show Preparing..., and reduced motion is honored", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const errors = await attachErrorCollectors(page);

  let statusCall = 0;
  await page.route("**/api/model-status", async (route) => {
    statusCall += 1;
    const payload =
      statusCall === 1
        ? {
            state: "checking",
            percent: 0,
            message: "Checking model files",
            downloaded_mb: null,
            total_mb: null,
          }
        : {
            state: "error",
            percent: 0,
            message: "No internet connection",
            downloaded_mb: null,
            total_mb: null,
          };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });

  await page.route("**/api/model-retry", async (route) => {
    await route.fulfill({
      status: 401,
      contentType: "application/json",
      body: JSON.stringify({ error: "Authentication required." }),
    });
  });

  await page.goto("/kiosk");

  const overlay = page.locator("#model-loader-overlay");
  await expect(overlay).toBeVisible();
  await expect(page.locator("#model-loader-bytes")).toHaveText("Preparing...");
  await expect(page.locator("#model-loader-step-checking")).toHaveClass(/is-active/);

  const animName = await page
    .locator("#model-loader-step-checking .model-loader-icon-active")
    .evaluate((el) => getComputedStyle(el).animationName);
  expect(animName).toBe("none");

  await expect(page.locator("#model-loader-error-message")).toHaveText("No internet connection", {
    timeout: 5000,
  });
  await page.locator("#model-loader-retry").click();

  await expect(page.locator("#model-loader-error-hint")).toHaveText(
    "Ask an administrator to sign in and retry from the admin console.",
  );
  await expect(overlay).not.toContainText("Request failed");

  await errors.assertZeroErrors({ allowedConsolePatterns: ["401"] });
});

test("already-ready model keeps overlay hidden without touching Tab order", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors = await attachErrorCollectors(page);

  await page.route("**/api/model-status", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        state: "ready",
        percent: 100,
        message: "Face recognition is ready",
        downloaded_mb: 280,
        total_mb: 280,
      }),
    });
  });

  await signIn(page);
  await expect(page.locator("#model-loader-overlay")).toBeHidden();

  for (let index = 0; index < 4; index += 1) {
    await page.keyboard.press("Tab");
  }
  await expect(page.locator(":focus")).toHaveText("Attendance");

  await errors.assertZeroErrors();
});

test("polling pauses while document is hidden, resumes on visible, and network failure on retry shows calm hint", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = await attachErrorCollectors(page);

  let statusCalls = 0;
  let allowProgress = false;
  await page.route("**/api/model-status", async (route) => {
    statusCalls += 1;
    const payload = allowProgress
      ? {
          state: "ready",
          percent: 100,
          message: "Face recognition is ready",
          downloaded_mb: 280,
          total_mb: 280,
        }
      : {
          state: "downloading",
          percent: 25,
          message: "Downloading face recognition model",
          downloaded_mb: 70,
          total_mb: 280,
        };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });

  await page.goto("/kiosk");
  const overlay = page.locator("#model-loader-overlay");
  await expect(overlay).toBeVisible();
  expect(statusCalls).toBe(1);

  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  const countWhenHidden = statusCalls;
  await page.waitForTimeout(1900);
  expect(statusCalls).toBe(countWhenHidden);

  allowProgress = true;
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(page.locator("#model-loader-ready-text")).toHaveText("Face recognition is ready");
  await expect(overlay).toBeHidden({ timeout: 4000 });

  await page.unroute("**/api/model-status");
  await page.route("**/api/model-status", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        state: "error",
        percent: 40,
        message: "No internet connection",
        downloaded_mb: 112,
        total_mb: 280,
      }),
    });
  });
  await page.route("**/api/model-retry", (route) => route.abort());

  await page.goto("/kiosk");
  await expect(page.locator("#model-loader-error")).toBeVisible();
  await page.locator("#model-loader-retry").click();
  await expect(page.locator("#model-loader-error-hint")).toHaveText(
    "Could not reach the server. Check your connection and try again.",
  );
  await expect(overlay).not.toContainText("Request failed");

  await errors.assertZeroErrors({ allowedConsolePatterns: ["net::ERR_FAILED"] });
});
