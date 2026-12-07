const { test, expect } = require("@playwright/test");
const fs = require("node:fs");
const path = require("node:path");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";
const screenshotDirectory = process.env.PRESENCE_SCREENSHOT_DIR;

async function saveScreenshot(page, testInfo, label, width, height) {
  const directory = screenshotDirectory || testInfo.outputPath("phase5-screenshots");
  fs.mkdirSync(directory, { recursive: true });
  await page.screenshot({
    path: path.join(directory, `${label}-${width}x${height}.png`),
    fullPage: false,
    animations: "disabled",
  });
}

async function signIn(page) {
  await page.goto("/admin/login");
  if (new URL(page.url()).pathname === "/admin/today") {
    await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();
    return;
  }
  await page.getByLabel("Username").fill("e2e-admin");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeVisible();
}

async function navigate(page, label) {
  if (page.viewportSize().width <= 760) {
    await page.locator("#nav-toggle").click();
  }
  await page.getByRole("link", { name: label }).click();
}

async function captureRegistrationScreenshots(page, testInfo, width, height) {
  await page.goto("/admin/people/register");
  await expect(page.getByRole("heading", { name: "Person details" })).toBeVisible();
  await saveScreenshot(page, testInfo, "registration-step-1", width, height);

  await page.getByLabel("Full name").fill("Demo Enrollment Person");
  await page.getByLabel("Employee ID").fill(`SCREEN-${width}`);
  await page.getByRole("button", { name: "Continue to consent" }).click();
  await expect(page.getByRole("heading", { name: "Face data consent" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Continue to capture" })).toBeDisabled();
  await saveScreenshot(page, testInfo, "registration-step-2", width, height);

  await page.getByLabel("I have read this and consent to my face data being used for attendance.").check();
  await expect(page.getByRole("button", { name: "Continue to capture" })).toBeEnabled();
  await page.route("**/api/register/pose-preview", async (route) => {
    const pose = route.request().headers()["x-pose"] || "front";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        face_found: true,
        direction_detected: "none",
        target_direction: pose,
        yaw_delta: 0,
        pitch_delta: 0,
        in_target: false,
        hint: "A little more",
      }),
    });
  });
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("heading", { name: "Capture five poses" })).toBeVisible();
  await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", "front");
  await expect(page.locator("#pose-live-status")).toBeVisible();
  await saveScreenshot(page, testInfo, "registration-step-3", width, height);

  await page.route("**/api/register/frame", async (route) => {
    const body = route.request().postDataBuffer()?.toString("latin1") || "";
    const pose = body.match(/name="pose"\r\n\r\n([^\r\n]+)/)?.[1] || "front";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ accepted: true, pose, reason: null }),
    });
  });
  await expect.poll(() => page.locator("#registration-video").evaluate((video) => video.videoWidth)).toBeGreaterThan(0);
  const nextPoses = ["left", "right", "up", "down"];
  for (let index = 0; index < 5; index += 1) {
    await page.getByRole("button", { name: /^Capture / }).click();
    if (index < 4) {
      await expect(page.locator(".capture-count")).toHaveText(`${index + 1} of 5 accepted`);
    } else {
      await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible();
    }
    if (index < 4) {
      await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", nextPoses[index]);
    }
    if (index === 2) {
      await expect(page.locator("#pose-live-status")).toHaveText("A little more");
      await expect.poll(() =>
        page.locator("#pose-guide").evaluate((guide) => getComputedStyle(guide).getPropertyValue("--demo-pitch").trim()),
      ).toBe("14deg");
      await saveScreenshot(page, testInfo, "registration-pose-up-guide", width, height);
    }
  }
  await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible();
  await saveScreenshot(page, testInfo, "registration-step-4", width, height);
}

test("capture all requested Phase 5 screenshots at desktop and mobile sizes", async ({ page }, testInfo) => {
  page.on("dialog", (dialog) => dialog.accept());
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: async () => new MediaStream() },
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", {
      configurable: true,
      get: () => 640,
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", {
      configurable: true,
      get: () => 480,
    });
    const nativeDrawImage = CanvasRenderingContext2D.prototype.drawImage;
    CanvasRenderingContext2D.prototype.drawImage = function drawRegistrationPreview(source, ...args) {
      if (source instanceof HTMLVideoElement) {
        this.fillStyle = "#F6F4EF";
        this.fillRect(0, 0, 640, 480);
        return;
      }
      return nativeDrawImage.call(this, source, ...args);
    };
  });

  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    const { width, height } = viewport;
    await page.setViewportSize(viewport);
    await signIn(page);
    await saveScreenshot(page, testInfo, "today", width, height);

    await navigate(page, "Attendance");
    await expect(page.getByRole("heading", { name: "Attendance", exact: true })).toBeVisible();
    await saveScreenshot(page, testInfo, "attendance", width, height);

    await captureRegistrationScreenshots(page, testInfo, width, height);
    await navigate(page, "Kiosks");
    await expect(page.getByRole("heading", { name: "Kiosks", exact: true })).toBeVisible();
    await saveScreenshot(page, testInfo, "kiosks", width, height);
  }
});

