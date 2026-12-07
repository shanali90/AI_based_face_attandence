(() => {
  "use strict";

  const TOKEN_STORAGE_KEY = "presence_kiosk_token";
  const SUMMARY_REFRESH_MS = 30000;
  const TARGET_INTERVAL_MS = 200; // ~5 fps
  const SLOW_INTERVAL_MS = 1000; // adaptive floor down to ~1 fps on slower CPUs
  const VERIFIED_DISPLAY_MS = 4000;
  const COOLDOWN_MS = 1500;
  const RING_RADIUS = 27;
  const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

  const body = document.body;
  const isMockMode = body.dataset.mockMode === "1";
  const initialMockState = body.dataset.mockState || "no_face";
  const streakRequired = Math.max(1, Number(body.dataset.streakRequired || 3));
  const defaultLivenessTimeout = Math.max(1, Number(body.dataset.livenessTimeout || 6));
  const maxCaptureDimension = Math.max(160, Number(body.dataset.maxDimension || 640));

  // DOM References
  const setupView = document.getElementById("kiosk-setup-view");
  const terminalView = document.getElementById("kiosk-terminal-view");
  const setupForm = document.getElementById("kiosk-setup-form");
  const tokenInput = document.getElementById("kiosk-token-input");
  const tokenError = document.getElementById("kiosk-token-error");
  const tokenErrorText = document.getElementById("kiosk-token-error-text");
  const setupAlert = document.getElementById("setup-alert");
  const setupAlertText = document.getElementById("setup-alert-text");
  const connectBtn = document.getElementById("kiosk-connect-btn");
  const connectLabel = document.getElementById("kiosk-connect-label");

  const connPill = document.getElementById("kiosk-conn-pill");
  const fullscreenBtn = document.getElementById("kiosk-fullscreen-btn");
  const fullscreenLabel = document.getElementById("kiosk-fullscreen-label");
  const disconnectBtn = document.getElementById("kiosk-disconnect-btn");

  const cameraStage = document.getElementById("camera-stage");
  const videoEl = document.getElementById("kiosk-video");
  const mockCanvas = document.getElementById("kiosk-mock-canvas");
  const faceOverlay = document.getElementById("face-overlay");
  const cameraErrorEl = document.getElementById("camera-error");
  const cameraErrorTitle = document.getElementById("camera-error-title");
  const cameraErrorCopy = document.getElementById("camera-error-copy");
  const cameraRetryBtn = document.getElementById("camera-retry-btn");
  const cameraLoopMeta = document.getElementById("camera-loop-meta");

  const statusCard = document.getElementById("status-card");
  const statusBadge = document.getElementById("status-badge");
  const statusBadgeText = document.getElementById("status-badge-text");
  const statusMetaCode = document.getElementById("status-meta-code");
  const statusHeadline = document.getElementById("status-headline");
  const statusInstruction = document.getElementById("status-instruction");
  const statusSubdetail = document.getElementById("status-subdetail");

  const streakRow = document.getElementById("streak-row");
  const streakDots = document.getElementById("streak-dots");
  const streakLabel = document.getElementById("streak-label");

  const challengeBox = document.getElementById("challenge-box");
  const glyphTurnLeft = document.getElementById("glyph-turn-left");
  const glyphTurnRight = document.getElementById("glyph-turn-right");
  const glyphBlink = document.getElementById("glyph-blink");
  const challengeTitle = document.getElementById("challenge-title");
  const challengeCaption = document.getElementById("challenge-caption");
  const ringProgress = document.getElementById("ring-progress");
  const ringSeconds = document.getElementById("ring-seconds");

  const outcomeBox = document.getElementById("outcome-box");
  const outcomePrimary = document.getElementById("outcome-primary");
  const outcomeBadge = document.getElementById("outcome-badge");
  const outcomeBadgeText = document.getElementById("outcome-badge-text");
  const outcomeNote = document.getElementById("outcome-note");

  const liveRegion = document.getElementById("kiosk-live-region");
  const clockTimeEl = document.getElementById("kiosk-clock-time");
  const clockDateEl = document.getElementById("kiosk-clock-date");
  const todayPresentEl = document.getElementById("today-present");
  const todayLateEl = document.getElementById("today-late");
  const todayNotInEl = document.getElementById("today-not-in");

  // Runtime state
  const sessionId =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : "kiosk-" + Math.random().toString(36).slice(2) + "-" + Date.now().toString(36);

  let csrfToken = null;
  let mediaStream = null;
  let captureCanvas = null;
  let captureCtx = null;

  let loopTimerId = null;
  let summaryTimerId = null;
  let ringAnimId = null;
  let cooldownTimerId = null;
  let inFlight = false;
  let isConnected = false;
  let isCoolingDown = false;
  let activeChallengeNonce = null;
  let activeChallengeDeadlineMs = null;
  let activeChallengeDurationMs = defaultLivenessTimeout * 1000;
  let currentIntervalMs = TARGET_INTERVAL_MS;
  let networkFailures = 0;
  let lastAnnouncement = "";

  // Date formatter locked to Asia/Karachi; clock and times use shared window.PresenceTime.
  const dateFmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Karachi",
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
  });

  function updateClock() {
    const now = new Date();
    if (clockTimeEl) {
      clockTimeEl.textContent = window.PresenceTime.formatTime(now, { seconds: true, empty: "--:--:--" });
    }
    if (clockDateEl) clockDateEl.textContent = dateFmt.format(now) + " · PKT";
  }

  function formatIsoTime(isoStr) {
    if (!isoStr) return "";
    return window.PresenceTime.formatTime(isoStr, { seconds: false, empty: "" });
  }

  function announce(message) {
    if (!liveRegion || !message || message === lastAnnouncement) return;
    lastAnnouncement = message;
    liveRegion.textContent = message;
  }

  function setConnectionPill(label, toneClass) {
    if (!connPill) return;
    connPill.textContent = label;
    connPill.className = "k-pill" + (toneClass ? " " + toneClass : "");
  }

  function setStatusTone(tone) {
    if (statusCard) {
      statusCard.classList.remove("tone-ok", "tone-challenge", "tone-bad");
      if (tone === "ok") statusCard.classList.add("tone-ok");
      if (tone === "challenge") statusCard.classList.add("tone-challenge");
      if (tone === "bad") statusCard.classList.add("tone-bad");
    }
    if (faceOverlay) {
      faceOverlay.classList.remove("tone-accent", "tone-ok", "tone-challenge", "tone-bad");
      if (tone === "ok") faceOverlay.classList.add("tone-ok");
      else if (tone === "challenge") faceOverlay.classList.add("tone-challenge");
      else if (tone === "bad") faceOverlay.classList.add("tone-bad");
      else faceOverlay.classList.add("tone-accent");
    }
  }

  function setStatusBadge(label, variant) {
    if (!statusBadge || !statusBadgeText) return;
    statusBadgeText.textContent = label;
    statusBadge.className = "badge " + (variant || "badge-accent");
  }

  function positionFaceOverlay(bbox, { mirrored }) {
    if (!faceOverlay || !cameraStage) return;
    if (!bbox || typeof bbox.x !== "number") {
      faceOverlay.classList.remove("is-active");
      faceOverlay.style.left = "28%";
      faceOverlay.style.top = "16%";
      faceOverlay.style.width = "44%";
      faceOverlay.style.height = "68%";
      return;
    }

    const stageRect = cameraStage.getBoundingClientRect();
    const stageW = stageRect.width || 640;
    const stageH = stageRect.height || 480;
    const srcW = isMockMode ? 640 : videoEl && videoEl.videoWidth ? videoEl.videoWidth : 640;
    const srcH = isMockMode ? 480 : videoEl && videoEl.videoHeight ? videoEl.videoHeight : 480;

    // Match object-fit: cover geometry
    const scale = Math.max(stageW / srcW, stageH / srcH);
    const renderedW = srcW * scale;
    const renderedH = srcH * scale;
    const offsetX = (stageW - renderedW) / 2;
    const offsetY = (stageH - renderedH) / 2;

    const normX = mirrored ? 1 - bbox.x - bbox.w : bbox.x;
    const leftPx = Math.max(8, Math.min(stageW - 48, offsetX + normX * renderedW));
    const topPx = Math.max(8, Math.min(stageH - 48, offsetY + bbox.y * renderedH));
    const widthPx = Math.max(40, Math.min(stageW - leftPx - 8, bbox.w * renderedW));
    const heightPx = Math.max(40, Math.min(stageH - topPx - 8, bbox.h * renderedH));

    faceOverlay.style.left = Math.round(leftPx) + "px";
    faceOverlay.style.top = Math.round(topPx) + "px";
    faceOverlay.style.width = Math.round(widthPx) + "px";
    faceOverlay.style.height = Math.round(heightPx) + "px";
    faceOverlay.classList.add("is-active");
  }

  function stopRingAnimation() {
    if (ringAnimId !== null) {
      cancelAnimationFrame(ringAnimId);
      ringAnimId = null;
    }
  }

  function startRingAnimation(deadlineIso, durationSeconds) {
    stopRingAnimation();
    if (!ringProgress || !ringSeconds) return;

    ringProgress.style.strokeDasharray = String(RING_CIRCUMFERENCE);
    const parsedDeadline = deadlineIso ? new Date(deadlineIso).getTime() : NaN;
    const totalMs = Math.max(1000, (durationSeconds || defaultLivenessTimeout) * 1000);
    activeChallengeDurationMs = totalMs;
    activeChallengeDeadlineMs = Number.isNaN(parsedDeadline) ? Date.now() + totalMs : parsedDeadline;

    function tick() {
      const remainingMs = Math.max(0, activeChallengeDeadlineMs - Date.now());
      const ratio = Math.max(0, Math.min(1, remainingMs / activeChallengeDurationMs));
      ringProgress.style.strokeDashoffset = String(RING_CIRCUMFERENCE * (1 - ratio));
      ringSeconds.textContent = Math.ceil(remainingMs / 1000) + "s";

      if (remainingMs > 0 && !challengeBox.hidden) {
        ringAnimId = requestAnimationFrame(tick);
      }
    }
    tick();
  }

  function resetDynamicSubcards() {
    streakRow.hidden = true;
    challengeBox.hidden = true;
    outcomeBox.hidden = true;
    statusSubdetail.hidden = true;
    statusSubdetail.textContent = "";
    outcomeBox.classList.remove("is-ok", "is-unknown");
    outcomeBadge.hidden = true;
    stopRingAnimation();
  }

  function renderStreakDots(filled, total) {
    if (!streakDots || !streakLabel) return;
    streakDots.textContent = "";
    const count = Math.max(1, total);
    for (let i = 0; i < count; i += 1) {
      const dot = document.createElement("span");
      dot.className = "streak-dot" + (i < filled ? " is-filled" : "");
      streakDots.appendChild(dot);
    }
    streakLabel.textContent = filled + "/" + count;
  }

  function renderState(payload) {
    const state = (payload && payload.state) || "no_face";
    const mirrored = !isMockMode;
    resetDynamicSubcards();
    positionFaceOverlay(payload && payload.bbox, { mirrored });
    statusMetaCode.textContent = state.toUpperCase();

    if (state === "no_face") {
      activeChallengeNonce = null;
      setStatusTone("accent");
      setStatusBadge("Waiting", "badge-accent");
      statusHeadline.textContent = "Step into view";
      statusInstruction.textContent = "Position your face inside the corner brackets to begin.";
      announce("Ready. Step into view.");
      return;
    }

    if (state === "multiple_faces") {
      activeChallengeNonce = null;
      setStatusTone("bad");
      setStatusBadge("Multiple Faces", "badge-absent");
      statusHeadline.textContent = "One person at a time";
      statusInstruction.textContent = "Step forward individually so only one face is in view.";
      announce("Multiple faces detected. One person at a time.");
      return;
    }

    if (state === "scanning") {
      activeChallengeNonce = null;
      const streak = Number(payload.streak || 1);
      const req = Number(payload.required || streakRequired);
      setStatusTone("accent");
      setStatusBadge("Confirming", "badge-accent");
      statusHeadline.textContent = "Hold steady";
      statusInstruction.textContent =
        payload.user && payload.user.name
          ? "Matching " + payload.user.name + " across consecutive frames."
          : "Matching your face across consecutive frames.";
      renderStreakDots(streak, req);
      streakRow.hidden = false;
      announce("Scanning, match " + streak + " of " + req);
      return;
    }

    if (state === "challenge") {
      const ch = payload.challenge || {};
      const chType = ch.type || "turn_left";
      activeChallengeNonce = ch.nonce || null;

      let instructionText = "Turn your head left";
      if (chType === "turn_right") instructionText = "Turn your head right";
      else if (chType === "blink") instructionText = "Blink twice";

      setStatusTone("challenge");
      setStatusBadge("Liveness Check", "badge-late");
      statusHeadline.textContent = instructionText;
      statusInstruction.textContent =
        payload.user && payload.user.name
          ? "Confirming live presence for " + payload.user.name + "."
          : "Complete the movement before the timer ends.";

      if (glyphTurnLeft) glyphTurnLeft.hidden = chType === "turn_right" || chType === "blink";
      if (glyphTurnRight) glyphTurnRight.hidden = chType !== "turn_right";
      if (glyphBlink) glyphBlink.hidden = chType !== "blink";
      challengeTitle.textContent =
        chType === "turn_right"
          ? "Look right once"
          : chType === "blink"
          ? "Blink twice naturally"
          : "Look left once";
      challengeCaption.textContent =
        chType === "blink"
          ? "Look straight ahead into the camera"
          : "Turn smoothly while keeping your face inside the frame";

      challengeBox.hidden = false;
      startRingAnimation(ch.deadline, Number(ch.expires_in_seconds || defaultLivenessTimeout));
      announce("Liveness check: " + instructionText);
      return;
    }

    if (state === "verified") {
      activeChallengeNonce = null;
      const personName = payload.name || (payload.user && payload.user.name) || "Employee";
      const recStatus = payload.status === "late" ? "late" : "present";
      const timeStr = formatIsoTime(payload.time || payload.check_out || payload.check_in);
      const verb = payload.action === "check_out" ? "Checked out" : "Checked in";

      setStatusTone("ok");
      setStatusBadge("Verified", "badge-present");
      statusHeadline.textContent = personName;
      statusInstruction.textContent = verb + " at " + (timeStr || "now") + ".";

      outcomeBox.classList.add("is-ok");
      outcomePrimary.textContent = verb + " · " + (timeStr || "--:--");
      outcomeBadge.className = "badge " + (recStatus === "late" ? "badge-late" : "badge-present");
      outcomeBadgeText.textContent = recStatus === "late" ? "Late" : "Present";
      outcomeBadge.hidden = false;
      outcomeNote.textContent = "Attendance recorded for " + (payload.date || "today") + ". Clearing screen in 4s.";
      outcomeBox.hidden = false;

      announce(personName + " verified. " + verb + " at " + timeStr + ". Status " + recStatus);
      return;
    }

    if (state === "already_marked") {
      activeChallengeNonce = null;
      const personName = payload.name || (payload.user && payload.user.name) || "Employee";
      const inTime = formatIsoTime(payload.check_in);
      const outTime = formatIsoTime(payload.check_out);
      let msg = "Already checked in" + (inTime ? " at " + inTime : "");
      if (outTime) {
        msg = "Checked in " + inTime + " · Checked out " + outTime;
      }

      setStatusTone("ok");
      setStatusBadge("Already Marked", "badge-present");
      statusHeadline.textContent = msg;
      statusInstruction.textContent = personName + " — your attendance for today is already recorded.";

      outcomeBox.classList.add("is-ok");
      outcomePrimary.textContent = msg;
      if (payload.status) {
        const badgeCls = payload.status === "late" ? "badge-late" : "badge-present";
        outcomeBadge.className = "badge " + badgeCls;
        outcomeBadgeText.textContent = payload.status === "late" ? "Late" : "Present";
        outcomeBadge.hidden = false;
      }
      outcomeNote.textContent = "No duplicate attendance entry was created.";
      outcomeBox.hidden = false;

      announce(personName + ". " + msg);
      return;
    }

    if (state === "unknown") {
      activeChallengeNonce = null;
      setStatusTone("bad");
      setStatusBadge("Unrecognized", "badge-absent");
      statusHeadline.textContent = "Face not recognized. Please see an admin.";
      statusInstruction.textContent = "No matching enrolled profile was found for this frame.";

      outcomeBox.classList.add("is-unknown");
      outcomePrimary.textContent = "No matching profile found";
      outcomeNote.textContent = "No image was saved. An administrator can assist or record attendance manually.";
      outcomeBox.hidden = false;

      announce("Face not recognized. Please see an admin.");
      return;
    }

    if (state === "liveness_failed") {
      activeChallengeNonce = null;
      setStatusTone("bad");
      setStatusBadge("Try Again", "badge-absent");
      statusHeadline.textContent = "Verification failed. Try again.";
      statusInstruction.textContent = "Hold steady in good light and follow the head or blink cue.";
      if (payload.detail) {
        statusSubdetail.textContent = payload.detail;
        statusSubdetail.hidden = false;
      }
      announce("Verification failed. Try again.");
      return;
    }

    if (state === "rate_limited") {
      activeChallengeNonce = null;
      setStatusTone("accent");
      setStatusBadge("Pausing", "badge-accent");
      statusHeadline.textContent = "Stepping back briefly";
      statusInstruction.textContent = "Terminal rate limit reached — resuming automatically.";
      return;
    }

    if (state === "reconnecting") {
      setStatusTone("challenge");
      setStatusBadge("Reconnecting", "badge-late");
      statusHeadline.textContent = "Reconnecting";
      statusInstruction.textContent = "Network connection lost. Retrying automatically...";
      announce("Connection lost. Reconnecting.");
      return;
    }

    if (state === "cooldown") {
      activeChallengeNonce = null;
      setStatusTone("accent");
      setStatusBadge("Next Person", "badge-accent");
      statusHeadline.textContent = "Ready for next person";
      statusInstruction.textContent = "Please step clear before the next scan begins.";
      return;
    }
  }

  function showSetupView(alertMessage) {
    isConnected = false;
    stopAllLoops();
    stopCameraStream();
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);

    terminalView.hidden = true;
    setupView.hidden = false;
    fullscreenBtn.hidden = true;
    disconnectBtn.hidden = true;
    setConnectionPill("Not connected", "");

    if (alertMessage) {
      setupAlertText.textContent = alertMessage;
      setupAlert.hidden = false;
    } else {
      setupAlert.hidden = true;
      setupAlertText.textContent = "";
    }
    if (tokenInput) {
      tokenInput.value = "";
      tokenInput.focus();
    }
  }

  function showTerminalView() {
    isConnected = true;
    setupView.hidden = true;
    terminalView.hidden = false;
    fullscreenBtn.hidden = !document.fullscreenEnabled;
    disconnectBtn.hidden = isMockMode;
    setConnectionPill(isMockMode ? "Mock Terminal" : "Connected", "k-pill-ok");
  }

  function getStoredToken() {
    return sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
  }

  async function ensureCsrfToken(forceRefresh = false) {
    if (csrfToken && !forceRefresh) return csrfToken;
    const resp = await fetch("/auth/csrf-token", { credentials: "same-origin" });
    if (!resp.ok) {
      throw new Error("Unable to fetch CSRF token");
    }
    const data = await resp.json();
    csrfToken = data.csrf_token;
    return csrfToken;
  }

  async function fetchSummary(token) {
    const resp = await fetch("/api/kiosk/summary", {
      method: "GET",
      headers: { "X-Kiosk-Token": token },
      credentials: "same-origin",
    });
    if (resp.status === 401) {
      return { unauthorized: true };
    }
    const headerFormat = resp.headers.get("X-Time-Format");
    if (headerFormat && window.PresenceTime) {
      window.PresenceTime.setFormat(headerFormat);
      updateClock();
    }
    if (!resp.ok) {
      throw new Error("Summary HTTP " + resp.status);
    }
    const data = await resp.json();
    if (todayPresentEl) todayPresentEl.textContent = String(data.present ?? 0);
    if (todayLateEl) todayLateEl.textContent = String(data.late ?? 0);
    if (todayNotInEl) todayNotInEl.textContent = String(data.not_yet_in ?? 0);
    return { unauthorized: false };
  }

  function showCameraError(title, message) {
    if (!cameraErrorEl) return;
    cameraErrorTitle.textContent = title;
    cameraErrorCopy.textContent = message;
    cameraErrorEl.hidden = false;
    if (cameraLoopMeta) cameraLoopMeta.textContent = "Camera unavailable";
  }

  function hideCameraError() {
    if (cameraErrorEl) cameraErrorEl.hidden = true;
  }

  function stopCameraStream() {
    if (mediaStream) {
      mediaStream.getTracks().forEach((track) => track.stop());
      mediaStream = null;
    }
    if (videoEl) {
      videoEl.srcObject = null;
    }
  }

  async function startCamera() {
    hideCameraError();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showCameraError(
        "Browser camera API unavailable",
        "Open this page over HTTPS (or localhost) in a modern browser with camera support."
      );
      return false;
    }
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        video: {
          facingMode: "user",
          width: { ideal: 640 },
          height: { ideal: 480 },
        },
        audio: false,
      });
      videoEl.srcObject = mediaStream;
      await videoEl.play();
      if (!captureCanvas) {
        captureCanvas = document.createElement("canvas");
        captureCtx = captureCanvas.getContext("2d");
      }
      return true;
    } catch (err) {
      const name = err && err.name ? err.name : "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        showCameraError(
          "Camera permission denied",
          "Allow camera access in your browser address bar settings, then press Retry Camera."
        );
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        showCameraError(
          "No camera found",
          "Connect a webcam to this device or verify it is enabled in system settings."
        );
      } else if (name === "NotReadableError" || name === "AbortError" || name === "TrackStartError") {
        showCameraError(
          "Camera is in use",
          "Close any other app or tab using the webcam, then press Retry Camera."
        );
      } else {
        showCameraError(
          "Unable to start camera",
          "Check webcam permissions and hardware connection, then press Retry Camera."
        );
      }
      return false;
    }
  }

  function captureJpegBlob() {
    return new Promise((resolve) => {
      if (!videoEl || !captureCanvas || !captureCtx || videoEl.readyState < 2) {
        resolve(null);
        return;
      }
      const vw = videoEl.videoWidth || 640;
      const vh = videoEl.videoHeight || 480;
      const longest = Math.max(vw, vh);
      const scale = longest > maxCaptureDimension ? maxCaptureDimension / longest : 1;
      const w = Math.max(1, Math.round(vw * scale));
      const h = Math.max(1, Math.round(vh * scale));

      if (captureCanvas.width !== w || captureCanvas.height !== h) {
        captureCanvas.width = w;
        captureCanvas.height = h;
      }
      // Capture unmirrored camera coordinates so yaw direction matches server InsightFace model.
      captureCtx.drawImage(videoEl, 0, 0, w, h);
      captureCanvas.toBlob((blob) => resolve(blob), "image/jpeg", 0.7);
    });
  }

  function scheduleNextFrame(delayMs) {
    if (!isConnected || isMockMode) return;
    if (loopTimerId !== null) {
      clearTimeout(loopTimerId);
    }
    loopTimerId = setTimeout(runRecognitionTick, delayMs);
  }

  function stopAllLoops() {
    if (loopTimerId !== null) {
      clearTimeout(loopTimerId);
      loopTimerId = null;
    }
    if (summaryTimerId !== null) {
      clearInterval(summaryTimerId);
      summaryTimerId = null;
    }
    if (cooldownTimerId !== null) {
      clearTimeout(cooldownTimerId);
      cooldownTimerId = null;
    }
    stopRingAnimation();
    inFlight = false;
    isCoolingDown = false;
  }

  async function runRecognitionTick() {
    if (!isConnected || isMockMode || document.hidden || inFlight || isCoolingDown) {
      return;
    }
    const token = getStoredToken();
    if (!token) {
      showSetupView("Your kiosk session was cleared. Enter a kiosk token to reconnect.");
      return;
    }

    const blob = await captureJpegBlob();
    if (!blob) {
      scheduleNextFrame(TARGET_INTERVAL_MS);
      return;
    }

    inFlight = true;
    const t0 = performance.now();
    let nextDelay = currentIntervalMs;

    try {
      const csrf = await ensureCsrfToken();
      const form = new FormData();
      form.append("frame", blob, "frame.jpg");

      const headers = {
        "X-Kiosk-Token": token,
        "X-CSRFToken": csrf,
        "X-Kiosk-Session": sessionId,
      };
      if (activeChallengeNonce) {
        headers["X-Challenge-Nonce"] = activeChallengeNonce;
      }

      const resp = await fetch("/api/recognize", {
        method: "POST",
        headers,
        body: form,
        credentials: "same-origin",
      });

      const rtt = performance.now() - t0;
      if (rtt > 220) {
        currentIntervalMs = Math.min(SLOW_INTERVAL_MS, Math.round(rtt * 1.1));
      } else {
        currentIntervalMs = TARGET_INTERVAL_MS;
      }

      if (resp.status === 401) {
        showSetupView("Kiosk token was rejected or revoked (401). Please reconnect this device.");
        return;
      }

      if (resp.status === 400) {
        const errData = await resp.json().catch(() => ({}));
        if (errData.error && errData.error.toLowerCase().includes("csrf")) {
          await ensureCsrfToken(true);
        }
        nextDelay = currentIntervalMs;
        scheduleNextFrame(nextDelay);
        return;
      }

      if (resp.status === 429) {
        const rlData = await resp.json().catch(() => ({}));
        const retrySec = Number(resp.headers.get("Retry-After") || rlData.retry_after || 2);
        renderState({ state: "rate_limited" });
        setConnectionPill("Paused", "k-pill-late");
        if (cameraLoopMeta) cameraLoopMeta.textContent = "Backing off (" + retrySec + "s)";
        scheduleNextFrame(Math.max(1500, retrySec * 1000));
        return;
      }

      if (resp.status >= 500) {
        throw new Error("Server error " + resp.status);
      }

      const data = await resp.json();
      networkFailures = 0;
      setConnectionPill("Connected", "k-pill-ok");
      const effectiveCycleMs = Math.max(currentIntervalMs, rtt);
      const fpsText = (1000 / Math.max(1, effectiveCycleMs)).toFixed(1) + " fps";
      if (cameraLoopMeta) cameraLoopMeta.textContent = "Live · " + fpsText;

      renderState(data);

      if (data.state === "verified" || data.state === "already_marked") {
        if (data.state === "verified") {
          fetchSummary(token).catch(() => {});
        }
        isCoolingDown = true;
        cooldownTimerId = setTimeout(() => {
          renderState({ state: "cooldown" });
          cooldownTimerId = setTimeout(() => {
            isCoolingDown = false;
            renderState({ state: "no_face" });
            scheduleNextFrame(TARGET_INTERVAL_MS);
          }, COOLDOWN_MS);
        }, VERIFIED_DISPLAY_MS);
        return;
      }

      nextDelay = currentIntervalMs;
    } catch (_err) {
      networkFailures += 1;
      const backoffMs = Math.min(10000, 1000 * Math.pow(2, Math.min(networkFailures - 1, 3)));
      setConnectionPill("Reconnecting", "k-pill-late");
      renderState({ state: "reconnecting" });
      if (cameraLoopMeta) {
        cameraLoopMeta.textContent = "Reconnecting (" + Math.round(backoffMs / 1000) + "s backoff)";
      }
      nextDelay = backoffMs;
    } finally {
      inFlight = false;
    }

    scheduleNextFrame(nextDelay);
  }

  async function connectWithToken(rawToken) {
    const cleanToken = (rawToken || "").trim();
    if (!cleanToken) {
      tokenInput.setAttribute("aria-invalid", "true");
      tokenErrorText.textContent = "Enter a valid kiosk token.";
      tokenError.hidden = false;
      tokenInput.focus();
      return;
    }

    tokenInput.removeAttribute("aria-invalid");
    tokenError.hidden = true;
    setupAlert.hidden = true;
    connectBtn.disabled = true;
    connectLabel.textContent = "Verifying...";

    try {
      const check = await fetchSummary(cleanToken);
      if (check.unauthorized) {
        showSetupView("Kiosk token was rejected (401). Verify the token is active and try again.");
        return;
      }

      sessionStorage.setItem(TOKEN_STORAGE_KEY, cleanToken);
      await ensureCsrfToken(true);
      showTerminalView();
      renderState({ state: "no_face" });

      const camOk = await startCamera();
      if (camOk && !document.hidden) {
        scheduleNextFrame(TARGET_INTERVAL_MS);
      }
      summaryTimerId = setInterval(() => {
        if (!document.hidden && isConnected) {
          fetchSummary(getStoredToken())
            .then((res) => {
              if (res && res.unauthorized) {
                showSetupView("Kiosk token was revoked (401). Please reconnect.");
              }
            })
            .catch(() => {});
        }
      }, SUMMARY_REFRESH_MS);
    } catch (_err) {
      showSetupView("Could not reach the server. Check network connectivity and try again.");
    } finally {
      connectBtn.disabled = false;
      connectLabel.textContent = "Connect Kiosk";
    }
  }

  // --- Dev-Only Mock Mode (?mock=1) ---
  const MOCK_PAYLOADS = {
    no_face: { state: "no_face", faces_detected: 0 },
    multiple_faces: {
      state: "multiple_faces",
      faces_detected: 2,
      bbox: { x: 0.24, y: 0.18, w: 0.36, h: 0.54 },
    },
    scanning: {
      state: "scanning",
      streak: 2,
      required: streakRequired,
      progress: "2/" + streakRequired,
      user: { id: 14, name: "Ayesha Siddiqui", employee_id: "EMP-014" },
      score: 0.78,
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    challenge: {
      state: "challenge",
      challenge: {
        type: "turn_left",
        nonce: "mock-nonce-left",
        deadline: new Date(Date.now() + 5000).toISOString(),
        expires_in_seconds: 5,
      },
      user: { id: 14, name: "Ayesha Siddiqui", employee_id: "EMP-014" },
      bbox: { x: 0.27, y: 0.18, w: 0.38, h: 0.58 },
    },
    challenge_right: {
      state: "challenge",
      challenge: {
        type: "turn_right",
        nonce: "mock-nonce-right",
        deadline: new Date(Date.now() + 5000).toISOString(),
        expires_in_seconds: 5,
      },
      user: { id: 14, name: "Ayesha Siddiqui", employee_id: "EMP-014" },
      bbox: { x: 0.35, y: 0.18, w: 0.38, h: 0.58 },
    },
    challenge_blink: {
      state: "challenge",
      challenge: {
        type: "blink",
        nonce: "mock-nonce-blink",
        deadline: new Date(Date.now() + 5000).toISOString(),
        expires_in_seconds: 5,
      },
      user: { id: 14, name: "Ayesha Siddiqui", employee_id: "EMP-014" },
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    verified: {
      state: "verified",
      action: "check_in",
      name: "Ayesha Siddiqui",
      user: { id: 14, name: "Ayesha Siddiqui", employee_id: "EMP-014" },
      status: "present",
      time: "2026-12-04T09:04:12+05:00",
      check_in: "2026-12-04T09:04:12+05:00",
      date: "2026-12-04",
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    verified_late: {
      state: "verified",
      action: "check_in",
      name: "Bilal Ahmed",
      user: { id: 29, name: "Bilal Ahmed", employee_id: "EMP-029" },
      status: "late",
      time: "2026-12-04T09:24:05+05:00",
      check_in: "2026-12-04T09:24:05+05:00",
      date: "2026-12-04",
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    already_marked: {
      state: "already_marked",
      name: "Bilal Ahmed",
      user: { id: 29, name: "Bilal Ahmed", employee_id: "EMP-029" },
      status: "late",
      date: "2026-12-04",
      check_in: "2026-12-04T09:12:00+05:00",
      check_out: null,
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    unknown: {
      state: "unknown",
      best_score: 0.24,
      alert: "Unregistered face detected.",
      bbox: { x: 0.32, y: 0.20, w: 0.36, h: 0.54 },
    },
    liveness_failed: {
      state: "liveness_failed",
      reason: "timeout",
      detail: "Liveness challenge timed out after 6s.",
      bbox: { x: 0.31, y: 0.18, w: 0.38, h: 0.58 },
    },
    rate_limited: {
      state: "rate_limited",
      retry_after: 2,
    },
    reconnecting: {
      state: "reconnecting",
    },
  };

  function drawMockCanvas(stateKey, payload) {
    if (!mockCanvas) return;
    const ctx = mockCanvas.getContext("2d");
    const w = mockCanvas.width;
    const h = mockCanvas.height;

    ctx.fillStyle = "#0B0E10";
    ctx.fillRect(0, 0, w, h);

    // Subtle calibration gridlines (editorial, no neon glow)
    ctx.strokeStyle = "#171C20";
    ctx.lineWidth = 1;
    for (let x = 80; x < w; x += 80) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
    for (let y = 80; y < h; y += 80) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }

    const bbox = payload && payload.bbox;
    if (bbox) {
      const cx = (bbox.x + bbox.w / 2) * w;
      const cy = (bbox.y + bbox.h / 2) * h;
      const rx = (bbox.w * w) * 0.36;
      const ry = (bbox.h * h) * 0.42;

      // Head silhouette
      ctx.fillStyle = "#1E2529";
      ctx.strokeStyle = "#3A444B";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      // Shoulders
      ctx.beginPath();
      ctx.ellipse(cx, cy + ry * 1.48, rx * 1.65, ry * 0.72, 0, Math.PI, Math.PI * 2);
      ctx.fill();

      // Facial feature cues for pose/blink preview
      const yawOffset = stateKey === "challenge" ? -16 : stateKey === "challenge_right" ? 16 : 0;
      const eyeOpen = stateKey === "challenge_blink" ? 1.5 : 4.5;
      ctx.fillStyle = "#A9AFB5";
      ctx.beginPath();
      ctx.ellipse(cx - rx * 0.34 + yawOffset, cy - ry * 0.14, 7, eyeOpen, 0, 0, Math.PI * 2);
      ctx.ellipse(cx + rx * 0.34 + yawOffset, cy - ry * 0.14, 7, eyeOpen, 0, 0, Math.PI * 2);
      ctx.fill();

      if (stateKey === "multiple_faces") {
        ctx.fillStyle = "#171C20";
        ctx.beginPath();
        ctx.ellipse(w * 0.78, h * 0.50, 56, 72, 0, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    ctx.fillStyle = "#A9AFB5";
    ctx.font = "600 13px 'JetBrains Mono', monospace";
    ctx.fillText("MOCK CAMERA STREAM · 640x480", 20, 32);
  }

  function applyMockState(stateKey) {
    if (stateKey === "setup") {
      showSetupView("");
      setConnectionPill("Mock Setup", "k-pill-accent");
      document.querySelectorAll("#mock-toolbar [data-mock-state]").forEach((btn) => {
        btn.classList.toggle("is-active", btn.getAttribute("data-mock-state") === "setup");
      });
      return;
    }
    if (terminalView.hidden) {
      showTerminalView();
    }
    const key = MOCK_PAYLOADS[stateKey] ? stateKey : "no_face";
    const base = MOCK_PAYLOADS[key];
    const payload = JSON.parse(JSON.stringify(base));
    if (payload.challenge) {
      payload.challenge.deadline = new Date(Date.now() + 5000).toISOString();
    }

    drawMockCanvas(key, payload);
    renderState(payload);

    if (key === "rate_limited") {
      setConnectionPill("Paused", "k-pill-late");
    } else if (key === "reconnecting") {
      setConnectionPill("Reconnecting", "k-pill-late");
    } else {
      setConnectionPill("Mock Terminal", "k-pill-ok");
    }

    document.querySelectorAll("#mock-toolbar [data-mock-state]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.getAttribute("data-mock-state") === key);
    });
  }

  function initMockMode() {
    videoEl.hidden = true;
    mockCanvas.hidden = false;
    showTerminalView();

    if (todayPresentEl) todayPresentEl.textContent = "24";
    if (todayLateEl) todayLateEl.textContent = "3";
    if (todayNotInEl) todayNotInEl.textContent = "5";
    if (cameraLoopMeta) cameraLoopMeta.textContent = "Mock replay · 5.0 fps";

    document.querySelectorAll("#mock-toolbar [data-mock-state]").forEach((btn) => {
      btn.addEventListener("click", () => {
        applyMockState(btn.getAttribute("data-mock-state") || "no_face");
      });
    });

    applyMockState(initialMockState);
    window.addEventListener("resize", () => {
      const activeBtn = document.querySelector(".mock-btn.is-active");
      const currentKey = activeBtn ? activeBtn.getAttribute("data-mock-state") : initialMockState;
      applyMockState(currentKey || "no_face");
    });
  }

  // Event Listeners
  if (setupForm) {
    setupForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      connectWithToken(tokenInput ? tokenInput.value : "");
    });
  }

  if (disconnectBtn) {
    disconnectBtn.addEventListener("click", () => {
      showSetupView("");
    });
  }

  if (cameraRetryBtn) {
    cameraRetryBtn.addEventListener("click", async () => {
      const ok = await startCamera();
      if (ok && isConnected && !document.hidden) {
        scheduleNextFrame(TARGET_INTERVAL_MS);
      }
    });
  }

  if (fullscreenBtn) {
    fullscreenBtn.addEventListener("click", async () => {
      try {
        if (!document.fullscreenElement) {
          await document.documentElement.requestFullscreen();
          fullscreenBtn.setAttribute("aria-pressed", "true");
          if (fullscreenLabel) fullscreenLabel.textContent = "Exit Fullscreen";
        } else {
          await document.exitFullscreen();
          fullscreenBtn.setAttribute("aria-pressed", "false");
          if (fullscreenLabel) fullscreenLabel.textContent = "Fullscreen";
        }
      } catch (_err) {
        // Ignore fullscreen denials safely
      }
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (!isConnected || isMockMode) return;
    if (document.hidden) {
      if (loopTimerId !== null) {
        clearTimeout(loopTimerId);
        loopTimerId = null;
      }
      if (cameraLoopMeta) cameraLoopMeta.textContent = "Paused (tab hidden)";
    } else if (!isCoolingDown) {
      if (cameraLoopMeta) cameraLoopMeta.textContent = "Resuming...";
      scheduleNextFrame(TARGET_INTERVAL_MS);
    }
  });

  // Boot
  updateClock();
  setInterval(updateClock, 1000);

  if (isMockMode) {
    initMockMode();
  } else {
    const existingToken = getStoredToken();
    if (existingToken) {
      connectWithToken(existingToken);
    } else {
      showSetupView("");
    }
  }
})();
