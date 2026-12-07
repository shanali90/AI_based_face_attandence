const { test, expect } = require("@playwright/test");

const password = process.env.PRESENCE_E2E_PASSWORD || "E2eTestPass!123";

async function signIn(page) {
  await page.goto("/admin/login");
  await page.getByLabel("Username").fill("e2e-admin");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/admin\/today$/);
}

async function installMockWebcam(page, identityCode) {
  await page.addInitScript((faceCode) => {
    window.mockRegistrationFaceCode = faceCode;
    window.mockRegistrationTracks = [];
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: async () => {
          const stream = new MediaStream();
          const track = {
            readyState: "live",
            stop() { this.readyState = "ended"; },
          };
          stream.getTracks = () => [track];
          window.mockRegistrationTracks.push(track);
          return stream;
        },
      },
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoWidth", {
      configurable: true,
      get: () => 640,
    });
    Object.defineProperty(HTMLVideoElement.prototype, "videoHeight", {
      configurable: true,
      get: () => 480,
    });
    CanvasRenderingContext2D.prototype.drawImage = function drawMockFaceFrame() {
      const pose = document.querySelector("#pose-guide")?.dataset.pose || "front";
      const markers = { front: 50, left: 90, right: 130, up: 170, down: 210 };
      for (let y = 0; y < this.canvas.height; y += 8) {
        for (let x = 0; x < this.canvas.width; x += 8) {
          const shade = ((x + y) / 8) % 2 ? 90 : 180;
          this.fillStyle = `rgb(${shade}, ${shade}, ${shade})`;
          this.fillRect(x, y, 8, 8);
        }
      }
      this.fillStyle = `rgb(${markers[pose]}, 20, 20)`;
      this.fillRect(0, 0, 30, 30);
      this.fillStyle = `rgb(20, ${window.mockRegistrationFaceCode}, 20)`;
      this.fillRect(this.canvas.width - 30, 0, 30, 30);
    };
  }, identityCode);
}

async function beginRegistration(page, name, employeeId) {
  await page.goto("/admin/people/register");
  await page.getByLabel("Full name").fill(name);
  await page.getByLabel("Employee ID").fill(employeeId);
  await page.getByRole("button", { name: "Continue to consent" }).click();
  await expect(page.getByRole("heading", { name: "Face data consent" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Continue to capture" })).toBeDisabled();
  const detailsSummary = page.getByText("Read full details");
  await expect(page.locator(".consent-details")).not.toHaveAttribute("open", "");
  await detailsSummary.focus();
  await detailsSummary.press("Enter");
  await expect(page.locator(".consent-details")).toHaveAttribute("open", "");
  await expect(page.locator(".consent-details")).toContainText("By checking the consent box");
  await page.getByLabel("I have read this and consent to my face data being used for attendance.").check();
  await expect(page.getByRole("button", { name: "Continue to capture" })).toBeEnabled();
  await page.getByRole("button", { name: "Continue to capture" }).click();
  await expect(page.getByRole("heading", { name: "Capture five poses" })).toBeVisible();
}

async function captureFivePoses(page) {
  await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible({
    timeout: 30000,
  });
}

test("completes registration through MockRecognizer and lists the new person", async ({ page }) => {
  await installMockWebcam(page, 40);
  const employeeId = `PW-COMPLETE-${Date.now()}`;
  const name = "Playwright Registration Person";
  await signIn(page);
  await beginRegistration(page, name, employeeId);
  await captureFivePoses(page);

  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("heading", { name: "Registered successfully" })).toBeVisible();
  await expect(page.getByText("Encrypted face data has been saved. No photos were stored.")).toBeVisible();
  await page.getByRole("link", { name: "Go to People" }).click();
  await page.getByLabel("Search people").fill(employeeId);
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByText(employeeId)).toBeVisible();
  await expect(page.getByText(name)).toBeVisible();
});

test("stops camera and all registration requests after the fifth accepted pose", async ({ page }) => {
  await installMockWebcam(page, 42);
  const requests = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/register/frame") || request.url().includes("/api/register/pose-preview")) {
      requests.push(request.url());
    }
  });
  await signIn(page);
  await beginRegistration(page, "Camera Stop Test", `PW-STOP-${Date.now()}`);
  await captureFivePoses(page);

  const requestCountAtReview = requests.length;
  expect(requests.filter((url) => url.includes("/api/register/frame"))).toHaveLength(5);
  await expect.poll(() =>
    page.evaluate(() => window.mockRegistrationTracks.length > 0
      && window.mockRegistrationTracks.every((track) => track.readyState === "ended")),
  ).toBe(true);
  await page.waitForTimeout(1000);
  expect(requests).toHaveLength(requestCountAtReview);
  await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible();
  await expect(page.locator("#registration-video")).toHaveCount(0);
});