test("live pose preview moves the guide and auto-captures a stable pose", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: async () => new MediaStream() },
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", {
      configurable: true,
      get: () => 640,
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", {
      configurable: true,
      get: () => 480,
    });
    CanvasRenderingContext2D.prototype.drawImage = function drawRegistrationPreview() {
      this.fillStyle = "#F6F4EF";
      this.fillRect(0, 0, 640, 480);
    };
  });

  let previewCalls = 0;
  let autoCaptureMode = false;
  let consecutiveTargetPreviews = 0;
  let maxTargetPreviewStreak = 0;
  let submittedFrames = 0;
  await page.route("**/api/register/pose-preview", async (route) => {
    previewCalls += 1;
    const pose = route.request().headers()["x-pose"] || "front";
    const shouldAutoCapture = autoCaptureMode;
    if (previewCalls === 1 || (pose === "left" && !shouldAutoCapture)) {
      await new Promise((resolve) => setTimeout(resolve, 450));
    }
    if (shouldAutoCapture) consecutiveTargetPreviews += 1;
    else consecutiveTargetPreviews = 0;
    maxTargetPreviewStreak = Math.max(maxTargetPreviewStreak, consecutiveTargetPreviews);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        face_found: true,
        direction_detected: shouldAutoCapture ? pose : "none",
        target_direction: pose,
        yaw_delta: shouldAutoCapture ? 0 : 12,
        pitch_delta: shouldAutoCapture ? 0 : -0.2,
        in_target: shouldAutoCapture,
        hint: shouldAutoCapture ? "Perfect, hold still" : "A little more",
      }),
    });
  });
  await page.route("**/api/register/frame", async (route) => {
    submittedFrames += 1;
    autoCaptureMode = false;
    const body = route.request().postDataBuffer()?.toString("latin1") || "";
    const pose = body.match(/name="pose"\r\n\r\n([^\r\n]+)/)?.[1] || "front";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ accepted: true, pose, reason: null }),
    });
  });

  await signIn(page);
  await page.goto("/admin/people/register");
  await page.getByLabel("Full name").fill("Live Preview Test");
  await page.getByLabel("Employee ID").fill(`LIVE-${Date.now()}`);
  await page.getByRole("button", { name: "Continue to consent" }).click();
  await page.getByLabel("I have read this and consent to my face data being used for attendance.").check();
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("heading", { name: "Capture five poses" })).toBeVisible();
  await expect(page.locator("#registration-video")).toHaveJSProperty("videoWidth", 640);

  await expect(page.locator("#pose-guide")).toHaveAttribute("data-yaw-bin", "4");
  await expect.poll(() =>
    page.locator("#pose-guide").evaluate((guide) => getComputedStyle(guide).getPropertyValue("--yaw-deg").trim()),
  ).toBe("-24deg");
  await expect.poll(() =>
    page.locator("#pose-guide").evaluate((guide) => getComputedStyle(guide).getPropertyValue("--pitch-deg").trim()),
  ).toBe("12deg");
  await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-in-target", "false");
  await expect(page.locator("#pose-live-status")).toHaveText("A little more");

  await page.getByRole("button", { name: "Capture front" }).click();
  await expect.poll(() => submittedFrames).toBe(1);
  await expect(page.locator(".capture-count")).toHaveText("1 of 5 accepted");
  await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", "left");
  await expect.poll(() =>
    page.locator("#pose-guide .pose-guide-head").evaluate((head) => getComputedStyle(head).animationName),
  ).toBe("pose-guide-demo");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect.poll(() =>
    page.locator("#pose-guide .pose-guide-head").evaluate((head) => getComputedStyle(head).animationName),
  ).toBe("none");
  await page.emulateMedia({ reducedMotion: "no-preference" });

  autoCaptureMode = true;
  await expect.poll(() => submittedFrames).toBe(2);
  expect(maxTargetPreviewStreak).toBeGreaterThanOrEqual(3);
  await expect(page.locator(".capture-count")).toHaveText("2 of 5 accepted");
  await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", "right");
});

test("missing live guidance shows a safe fallback and manual capture still works", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: async () => new MediaStream() },
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", {
      configurable: true,
      get: () => 640,
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", {
      configurable: true,
      get: () => 480,
    });
    CanvasRenderingContext2D.prototype.drawImage = function drawRegistrationPreview() {
      this.fillStyle = "#F6F4EF";
      this.fillRect(0, 0, 640, 480);
    };
  });
  await page.route("**/api/register/pose-preview", async (route) => {
    await route.fulfill({
      status: 404,
      contentType: "application/json",
      body: JSON.stringify({ error: "Not found" }),
    });
  });
  await page.route("**/api/register/frame", async (route) => {
    const body = route.request().postDataBuffer()?.toString("latin1") || "";
    const pose = body.match(/name="pose"\r\n\r\n([^\r\n]+)/)?.[1] || "front";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ accepted: true, pose, reason: null }),
    });
  });

  await signIn(page);
  await page.goto("/admin/people/register");
  await page.getByLabel("Full name").fill("Unavailable Guidance Test");
  await page.getByLabel("Employee ID").fill(`FALLBACK-${Date.now()}`);
  await page.getByRole("button", { name: "Continue to consent" }).click();
  await page.getByLabel("I have read this and consent to my face data being used for attendance.").check();
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("heading", { name: "Capture five poses" })).toBeVisible();
  await expect(page.locator("#pose-live-status")).toHaveText(
    "Live guidance unavailable, use the Capture button",
  );
  await expect(page.locator("#pose-live-status")).not.toContainText("Request failed");
  await page.getByRole("button", { name: "Capture front" }).click();
  await expect(page.locator(".capture-count")).toHaveText("1 of 5 accepted");
});
