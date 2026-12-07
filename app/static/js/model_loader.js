(() => {
  "use strict";

  const STATUS_URL = "/api/model-status";
  const RETRY_URL = "/api/model-retry";
  const CSRF_URL = "/auth/csrf-token";
  const POLL_INTERVAL_MS = 1500;
  const READY_HOLD_MS = 1200;
  const FADE_DURATION_MS = 250;
  const STEP_ORDER = ["checking", "downloading", "loading"];

  const overlay = document.getElementById("model-loader-overlay");
  if (!overlay) return;

  const progressEl = document.getElementById("model-loader-progress");
  const bytesEl = document.getElementById("model-loader-bytes");
  const percentEl = document.getElementById("model-loader-percent");
  const readyEl = document.getElementById("model-loader-ready");
  const errorEl = document.getElementById("model-loader-error");
  const errorMsgEl = document.getElementById("model-loader-error-message");
  const errorHintEl = document.getElementById("model-loader-error-hint");
  const retryBtn = document.getElementById("model-loader-retry");
  const liveEl = document.getElementById("model-loader-live");

  const stepEls = {
    checking: document.getElementById("model-loader-step-checking"),
    downloading: document.getElementById("model-loader-step-downloading"),
    loading: document.getElementById("model-loader-step-loading"),
  };

  let hasOpened = false;
  let pollingActive = false;
  let inFlight = false;
  let retrying = false;
  let pollTimerId = null;
  let readyTimerId = null;
  let closeTimerId = null;
  let previousFocus = null;
  let inertSnapshots = [];
  let lastStage = "checking";
  let lastAnnouncement = "";
  let consecutiveFetchFailures = 0;

  function prefersReducedMotion() {
    return (
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function clearPollTimer() {
    if (pollTimerId !== null) {
      window.clearTimeout(pollTimerId);
      pollTimerId = null;
    }
  }

  function scheduleNextPoll(delayMs = POLL_INTERVAL_MS) {
    clearPollTimer();
    if (!pollingActive || document.hidden) return;
    pollTimerId = window.setTimeout(() => {
      pollTimerId = null;
      if (pollingActive && !document.hidden) {
        pollOnce();
      }
    }, delayMs);
  }

  function announce(text) {
    if (!liveEl || !text || text === lastAnnouncement) return;
    lastAnnouncement = text;
    liveEl.textContent = text;
  }

  function sanitizeMessage(raw, fallback) {
    if (typeof raw !== "string") return fallback;
    const trimmed = raw.trim();
    if (!trimmed) return fallback;
    if (
      /request failed|traceback|exception|stack trace|errno|enoent|econnrefused|econnreset|typeerror|valueerror|runtimeerror|oserror|[a-z]:\\|\/(?:usr|home|var|app|opt)\//i.test(
        trimmed,
      )
    ) {
      return fallback;
    }
    return trimmed;
  }

  function clampPercent(rawPercent, state) {
    if (state === "ready") return 100;
    const parsed = Number(rawPercent);
    if (!Number.isFinite(parsed)) return 0;
    return Math.max(0, Math.min(100, Math.round(parsed)));
  }

  function formatByteCounter(data, state) {
    const downloaded = data?.downloaded_mb;
    const total = data?.total_mb;
    const hasBytes =
      downloaded !== null &&
      downloaded !== undefined &&
      total !== null &&
      total !== undefined &&
      Number.isFinite(Number(downloaded)) &&
      Number.isFinite(Number(total)) &&
      Number(total) > 0;

    if (hasBytes) {
      const totalRounded = Math.round(Number(total));
      const doneRounded = Math.min(
        totalRounded,
        Math.max(0, Math.round(Number(downloaded))),
      );
      return `${doneRounded} of ${totalRounded} MB`;
    }
    if (state === "ready") return "Complete";
    if (state === "loading") return "Loading model...";
    if (state === "error") return "Setup paused";
    return "Preparing...";
  }

  function setStepState(stepEl, mode) {
    if (!stepEl) return;
    stepEl.classList.remove("is-pending", "is-active", "is-complete", "is-error");
    stepEl.classList.add(`is-${mode}`);
    if (mode === "active") {
      stepEl.setAttribute("aria-current", "step");
    } else {
      stepEl.removeAttribute("aria-current");
    }
    const statusEl = stepEl.querySelector(".model-loader-step-status");
    if (statusEl) {
      const labels = {
        pending: "Pending",
        active: "In progress",
        complete: "Done",
        error: "Attention needed",
      };
      statusEl.textContent = labels[mode] || "Pending";
    }
  }

  function updateChecklist(state, data, isInitialOpen = false) {
    if (state === "checking") {
      lastStage = "checking";
      setStepState(stepEls.checking, "active");
      setStepState(stepEls.downloading, "pending");
      setStepState(stepEls.loading, "pending");
      return;
    }
    if (state === "downloading") {
      lastStage = "downloading";
      setStepState(stepEls.checking, "complete");
      setStepState(stepEls.downloading, "active");
      setStepState(stepEls.loading, "pending");
      return;
    }
    if (state === "loading") {
      lastStage = "loading";
      setStepState(stepEls.checking, "complete");
      setStepState(stepEls.downloading, "complete");
      setStepState(stepEls.loading, "active");
      return;
    }
    if (state === "ready") {
      setStepState(stepEls.checking, "complete");
      setStepState(stepEls.downloading, "complete");
      setStepState(stepEls.loading, "complete");
      return;
    }
    if (state === "error") {
      let failedStage = lastStage;
      if (isInitialOpen) {
        const pct = Number(data?.percent);
        const dl = Number(data?.downloaded_mb);
        if (Number.isFinite(pct) && pct >= 95) failedStage = "loading";
        else if ((Number.isFinite(pct) && pct > 0) || (Number.isFinite(dl) && dl > 0)) {
          failedStage = "downloading";
        } else {
          failedStage = "checking";
        }
      }
      const failedIndex = STEP_ORDER.indexOf(failedStage);
      STEP_ORDER.forEach((stepName, index) => {
        if (index < failedIndex) setStepState(stepEls[stepName], "complete");
        else if (index === failedIndex) setStepState(stepEls[stepName], "error");
        else setStepState(stepEls[stepName], "pending");
      });
    }
  }

  function applyInertToBackground() {
    const siblings = Array.from(document.body.children).filter(
      (node) =>
        node !== overlay &&
        node.matches("main, header, aside, .skip-link, #toast-stack, #modal-root"),
    );
    inertSnapshots = siblings.map((node) => {
      const prev = Boolean(node.inert);
      node.inert = true;
      return [node, prev];
    });
  }

  function restoreBackgroundInert() {
    for (const [node, prev] of inertSnapshots) {
      if (node.isConnected) node.inert = prev;
    }
    inertSnapshots = [];
  }

  function openOverlay(initialState) {
    if (!overlay.hidden) return;
    previousFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    applyInertToBackground();
    overlay.classList.remove("is-closing", "is-ready");
    overlay.hidden = false;
    document.body.classList.add("model-loader-open");

    if (initialState === "error" && retryBtn) {
      retryBtn.focus({ preventScroll: true });
    } else {
      overlay.focus({ preventScroll: true });
    }
  }

  function closeOverlay() {
    if (overlay.hidden) return;
    clearPollTimer();
    if (readyTimerId !== null) {
      window.clearTimeout(readyTimerId);
      readyTimerId = null;
    }
    if (closeTimerId !== null) {
      window.clearTimeout(closeTimerId);
      closeTimerId = null;
    }
    pollingActive = false;

    if (
      document.activeElement instanceof HTMLElement &&
      overlay.contains(document.activeElement)
    ) {
      document.activeElement.blur();
    }

    overlay.hidden = true;
    overlay.classList.remove("is-closing", "is-ready");
    document.body.classList.remove("model-loader-open");
    restoreBackgroundInert();

    if (
      previousFocus &&
      previousFocus !== document.body &&
      previousFocus.isConnected &&
      !previousFocus.inert
    ) {
      previousFocus.focus({ preventScroll: true });
    }
    previousFocus = null;
  }

  function showRetryHint(message) {
    if (!errorHintEl) return;
    errorHintEl.textContent = message;
    errorHintEl.hidden = false;
    announce(message);
  }

  function renderPayload(data) {
    const state = data?.state;
    if (!hasOpened && state === "ready") {
      pollingActive = false;
      return "done";
    }

    const openingNow = !hasOpened;
    if (openingNow) {
      hasOpened = true;
      updateChecklist(state, data, true);
      if (state === "error" && errorEl) {
        errorEl.hidden = false;
      }
      openOverlay(state);
    } else {
      updateChecklist(state, data, false);
    }

    const percent = clampPercent(data?.percent, state);
    if (progressEl) {
      progressEl.value = percent;
      progressEl.setAttribute("aria-valuenow", String(percent));
      progressEl.setAttribute("aria-valuetext", `${percent}%`);
      progressEl.textContent = `${percent}%`;
    }
    if (percentEl) percentEl.textContent = `${percent}%`;
    if (bytesEl) bytesEl.textContent = formatByteCounter(data, state);

    if (state === "ready") {
      pollingActive = false;
      clearPollTimer();
      if (errorEl) errorEl.hidden = true;
      if (errorHintEl) {
        errorHintEl.hidden = true;
        errorHintEl.textContent = "";
      }
      if (readyEl) readyEl.hidden = false;
      overlay.classList.add("is-ready");
      announce("Face recognition is ready");

      if (readyTimerId !== null) window.clearTimeout(readyTimerId);
      if (closeTimerId !== null) window.clearTimeout(closeTimerId);

      readyTimerId = window.setTimeout(() => {
        readyTimerId = null;
        if (prefersReducedMotion()) {
          closeOverlay();
          return;
        }
        overlay.classList.add("is-closing");
        closeTimerId = window.setTimeout(() => {
          closeTimerId = null;
          closeOverlay();
        }, FADE_DURATION_MS);
      }, READY_HOLD_MS);

      return "done";
    }

    if (state === "error") {
      pollingActive = false;
      clearPollTimer();
      overlay.classList.remove("is-ready");
      if (readyEl) readyEl.hidden = true;
      if (errorEl) errorEl.hidden = false;
      const safeError = sanitizeMessage(
        data?.message,
        "Could not prepare face recognition right now.",
      );
      if (errorMsgEl) errorMsgEl.textContent = safeError;
      if (errorHintEl) {
        errorHintEl.hidden = true;
        errorHintEl.textContent = "";
      }
      announce(safeError);
      if (retryBtn && document.activeElement !== retryBtn) {
        retryBtn.focus({ preventScroll: true });
      }
      return "paused";
    }

    overlay.classList.remove("is-ready");
    if (readyEl) readyEl.hidden = true;
    if (errorEl) errorEl.hidden = true;
    if (errorHintEl) {
      errorHintEl.hidden = true;
      errorHintEl.textContent = "";
    }

    const stageAnnouncements = {
      checking: "Checking face recognition files",
      downloading: "Downloading face recognition model",
      loading: "Loading face recognition into memory",
    };
    if (stageAnnouncements[state]) {
      announce(stageAnnouncements[state]);
    }
    return "continue";
  }

  async function pollOnce() {
    if (inFlight) return;
    clearPollTimer();
    inFlight = true;
    let nextAction = "continue";
    let nextDelay = POLL_INTERVAL_MS;

    try {
      const response = await fetch(STATUS_URL, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });

      if (response.status === 404 && !hasOpened) {
        pollingActive = false;
        nextAction = "done";
        return;
      }

      if (response.status === 429) {
        const retryAfter = Number(response.headers.get("Retry-After"));
        if (Number.isFinite(retryAfter) && retryAfter > 0) {
          nextDelay = Math.max(POLL_INTERVAL_MS, retryAfter * 1000);
        }
        return;
      }

      if (!response.ok) {
        consecutiveFetchFailures += 1;
        if (!hasOpened && consecutiveFetchFailures >= 2) {
          pollingActive = false;
          nextAction = "done";
        } else if (hasOpened && consecutiveFetchFailures >= 3 && errorEl && !errorEl.hidden) {
          showRetryHint("Could not reach the server. Check your connection and try again.");
        }
        return;
      }

      const payload = await response.json();
      consecutiveFetchFailures = 0;
      if (payload && typeof payload.state === "string") {
        nextAction = renderPayload(payload);
      }
    } catch (_error) {
      consecutiveFetchFailures += 1;
      if (!hasOpened && consecutiveFetchFailures >= 2) {
        pollingActive = false;
        nextAction = "done";
      } else if (hasOpened && consecutiveFetchFailures >= 3) {
        if (errorEl) errorEl.hidden = false;
        if (errorMsgEl && !errorMsgEl.textContent) {
          errorMsgEl.textContent = "Could not reach the server.";
        }
        showRetryHint("Check your connection and try again.");
      }
    } finally {
      inFlight = false;
      if (pollingActive && nextAction === "continue" && !document.hidden) {
        scheduleNextPoll(nextDelay);
      }
    }
  }

  async function handleRetry() {
    if (retrying) return;
    retrying = true;
    if (retryBtn) {
      retryBtn.disabled = true;
      retryBtn.textContent = "Retrying...";
    }
    if (errorHintEl) {
      errorHintEl.hidden = true;
      errorHintEl.textContent = "";
    }

    try {
      let csrfResponse;
      try {
        csrfResponse = await fetch(CSRF_URL, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
      } catch (_err) {
        showRetryHint("Could not reach the server. Check your connection and try again.");
        return;
      }

      if (csrfResponse.status === 401 || csrfResponse.status === 403) {
        showRetryHint("Ask an administrator to sign in and retry from the admin console.");
        return;
      }

      if (!csrfResponse.ok) {
        showRetryHint("Could not restart setup right now. Please try again.");
        return;
      }

      let csrfData;
      try {
        csrfData = await csrfResponse.json();
      } catch (_err) {
        showRetryHint("Could not restart setup right now. Please try again.");
        return;
      }

      const token =
        csrfData && typeof csrfData.csrf_token === "string" ? csrfData.csrf_token : "";
      if (!token) {
        showRetryHint("Ask an administrator to sign in and retry from the admin console.");
        return;
      }

      let retryResponse;
      try {
        retryResponse = await fetch(RETRY_URL, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            Accept: "application/json",
            "X-CSRFToken": token,
          },
        });
      } catch (_err) {
        showRetryHint("Could not reach the server. Check your connection and try again.");
        return;
      }

      if (retryResponse.status === 401 || retryResponse.status === 403) {
        showRetryHint("Ask an administrator to sign in and retry from the admin console.");
        return;
      }

      if (retryResponse.status === 429) {
        showRetryHint("Too many retry attempts. Wait a moment and try again.");
        return;
      }

      if (!retryResponse.ok) {
        showRetryHint("Could not restart setup right now. Please try again.");
        return;
      }

      if (errorEl) errorEl.hidden = true;
      if (errorHintEl) {
        errorHintEl.hidden = true;
        errorHintEl.textContent = "";
      }
      consecutiveFetchFailures = 0;
      pollingActive = true;
      announce("Retrying face recognition setup");
      overlay.focus({ preventScroll: true });
      await pollOnce();
    } finally {
      retrying = false;
      if (retryBtn) {
        retryBtn.disabled = false;
        retryBtn.textContent = "Retry";
      }
    }
  }

  overlay.addEventListener("keydown", (event) => {
    if (overlay.hidden || event.key !== "Tab") return;
    const focusable =
      errorEl && !errorEl.hidden && retryBtn && !retryBtn.disabled ? retryBtn : overlay;
    if (document.activeElement !== focusable) {
      event.preventDefault();
      focusable.focus({ preventScroll: true });
    } else if (focusable === retryBtn) {
      event.preventDefault();
    }
  });

  if (retryBtn) {
    retryBtn.addEventListener("click", handleRetry);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearPollTimer();
    } else if (pollingActive && !inFlight) {
      pollOnce();
    }
  });

  pollingActive = true;
  pollOnce();
})();
