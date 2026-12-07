const { test, expect } = require("@playwright/test");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";

async function signIn(page) {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill("e2e-admin");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
}

async function reachRegistrationConsent(page) {
  await page.goto("/admin/people/register");
  await page.getByLabel("Full name").fill("Failure State Test");
  await page.getByLabel("Employee ID").fill(`PW-FAIL-${Date.now()}`);
  await page.getByRole("button", { name: "Continue to consent" }).click();
  await page.getByLabel(
    "I have read this and consent to my face data being used for attendance.",
  ).check();
}

test("registration wizard explains camera permission failure", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: async () => {
          const error = new Error("Permission denied");
          error.name = "NotAllowedError";
          throw error;
        },
      },
    });
  });
  await signIn(page);
  await reachRegistrationConsent(page);
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("heading", { name: "Capture five poses" })).toBeVisible();
  await expect(page.locator("#camera-error")).toContainText("Camera permission is needed");
});

test("registration wizard explains network failure", async ({ page }) => {
  await page.route("**/api/register/start", (route) => route.abort());
  await signIn(page);
  await reachRegistrationConsent(page);
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "The server could not be reached. Check the connection and try again.",
  );
});

test("kiosk explains camera permission failure", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: async () => {
          const error = new Error("Permission denied");
          error.name = "NotAllowedError";
          throw error;
        },
      },
    });
  });
  await page.route("**/api/kiosk/summary", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ present: 2, late: 1, not_yet_in: 3 }),
    }),
  );
  await page.goto("/kiosk");
  await page.getByLabel("Kiosk Token").fill("test-kiosk-token");
  await page.getByRole("button", { name: "Connect Kiosk" }).click();
  await expect(page.locator("#camera-error-title")).toHaveText("Camera permission denied");
  await expect(page.locator("#camera-error-copy")).toContainText("Allow camera access");
});

test("kiosk explains network failure while connecting", async ({ page }) => {
  await page.route("**/api/kiosk/summary", (route) => route.abort());
  await page.goto("/kiosk");
  await page.getByLabel("Kiosk Token").fill("test-kiosk-token");
  await page.getByRole("button", { name: "Connect Kiosk" }).click();
  await expect(page.locator("#setup-alert-text")).toContainText(
    "Could not reach the server. Check network connectivity and try again.",
  );
});