test("mirrored preview arrows and pose acceptance follow server direction for every pose", async ({ page }) => {
  await installMockWebcam(page, 43);
  let sendCorrectDirection = false;
  let rejectNextLeftFrame = true;
  const opposite = { front: "none", left: "right", right: "left", up: "down", down: "up" };
  await page.route("**/api/register/pose-preview", async (route) => {
    const pose = route.request().headers()["x-pose"] || "front";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        face_found: true,
        direction_detected: sendCorrectDirection ? pose : opposite[pose],
        target_direction: pose,
        yaw_delta: 0.3,
        pitch_delta: -0.2,
        in_target: true,
        hint: "A little more",
      }),
    });
  });
  await page.route("**/api/register/frame", async (route) => {
    const body = route.request().postDataBuffer()?.toString("latin1") || "";
    const pose = body.match(/name="pose"\r\n\r\n([^\r\n]+)/)?.[1] || "front";
    if (pose === "left" && rejectNextLeftFrame) {
      rejectNextLeftFrame = false;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          accepted: false,
          pose,
          direction_detected: "right",
          reason: "Turn your head to your left",
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ accepted: true, pose, direction_detected: pose }),
    });
  });

  await signIn(page);
  await beginRegistration(page, "Direction UI Test", `PW-DIRECTION-${Date.now()}`);
  const poses = ["front", "left", "right", "up", "down"];
  const arrows = { left: '"←"', right: '"→"', up: '"↑"', down: '"↓"' };
  const guideAngles = {
    front: ["", ""],
    left: ["-15deg", ""],
    right: ["15deg", ""],
    up: ["", "14deg"],
    down: ["", "-14deg"],
  };
  for (let index = 0; index < poses.length; index += 1) {
    const pose = poses[index];
    await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", pose);
    await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-pose", pose);
    await expect.poll(() =>
      page.locator("#pose-guide").evaluate((guide) => [
        getComputedStyle(guide).getPropertyValue("--demo-yaw").trim(),
        getComputedStyle(guide).getPropertyValue("--demo-pitch").trim(),
      ]),
    ).toEqual(guideAngles[pose]);
    if (pose !== "front") {
      const arrow = page.locator(".pose-camera-arrow");
      await expect.poll(() => arrow.evaluate((element) => getComputedStyle(element, "::before").content))
        .toBe(arrows[pose]);
    }

    sendCorrectDirection = false;
    await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-detected", opposite[pose]);
    await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-in-target", "false");

    sendCorrectDirection = true;
    await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-detected", pose);
    await expect(page.locator("#pose-camera-target")).toHaveAttribute("data-in-target", "true");

    const countBeforeCapture = index;
    if (pose === "left") {
      const rejectedFramePromise = page.waitForResponse(
        (response) => response.url().includes("/api/register/frame") && response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Capture left" }).click();
      await rejectedFramePromise;
      await expect(page.locator(".capture-count")).toHaveText(`${countBeforeCapture} of 5 accepted`);
      expect(rejectNextLeftFrame).toBe(false);
    }
    await page.getByRole("button", { name: `Capture ${pose}` }).click();
    if (index < poses.length - 1) {
      await expect(page.locator(".capture-count")).toHaveText(`${index + 1} of 5 accepted`);
    }
  }
  await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible();
});

test("debug overlay flip controls call the calibration endpoint", async ({ page }) => {
  await installMockWebcam(page, 44);
  let signs = { yaw_sign: 1, pitch_sign: 1 };
  await page.route("**/admin/people/register", async (route) => {
    const response = await route.fetch();
    const html = (await response.text()).replace('data-debug="0"', 'data-debug="1"');
    await route.fulfill({ response, body: html });
  });
  await page.route("**/api/register/pose-preview", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        face_found: true,
        direction_detected: "front",
        target_direction: "front",
        yaw_delta: 0,
        pitch_delta: 0,
        in_target: true,
        hint: "Perfect, hold still",
        debug_metrics: {
          yaw_delta: 0,
          pitch_delta: 0,
          direction_detected: "front",
        },
      }),
    });
  });
  await page.route("**/api/debug/pose-calibration", async (route) => {
    const { axis } = route.request().postDataJSON();
    if (axis === "yaw") signs.yaw_sign *= -1;
    if (axis === "pitch") signs.pitch_sign *= -1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(signs),
    });
  });

  await signIn(page);
  await beginRegistration(page, "Debug Calibration Test", `PW-DEBUG-${Date.now()}`);
  await expect(page.locator("#pose-debug")).toBeVisible();
  await expect(page.locator("#pose-debug-direction")).toHaveText("DETECTED: FRONT");
  const yawFlip = page.waitForResponse((response) =>
    response.url().endsWith("/api/debug/pose-calibration"),
  );
  await page.getByRole("button", { name: "Left/Right look swapped: FLIP" }).click();
  expect(await (await yawFlip).json()).toEqual({ yaw_sign: -1, pitch_sign: 1 });
  const pitchFlip = page.waitForResponse((response) =>
    response.url().endsWith("/api/debug/pose-calibration"),
  );
  await page.getByRole("button", { name: "Up/Down look swapped: FLIP" }).click();
  expect(await (await pitchFlip).json()).toEqual({ yaw_sign: -1, pitch_sign: -1 });
});

test("shows duplicate face, duplicate employee ID, and expired-session messages", async ({ page }) => {
  await installMockWebcam(page, 41);
  await signIn(page);

  const existingName = "Playwright Existing Face";
  await beginRegistration(page, existingName, `PW-EXISTING-${Date.now()}`);
  await captureFivePoses(page);
  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("heading", { name: "Registered successfully" })).toBeVisible();

  await beginRegistration(page, "Playwright Duplicate Face", `PW-FACE-DUP-${Date.now()}`);
  await captureFivePoses(page);
  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("alert")).toContainText(`This face is already registered as ${existingName}`);

  await beginRegistration(page, "Playwright Employee Conflict", `PW-ID-CONFLICT-${Date.now()}`);
  await captureFivePoses(page);
  const duplicateEmployeeIdResponse = async (route) => route.fulfill({
    status: 409,
    contentType: "application/json",
    body: JSON.stringify({ error: "Employee ID is already registered." }),
  });
  await page.route("**/api/register/finish", duplicateEmployeeIdResponse);
  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("alert")).toContainText("This employee ID is already registered.");
  await page.unroute("**/api/register/finish", duplicateEmployeeIdResponse);

  const serverErrorResponse = async (route) => route.fulfill({
    status: 500,
    contentType: "application/json",
    body: JSON.stringify({ error: "Server error, check the terminal." }),
  });
  await page.route("**/api/register/finish", serverErrorResponse);
  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("alert")).toContainText("Server error, check the terminal.");
  await page.unroute("**/api/register/finish", serverErrorResponse);

  const expiredResponse = async (route) => route.fulfill({
    status: 410,
    contentType: "application/json",
    body: JSON.stringify({ error: "Registration session has expired." }),
  });
  await page.route("**/api/register/finish", expiredResponse);
  await page.getByRole("button", { name: "Complete registration" }).click();
  await expect(page.getByRole("alert")).toContainText("Session expired, please start again");
  await page.getByRole("button", { name: "Restart" }).click();
  await expect(page.getByRole("heading", { name: "Person details" })).toBeVisible();
});

test("rejects second pose from a different identity in the UI and cancels after 3 mismatches", async ({ page }) => {
  await installMockWebcam(page, 60);
  await signIn(page);
  await beginRegistration(page, "Same Person UI Test", `PW-MISMATCH-${Date.now()}`);

  // Wait until front pose is accepted and capture moves to left
  await expect(page.locator('.pose-item[data-pose="front"]')).toHaveClass(/is-done/, { timeout: 20000 });
  await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", "left");

  // Switch webcam to a different identity (61) and try manual Capture on left
  await page.evaluate(() => { window.mockRegistrationFaceCode = 61; });
  await page.getByRole("button", { name: "Capture left" }).click();
  await expect(page.locator("#pose-live-status")).toContainText("This looks like a different person");
  await expect(page.locator('.pose-item[data-pose="left"]')).toHaveClass(/is-rejected/);
  await expect(page.locator(".capture-count")).toHaveText("1 of 5 accepted");

  // Switch back to original identity (60) -> left is accepted
  await page.evaluate(() => { window.mockRegistrationFaceCode = 60; });
  await page.getByRole("button", { name: "Capture left" }).click();
  await expect(page.locator('.pose-item[data-pose="left"]')).toHaveClass(/is-done/, { timeout: 15000 });
  await expect(page.locator("#pose-guide")).toHaveAttribute("data-pose", "right");

  // Switch to another identity (62) and manually trigger 2 more mismatches -> 3rd mismatch cancels session
  await page.evaluate(() => { window.mockRegistrationFaceCode = 62; });
  await page.getByRole("button", { name: "Capture right" }).click();
  await expect(page.locator("#pose-live-status")).toContainText("This looks like a different person");
  await page.getByRole("button", { name: "Capture right" }).click();
  await expect(page.locator("#pose-live-status")).toContainText("Registration was cancelled after 3 face mismatches");
  await expect(page.locator('.pose-item[data-pose="right"]')).toHaveClass(/is-rejected/);
  await expect(page.getByRole("button", { name: "Restart registration" })).toBeVisible();
});
