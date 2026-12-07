(() => {
  const body = document.body;
  const content = document.getElementById("page-content");
  const toastStack = document.getElementById("toast-stack");
  const modalRoot = document.getElementById("modal-root");
  const readOnly = body.dataset.readOnly === "1";
  const page = body.dataset.page;
  let csrfToken = "";
  let refreshTimer = null;
  let todayHasLoaded = false;
  const wizard = {
    step: 1,
    name: "",
    employeeId: "",
    consent: null,
    consentAt: null,
    sessionId: "",
    poses: ["front", "left", "right", "up", "down"],
    acceptedPoses: [],
    poseIndex: 0,
    stream: null,
    finished: false,
    previewTimer: null,
    previewActive: false,
    previewGeneration: 0,
    previewInFlight: false,
    previewController: null,
    previewHold: 0,
    autoCapturePending: false,
    frameController: null,
    completionTimer: null,
    lastLiveHint: "",
    rejectedPose: "",
    mismatchNoticeUntil: 0,
  };

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[char]);

  const PTime = window.PresenceTime;
  const consentIcons = {
    camera: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"></path><circle cx="12" cy="13" r="4"></circle></svg>',
    lock: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><rect x="3" y="10" width="18" height="12" rx="2"></rect><path d="M7 10V7a5 5 0 0 1 10 0v3"></path></svg>',
    eye: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7-11-7-11-7z"></path><circle cx="12" cy="12" r="3"></circle></svg>',
    trash: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="m19 6-1 14H6L5 6"></path><path d="M10 11v5m4-5v5"></path></svg>',
  };

  function formatDate(value, options) {
    return PTime.formatDate(value, options);
  }

  function formatReportPeriod(value, monthly) {
    if (!value) return "—";
    const source = monthly ? `${value}-01` : value;
    const parsed = new Date(`${source}T12:00:00+05:00`);
    if (Number.isNaN(parsed.getTime())) return String(value);
    const parts = Object.fromEntries(
      new Intl.DateTimeFormat("en-GB", {
        timeZone: PTime.KARACHI_TZ,
        ...(monthly
          ? { month: "long", year: "numeric" }
          : { weekday: "short", day: "numeric", month: "short", year: "numeric" }),
      })
        .formatToParts(parsed)
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, part.value]),
    );
    return monthly
      ? `${parts.month} ${parts.year}`
      : `${parts.weekday} ${parts.day} ${parts.month} ${parts.year}`;
  }

  function formatGeneratedAt(value, format = null) {
    return PTime.formatGeneratedAt(value, { format });
  }

  function formatHours(value) {
    if (value === null || value === undefined) return "—";
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric.toFixed(1) : String(value);
  }

  function formatTime(value, seconds = false, format = null) {
    return PTime.formatTime(value, { seconds, format });
  }

  function formatDateTime(value, options = {}) {
    return PTime.formatDateTime(value, options);
  }

  function renderTimeControl(id, name, label, currentValue, helperText = "") {
    const is12h = PTime.getFormat() === "12h";
    if (is12h) {
      const parts = PTime.to12HourParts(currentValue);
      return `<div class="field">
        <label class="field-label" for="${escapeHtml(id)}">${escapeHtml(label)}</label>
        <div class="time-input-group">
          <input class="input mono time-input" id="${escapeHtml(id)}" name="${escapeHtml(name)}" type="text" inputmode="numeric" placeholder="9:00" value="${escapeHtml(parts.time)}">
          <select class="input period-select" id="${escapeHtml(id)}-period" name="${escapeHtml(name)}_period" aria-label="${escapeHtml(label)} AM or PM">
            <option value="AM" ${parts.period === "AM" ? "selected" : ""}>AM</option>
            <option value="PM" ${parts.period === "PM" ? "selected" : ""}>PM</option>
          </select>
        </div>
        ${helperText ? `<span class="field-hint">${escapeHtml(helperText)}</span>` : ""}
      </div>`;
    }
    const val24 = PTime.to24HourValue(currentValue);
    return `<div class="field">
      <label class="field-label" for="${escapeHtml(id)}">${escapeHtml(label)}</label>
      <input class="input mono time-input" id="${escapeHtml(id)}" name="${escapeHtml(name)}" type="time" value="${escapeHtml(val24)}">
      ${helperText ? `<span class="field-hint">${escapeHtml(helperText)}</span>` : ""}
    </div>`;
  }

  function readTimeControl(container, id) {
    const input = container.querySelector(`#${id}`);
    const period = container.querySelector(`#${id}-period`);
    return PTime.parseInputTo24Hour(input?.value || "", period?.value || "AM", Boolean(period));
  }

  function todayISO() {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Karachi",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());
  }

  function showToast(message, type = "info") {
    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    const text = document.createElement("div");
    text.className = "toast-body";
    text.textContent = message;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "btn btn-ghost";
    close.textContent = "Dismiss";
    close.setAttribute("aria-label", "Dismiss notification");
    close.addEventListener("click", () => toast.remove());
    toast.append(text, close);
    toastStack.appendChild(toast);
    window.setTimeout(() => toast.remove(), 8000);
  }

  async function getCsrfToken() {
    if (csrfToken) return csrfToken;
    const response = await fetch("/auth/csrf-token", { credentials: "same-origin" });
    const payload = await response.json();
    if (!response.ok || !payload.csrf_token) throw new Error(payload.error || "Could not obtain a security token.");
    csrfToken = payload.csrf_token;
    return csrfToken;
  }

  async function api(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    let requestBody = options.body;

    if (method !== "GET" && method !== "HEAD") {
      headers.set("X-CSRFToken", await getCsrfToken());
      const isBinaryBody = requestBody instanceof Blob
        || requestBody instanceof ArrayBuffer
        || ArrayBuffer.isView(requestBody);
      if (
        requestBody &&
        !(requestBody instanceof FormData) &&
        !isBinaryBody &&
        typeof requestBody !== "string"
      ) {
        headers.set("Content-Type", "application/json");
        requestBody = JSON.stringify(requestBody);
      }
    }

    let response;
    try {
      response = await fetch(url, {
        method,
        headers,
        body: requestBody,
        credentials: "same-origin",
        signal: options.signal,
      });
    } catch (error) {
      throw new Error("The server could not be reached. Check the connection and try again.");
    }

    if (response.status === 401) {
      window.location.assign("/admin/login?expired=1");
      throw new Error("Your session has expired.");
    }

    let payload;
    try {
      payload = await response.json();
    } catch (error) {
      if (response.ok) throw new Error("The server returned an unreadable response.");
      payload = {};
    }
    if (!response.ok) {
      const statusMessages = {
        400: "Please check your input and try again.",
        403: "You don’t have permission to perform this action.",
        404: "The requested item is unavailable. Try again or contact an administrator.",
        409: "This action conflicts with the current state. Please refresh and try again.",
        422: "The submitted data could not be processed. Please review and try again.",
        500: "The server couldn’t complete this request. Please try again.",
      };
      const failure = new Error(payload.error || statusMessages[response.status] || "Unable to complete this request. Please try again.");
      failure.status = response.status;
      failure.payload = payload;
      failure.retryAfter = response.headers.get("Retry-After");
      throw failure;
    }
    return payload;
  }

  function setContent(html) {
    content.innerHTML = html;
    content.setAttribute("aria-busy", "false");
  }

  function showSkeleton() {
    content.setAttribute("aria-busy", "true");
    setContent(`
      <section class="loading-surface" aria-label="Loading content">
        <span class="skeleton skeleton-line" aria-hidden="true"></span>
        <span class="skeleton skeleton-block" aria-hidden="true"></span>
        <span class="skeleton skeleton-block" aria-hidden="true"></span>
      </section>
    `);
    content.setAttribute("aria-busy", "true");
  }

  function showError(message, retry) {
    setContent(`
      <section class="empty-state error-state" role="alert">
        <h2>We couldn’t load this page</h2>
        <p>${escapeHtml(message)}</p>
        <button class="btn btn-secondary" type="button" data-retry="true">Try again</button>
      </section>
    `);
    content.querySelector("[data-retry]")?.addEventListener("click", retry);
  }

  function showEmpty(title, description) {
    return `<section class="empty-state"><h2>${escapeHtml(title)}</h2><p>${escapeHtml(description)}</p></section>`;
  }

  function renderStatus(status) {
    const labels = {
      present: ["Present", "badge-present"],
      late: ["Late", "badge-late"],
      absent: ["Absent", "badge-absent"],
      manual: ["Manual", "badge-manual"],
      auto: ["Automatic", "badge-accent"],
    };
    const [label, className] = labels[status] || [status || "Unknown", "badge-accent"];
    return `<span class="badge ${className}">${escapeHtml(label)}</span>`;
  }

  function signedDelta(value) {
    if (value === 0) return "0 vs yesterday";
    return `${value > 0 ? "+" : "−"}${Math.abs(value)} vs yesterday`;
  }

  function timelineSvg(arrivals) {
    const startMinutes = 8 * 60;
    const endMinutes = 18 * 60;
    const width = 720;
    const left = 36;
    const plotWidth = width - left * 2;
    const points = arrivals.map((arrival) => {
      const parts = PTime.extractKarachiParts(arrival.check_in);
      const minute = parts ? parts.hour * 60 + parts.minute : startMinutes;
      return { x: left + Math.max(0, Math.min(1, (minute - startMinutes) / (endMinutes - startMinutes))) * plotWidth, name: arrival.name || "Arrival" };
    });
    const ticks = [8, 10, 12, 14, 16, 18];
    return `<div class="timeline-scroll">
      <svg class="arrival-chart" viewBox="0 0 720 112" role="img" aria-label="Check-ins across the working day">
        <line x1="${left}" y1="48" x2="${width - left}" y2="48" class="chart-axis"></line>
        ${ticks.map((hour) => {
          const x = left + ((hour * 60 - startMinutes) / (endMinutes - startMinutes)) * plotWidth;
          return `<line x1="${x}" y1="43" x2="${x}" y2="54" class="chart-tick"></line><text x="${x}" y="82" text-anchor="middle" class="chart-label">${escapeHtml(PTime.formatHourTick(hour))}</text>`;
        }).join("")}
        ${points.map((point, index) => `<circle cx="${point.x}" cy="${48 + (index % 2 ? 7 : -7)}" r="4" class="chart-point"><title>${escapeHtml(point.name)}</title></circle>`).join("")}
      </svg>
    </div>`;
  }

  function renderToday(data, updatedAt) {
    if (data.time_format) PTime.setFormat(data.time_format);
    const metricLabels = [
      ["present", "Present"],
      ["late", "Late"],
      ["absent", "Absent"],
      ["not_yet_in", "Not yet in"],
    ];
    const metrics = metricLabels.map(([key, label]) => {
      const metric = data.metrics[key];
      return `<div class="metric-item">
        <span class="metric-label">${label}</span>
        <strong class="metric-value mono">${metric.value}</strong>
        <span class="metric-delta mono">${escapeHtml(signedDelta(metric.delta))}</span>
      </div>`;
    }).join("");

    const arrivals = data.arrivals.length
      ? `<div class="table-wrap"><table class="data-table">
          <caption class="sr-only">Checked in today, newest first</caption>
          <thead><tr><th scope="col">Person</th><th scope="col">Employee ID</th><th scope="col" class="time-heading">Time</th><th scope="col">Status</th></tr></thead>
          <tbody>${data.arrivals.map((row) => `<tr>
            <td>${escapeHtml(row.name || "Deleted user")}</td>
            <td class="mono">${escapeHtml(row.employee_id || "—")}</td>
            <td class="mono time-cell">${escapeHtml(formatTime(row.check_in))}</td>
            <td>${renderStatus(row.status)}</td>
          </tr>`).join("")}</tbody>
        </table></div>`
      : showEmpty("No arrivals yet", "Check-ins will appear here as people arrive.");

    const attention = data.needs_attention.length
      ? `<div class="table-wrap"><table class="data-table">
          <caption class="sr-only">Late arrivals, manual records, and unknown-face events</caption>
          <thead><tr><th scope="col">Event</th><th scope="col">Person / count</th><th scope="col" class="time-heading">Time</th></tr></thead>
          <tbody>${data.needs_attention.map((row) => `<tr>
            <td>${row.kind === "unknown" ? "Unknown face" : row.kind === "manual" ? "Flagged manual" : "Late arrival"}</td>
            <td>${row.kind === "unknown" ? `${Number(row.count) || 0} events` : escapeHtml(row.name || "Deleted user")}</td>
            <td class="mono time-cell">${escapeHtml(formatTime(row.time))}</td>
          </tr>`).join("")}</tbody>
        </table></div>`
      : showEmpty("Nothing needs attention", "Late arrivals and flagged records will be listed here.");

    const kiosks = data.kiosks.length
      ? `<ul class="kiosk-health-list">${data.kiosks.map((kiosk) => `<li>
          <span class="kiosk-health-name">${escapeHtml(kiosk.name)}</span>
          <span class="badge ${kiosk.status === "online" ? "badge-present" : "badge-absent"}"><span class="badge-dot" aria-hidden="true"></span>${kiosk.status === "online" ? "Online" : kiosk.active ? "Offline" : "Revoked"}</span>
          <span class="kiosk-last-seen mono">${escapeHtml(kiosk.last_seen ? formatTime(kiosk.last_seen) : "Never seen")}</span>
        </li>`).join("")}</ul>`
      : showEmpty("No kiosks registered", "Add a kiosk to begin recording check-ins.");

    const recentDays = data.recent_days.length
      ? `<ol class="recent-days-strip" aria-label="Attendance summaries for recent working days">
          ${data.recent_days.map((summary) => `<li class="recent-day">
            <time class="recent-day-date mono" datetime="${escapeHtml(summary.date)}">${escapeHtml(formatDate(summary.date, { timeZone: "Asia/Karachi", month: "short", day: "numeric" }))}</time>
            <dl class="recent-day-counts">
              <div><dt>Present</dt><dd class="mono">${Number(summary.present) || 0}</dd></div>
              <div><dt>Late</dt><dd class="mono">${Number(summary.late) || 0}</dd></div>
              <div><dt>Absent</dt><dd class="mono">${Number(summary.absent) || 0}</dd></div>
            </dl>
          </li>`).join("")}
        </ol>`
      : `<p class="recent-days-empty">Recent working-day summaries will appear after the scheduled job runs.</p>`;

    setContent(`
      <section class="today-overview" aria-labelledby="today-date">
        <div class="today-headline">
          <div><p class="eyebrow">Daily overview</p><p id="today-date" class="today-date">${escapeHtml(formatDate(data.date))}</p></div>
          <p class="updated-label mono" id="updated-label">Updated ${escapeHtml(formatTime(updatedAt, true))}</p>
        </div>
        <div class="metric-grid" aria-label="Attendance summary">${metrics}</div>
      </section>
      <section class="page-section" aria-labelledby="arrivals-title">
        <div class="section-heading"><h2 id="arrivals-title">Arrivals</h2><span class="section-note mono">${data.arrivals.length} check-ins</span></div>
        ${timelineSvg(data.arrivals)}
      </section>
      <div class="today-tables">
        <section class="page-section" aria-labelledby="checked-in-title"><div class="section-heading"><h2 id="checked-in-title">Checked in today</h2></div>${arrivals}</section>
        <section class="page-section" aria-labelledby="attention-title"><div class="section-heading"><h2 id="attention-title">Needs attention</h2></div>${attention}</section>
      </div>
      <section class="page-section" aria-labelledby="recent-days-title">
        <div class="section-heading"><h2 id="recent-days-title">Recent days</h2><span class="section-note mono">Previous working days</span></div>
        ${recentDays}
      </section>
      <section class="page-section" aria-labelledby="kiosk-health-title">
        <div class="section-heading"><h2 id="kiosk-health-title">Kiosk health</h2><a href="/admin/kiosks">Manage kiosks</a></div>
        ${kiosks}
      </section>
    `);
    todayHasLoaded = true;
  }

  async function loadToday({ initial = false } = {}) {
    if (initial) showSkeleton();
    try {
      const data = await api("/api/dashboard/today");
      renderToday(data, data.updated_at);
    } catch (error) {
      if (!todayHasLoaded) showError(error.message, () => loadToday({ initial: true }));
      else showToast(error.message, "bad");
    }
  }

  function startTodayRefresh() {
    if (refreshTimer) window.clearInterval(refreshTimer);
    refreshTimer = window.setInterval(() => {
      if (!document.hidden) loadToday();
    }, 30000);
  }

  function paginationMarkup(pagination) {
    if (!pagination || pagination.pages < 2) return "";
    return `<nav class="pagination" aria-label="Pagination">
      <span class="pagination-count">Page ${pagination.page} of ${pagination.pages} · ${pagination.total} records</span>
      <div class="pagination-actions">
        <button class="btn btn-secondary" type="button" data-page="${pagination.page - 1}" ${pagination.page <= 1 ? "disabled" : ""}>Previous</button>
        <button class="btn btn-secondary" type="button" data-page="${pagination.page + 1}" ${pagination.page >= pagination.pages ? "disabled" : ""}>Next</button>
      </div>
    </nav>`;
  }

  function queryState() {
    return new URLSearchParams(window.location.search);
  }

  function updateQuery(params) {
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  }

  function queryValue(params, key, fallback = "") {
    return escapeHtml(params.get(key) || fallback);
  }

  function attendanceFilters(params) {
    return `<form class="filter-form" id="attendance-filters">
      <div class="field"><label class="field-label" for="att-from">From</label><input class="input" type="date" id="att-from" name="from" value="${queryValue(params, "from", todayISO())}"></div>
      <div class="field"><label class="field-label" for="att-to">To</label><input class="input" type="date" id="att-to" name="to" value="${queryValue(params, "to", todayISO())}"></div>
      <div class="field"><label class="field-label" for="att-search">Search</label><input class="input" id="att-search" name="q" value="${queryValue(params, "q")}" placeholder="Name or employee ID"></div>
      <div class="field"><label class="field-label" for="att-status">Status</label><select class="input" id="att-status" name="status"><option value="">All statuses</option>${["present", "late", "absent", "manual"].map((item) => `<option value="${item}" ${params.get("status") === item ? "selected" : ""}>${item[0].toUpperCase()}${item.slice(1)}</option>`).join("")}</select></div>
      <div class="field"><label class="field-label" for="att-source">Source</label><select class="input" id="att-source" name="source"><option value="">All sources</option><option value="auto" ${params.get("source") === "auto" ? "selected" : ""}>Automatic</option><option value="manual" ${params.get("source") === "manual" ? "selected" : ""}>Manual</option></select></div>
      <label class="check-field"><input type="checkbox" name="flagged" value="true" ${params.get("flagged") === "true" ? "checked" : ""}> Flagged only</label>
      <button class="btn btn-primary filter-submit" type="submit">Apply filters</button>
    </form>`;
  }

  function attendanceTable(items, params) {
    if (!items.length) return showEmpty("No attendance records found", "Try changing the date range or filters.");
    const sort = params.get("sort") || "date";
    const order = params.get("order") || "desc";
    const columns = [["date", "Date"], ["name", "Person"], ["employee_id", "Employee ID"], ["check_in", "Check-in"], ["check_out", "Check-out"], ["status", "Status"], ["source", "Source"]];
    const timeColumns = new Set(["check_in", "check_out"]);
    return `<div class="table-wrap"><table class="data-table sortable-table">
      <thead><tr>${columns.map(([key, label]) => `<th scope="col" class="${timeColumns.has(key) ? "time-heading" : ""}" aria-sort="${sort === key ? (order === "asc" ? "ascending" : "descending") : "none"}"><button type="button" class="sort-button" data-sort="${key}">${label}${sort === key ? (order === "asc" ? " ↑" : " ↓") : ""}</button></th>`).join("")}</tr></thead>
      <tbody>${items.map((row) => `<tr>
        <td class="mono"><button type="button" class="row-link" data-record="${row.id}" aria-label="View attendance for ${escapeHtml(row.name || "deleted user")} on ${escapeHtml(row.date)}">${escapeHtml(row.date)}</button></td>
        <td>${escapeHtml(row.name || "Deleted user")}${row.flagged ? ` <span class="sr-only">flagged manual record</span>` : ""}</td>
        <td class="mono">${escapeHtml(row.employee_id || "—")}</td>
        <td class="mono time-cell">${escapeHtml(formatTime(row.check_in))}</td>
        <td class="mono time-cell">${escapeHtml(formatTime(row.check_out))}</td>
        <td>${renderStatus(row.status)}</td>
        <td>${renderStatus(row.source)}${row.flagged ? '<span class="flag-label">Flagged</span>' : ""}</td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  async function renderAttendance() {
    const params = queryState();
    if (!params.has("from")) params.set("from", todayISO());
    if (!params.has("to")) params.set("to", todayISO());
    if (!params.has("page")) params.set("page", "1");
    updateQuery(params);
    setPageTitle("Attendance");
    showSkeleton();
    try {
      const requestParams = new URLSearchParams(params);
      const result = await api(`/api/attendance?${requestParams.toString()}`);
      setContent(`
        <section class="page-section" aria-label="Attendance records">
          ${attendanceFilters(requestParams)}
          <div class="section-heading"><h2>Attendance records</h2><span class="section-note">${result.pagination.total} results</span></div>
          ${attendanceTable(result.items, requestParams)}
          ${paginationMarkup(result.pagination)}
        </section>
        ${readOnly ? "" : '<button type="button" class="btn btn-primary action-button" id="add-manual-attendance">Add manual record</button>'}
      `);

      document.getElementById("attendance-filters").addEventListener("submit", (event) => {
        event.preventDefault();
        const formData = new FormData(event.currentTarget);
        const next = new URLSearchParams();
        for (const [key, value] of formData.entries()) {
          if (value) next.set(key, String(value));
        }
        if (event.currentTarget.elements.flagged.checked) next.set("flagged", "true");
        next.set("page", "1");
        updateQuery(next);
        renderAttendance();
      });
      content.querySelectorAll("[data-sort]").forEach((button) => {
        button.addEventListener("click", () => {
          const next = queryState();
          const key = button.dataset.sort;
          const nextOrder = next.get("sort") === key && next.get("order") === "asc" ? "desc" : "asc";
          next.set("sort", key);
          next.set("order", nextOrder);
          next.set("page", "1");
          updateQuery(next);
          renderAttendance();
        });
      });
      content.querySelectorAll("[data-page]").forEach((button) => {
        button.addEventListener("click", () => {
          const next = queryState();
          next.set("page", button.dataset.page);
          updateQuery(next);
          renderAttendance();
        });
      });
      content.querySelectorAll("[data-record]").forEach((button) => {
        button.addEventListener("click", () => openAttendanceDetail(Number(button.dataset.record)));
      });
      document.getElementById("add-manual-attendance")?.addEventListener("click", () => openManualAttendance());
    } catch (error) {
      showError(error.message, renderAttendance);
    }
  }

  function dialogShell(title, bodyHtml, className = "") {
    modalRoot.innerHTML = `<dialog class="app-dialog ${className}" aria-labelledby="dialog-title">
      <div class="modal-header"><h2 id="dialog-title">${escapeHtml(title)}</h2><button class="btn btn-ghost dialog-close" type="button" aria-label="Close dialog">Close</button></div>
      <div class="dialog-body">${bodyHtml}</div>
    </dialog>`;
    const dialog = modalRoot.querySelector("dialog");
    dialog.querySelector(".dialog-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
    dialog.addEventListener("close", () => {
      if (dialog.parentElement === modalRoot) dialog.remove();
    }, { once: true });
    dialog.showModal();
    dialog.querySelector(".dialog-close").focus();
    return dialog;
  }

  function closeDialog(dialog) {
    if (dialog?.open) dialog.close();
  }

  async function openAttendanceDetail(recordId) {
    const dialog = dialogShell("Attendance details", '<div class="loading-surface"><span class="skeleton skeleton-line"></span><span class="skeleton skeleton-block"></span></div>', "side-dialog");
    try {
      const result = await api(`/api/attendance/${recordId}`);
      const row = result.record;
      dialog.querySelector(".dialog-body").innerHTML = `
        <dl class="detail-list">
          <div><dt>Person</dt><dd>${escapeHtml(row.name || "Deleted user")}</dd></div>
          <div><dt>Employee ID</dt><dd class="mono">${escapeHtml(row.employee_id || "—")}</dd></div>
          <div><dt>Date</dt><dd class="mono">${escapeHtml(row.date)}</dd></div>
          <div><dt>Check-in</dt><dd class="mono">${escapeHtml(formatTime(row.check_in, true))}</dd></div>
          <div><dt>Check-out</dt><dd class="mono">${escapeHtml(formatTime(row.check_out, true))}</dd></div>
          <div><dt>Status</dt><dd>${renderStatus(row.status)}</dd></div>
          <div><dt>Source</dt><dd>${renderStatus(row.source)}${row.flagged ? " · Flagged" : ""}</dd></div>
          <div><dt>Reason</dt><dd>${escapeHtml(row.notes || "—")}</dd></div>
        </dl>
        <section class="page-section"><h3>Change history</h3>${result.history.length ? result.history.map((entry) => `<details class="history-entry">
          <summary>${escapeHtml(entry.action.replaceAll(".", " "))} · ${escapeHtml(formatDateTime(entry.timestamp))} · ${escapeHtml(entry.actor)}</summary>
          <p>${escapeHtml(entry.details?.reason || "No reason recorded")}</p>
          ${entry.details?.old ? `<pre>${escapeHtml(JSON.stringify(entry.details.old, null, 2))}</pre>` : ""}
          ${entry.details?.new ? `<pre>${escapeHtml(JSON.stringify(entry.details.new, null, 2))}</pre>` : ""}
        </details>`).join("") : "<p>No manual changes recorded.</p>"}</section>
        ${readOnly ? "" : '<button class="btn btn-primary" type="button" id="edit-attendance">Edit record</button>'}
      `;
      dialog.querySelector("#edit-attendance")?.addEventListener("click", () => {
        closeDialog(dialog);
        openManualAttendance(row);
      });
    } catch (error) {
      dialog.querySelector(".dialog-body").innerHTML = `<div class="notice notice-error" role="alert">${escapeHtml(error.message)}</div>`;
    }
  }

  async function populatePersonOptions(select, search = "") {
    const params = new URLSearchParams({ active: "true", q: search, page: "1" });
    const result = await api(`/api/users?${params.toString()}`);
    select.innerHTML = `<option value="">Choose a person</option>${result.items.map((user) => `<option value="${user.id}">${escapeHtml(user.name)} · ${escapeHtml(user.employee_id)}</option>`).join("")}`;
  }

  async function openManualAttendance(existing = null) {
    if (readOnly) return;
    const dialog = dialogShell(existing ? "Edit attendance record" : "Add manual attendance", `
      <form id="manual-form" class="dialog-form">
        <div class="field"><label class="field-label" for="manual-person-search">Find a person</label><input class="input" id="manual-person-search" type="search" placeholder="Search name or employee ID"></div>
        <div class="field"><label class="field-label" for="manual-user">Person</label><select class="input" id="manual-user" name="user_id" required></select></div>
        <div class="field"><label class="field-label" for="manual-date">Date</label><input class="input" id="manual-date" name="date" type="date" value="${escapeHtml(existing?.date || todayISO())}" required></div>
        <div class="field"><label class="field-label" for="manual-status">Status</label><select class="input" id="manual-status" name="status" required>${["present", "late", "absent", "manual"].map((status) => `<option value="${status}" ${existing?.status === status ? "selected" : ""}>${status[0].toUpperCase()}${status.slice(1)}</option>`).join("")}</select></div>
        ${renderTimeControl("manual-check-in", "check_in", "Check-in time", existing?.check_in || "", PTime.getFormat() === "12h" ? "Enter time in 12-hour format (for example 9:00 AM)." : "")}
        ${renderTimeControl("manual-check-out", "check_out", "Check-out time", existing?.check_out || "", PTime.getFormat() === "12h" ? "Enter time in 12-hour format (for example 5:30 PM)." : "")}
        <div class="field"><label class="field-label" for="manual-reason">Reason <span aria-hidden="true">*</span></label><textarea class="input" id="manual-reason" name="reason" rows="3" required minlength="1"></textarea><span class="field-hint">This reason is included in the audit history.</span></div>
        <label class="check-field"><input type="checkbox" name="confirmation" required> I reviewed these details and confirm this manual record.</label>
        <div class="dialog-actions"><button class="btn btn-secondary dialog-cancel" type="button">Cancel</button><button class="btn btn-primary" type="submit">Confirm and save</button></div>
      </form>
    `);
    const select = dialog.querySelector("#manual-user");
    const search = dialog.querySelector("#manual-person-search");
    let searchTimer;
    search.addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => populatePersonOptions(select, search.value).catch((error) => showToast(error.message, "bad")), 250);
    });
    try {
      await populatePersonOptions(select);
      if (existing?.user_id) select.value = String(existing.user_id);
    } catch (error) {
      showToast(error.message, "bad");
    }
    if (existing?.user_id) select.disabled = true;
    dialog.querySelector(".dialog-cancel").addEventListener("click", () => closeDialog(dialog));
    dialog.querySelector("#manual-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      if (!form.reportValidity()) return;
      const checkIn24 = readTimeControl(form, "manual-check-in");
      if (checkIn24 === null) {
        showToast("Enter a valid check-in time (for example 9:00 AM).", "bad");
        form.querySelector("#manual-check-in")?.focus();
        return;
      }
      const checkOut24 = readTimeControl(form, "manual-check-out");
      if (checkOut24 === null) {
        showToast("Enter a valid check-out time (for example 5:30 PM).", "bad");
        form.querySelector("#manual-check-out")?.focus();
        return;
      }
      const values = new FormData(form);
      const data = {
        user_id: Number(existing?.user_id || values.get("user_id")),
        date: String(values.get("date")),
        status: String(values.get("status")),
        check_in: checkIn24,
        check_out: checkOut24,
        reason: String(values.get("reason") || "").trim(),
      };
      try {
        await api("/api/attendance/manual", { method: "POST", body: data });
        showToast(existing ? "Manual attendance record updated." : "Manual attendance record added.", "ok");
        closeDialog(dialog);
        renderAttendance();
      } catch (error) {
        showToast(error.message, "bad");
      }
    });
  }

  async function renderPeople() {
    const params = queryState();
    if (!params.has("active")) params.set("active", "true");
    updateQuery(params);
    setPageTitle("People");
    showSkeleton();
    try {
      const requestParams = new URLSearchParams(params);
      const result = await api(`/api/users?${requestParams.toString()}`);
      const contentRows = result.items.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Name</th><th scope="col">Employee ID</th><th scope="col">Status</th><th scope="col">Consent</th><th scope="col">Enrolled poses</th>${readOnly ? "" : "<th scope='col'>Actions</th>"}</tr></thead>
          <tbody>${result.items.map((user) => `<tr>
            <td>${escapeHtml(user.name)}</td><td class="mono">${escapeHtml(user.employee_id)}</td>
            <td>${user.active ? renderStatus("present") : renderStatus("absent")}${user.active ? " Active" : " Inactive"}${user.needs_reenrollment ? `<div class="person-alert"><span class="badge badge-absent">Needs re-enrollment</span><span class="table-subline">Saved poses do not match one person. Delete biometric data and register again.</span></div>` : ""}</td>
            <td>${escapeHtml(user.consent_version || "—")}<span class="table-subline mono">${escapeHtml(user.consent_at ? formatDateTime(user.consent_at) : "No consent")}</span></td>
            <td class="mono">${Number(user.enrolled_poses) || 0}</td>
            ${readOnly ? "" : `<td class="table-actions"><button class="btn btn-secondary" type="button" data-toggle-user="${user.id}" data-active="${user.active}">${user.active ? "Deactivate" : "Reactivate"}</button><button class="btn btn-ghost" type="button" data-delete-data="${user.id}" data-user-name="${escapeHtml(user.name)}">Delete biometric data</button></td>`}
          </tr>`).join("")}</tbody></table></div>`
        : showEmpty("No people found", params.get("q") ? "Try a different search." : "Register the first person to begin.");
      setContent(`
        <section class="page-section">
          <div class="list-toolbar"><form class="search-form" id="people-search"><label class="field-label" for="people-q">Search people</label><input class="input" id="people-q" name="q" value="${queryValue(params, "q")}" placeholder="Name or employee ID"><button class="btn btn-secondary" type="submit">Search</button></form>
            <label class="field active-filter"><span class="field-label">Show</span><select class="input" id="people-active"><option value="true" ${params.get("active") === "true" ? "selected" : ""}>Active people</option><option value="false" ${params.get("active") === "false" ? "selected" : ""}>Inactive people</option><option value="all" ${params.get("active") === "all" ? "selected" : ""}>Everyone</option></select></label>
            ${readOnly ? "" : '<a class="btn btn-primary" href="/admin/people/register">Register person</a>'}
          </div>
          ${contentRows}${paginationMarkup(result.pagination)}
        </section>
      `);
      document.getElementById("people-search").addEventListener("submit", (event) => {
        event.preventDefault();
        const next = new URLSearchParams(queryState());
        next.set("q", document.getElementById("people-q").value.trim());
        next.delete("page");
        updateQuery(next);
        renderPeople();
      });
      document.getElementById("people-active").addEventListener("change", (event) => {
        const next = new URLSearchParams(queryState());
        next.set("active", event.currentTarget.value);
        next.delete("page");
        updateQuery(next);
        renderPeople();
      });
      content.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => {
        const next = queryState();
        next.set("page", button.dataset.page);
        updateQuery(next);
        renderPeople();
      }));
      content.querySelectorAll("[data-toggle-user]").forEach((button) => button.addEventListener("click", () => {
        const active = button.dataset.active !== "true";
        const verb = active ? "reactivate" : "deactivate";
        if (!window.confirm(`Confirm ${verb} this person?`)) return;
        api(`/api/users/${button.dataset.toggleUser}/status`, { method: "PATCH", body: { active } })
          .then(() => { showToast(`Person ${active ? "reactivated" : "deactivated"}.`, "ok"); renderPeople(); })
          .catch((error) => showToast(error.message, "bad"));
      }));
      content.querySelectorAll("[data-delete-data]").forEach((button) => button.addEventListener("click", () => {
        openBiometricDeletion(Number(button.dataset.deleteData), button.dataset.userName);
      }));
    } catch (error) {
      showError(error.message, renderPeople);
    }
  }

  async function openBiometricDeletion(userId, userName) {
    if (readOnly) return;
    let settings;
    try {
      settings = await api("/api/settings");
    } catch (error) {
      showToast(error.message, "bad");
      return;
    }
    const behavior = settings.data_deletion_mode === "delete"
      ? "All enrolled face encodings will be permanently deleted. The person record will also be deleted, and historical attendance will remain without a linked person."
      : "All enrolled face encodings will be permanently deleted. The person will be anonymized and deactivated. Historical attendance will be retained.";
    const dialog = dialogShell("Delete biometric data", `
      <p>Delete biometric data for <strong>${escapeHtml(userName)}</strong>?</p>
      <p>${escapeHtml(behavior)}</p>
      <p class="field-hint">This action cannot be undone. Data deletion mode is currently <span class="mono">${escapeHtml(settings.data_deletion_mode)}</span>.</p>
      <form id="delete-data-form" class="dialog-form">
        <div class="field"><label class="field-label" for="delete-password">Re-enter your administrator password</label><input class="input" id="delete-password" name="password" type="password" autocomplete="current-password" required></div>
        <label class="check-field"><input type="checkbox" name="confirm" required> I understand and confirm permanent biometric deletion.</label>
        <div class="dialog-actions"><button class="btn btn-secondary dialog-cancel" type="button">Cancel</button><button class="btn btn-danger" type="submit">Delete biometric data</button></div>
      </form>
    `);
    dialog.querySelector(".dialog-cancel").addEventListener("click", () => closeDialog(dialog));
    dialog.querySelector("#delete-data-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!event.currentTarget.reportValidity()) return;
      const password = new FormData(event.currentTarget).get("password");
      try {
        await api(`/api/users/${userId}/data`, { method: "DELETE", body: { password } });
        showToast("Biometric data was deleted.", "ok");
        closeDialog(dialog);
        renderPeople();
      } catch (error) {
        showToast(error.message, "bad");
      }
    });
  }

  async function renderKiosks() {
    setPageTitle("Kiosks");
    showSkeleton();
    try {
      const result = await api("/api/kiosks");
      const rows = result.kiosks.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Kiosk</th><th scope="col">Status</th><th scope="col" class="time-heading">Last seen</th><th scope="col" class="time-heading">Created</th>${readOnly ? "" : "<th scope='col'>Actions</th>"}</tr></thead>
            <tbody>${result.kiosks.map((kiosk) => {
              const online = kiosk.active && kiosk.last_seen && (Date.now() - new Date(kiosk.last_seen).getTime()) < 120000;
              return `<tr><td>${escapeHtml(kiosk.name)}<span class="table-subline mono">${escapeHtml(kiosk.token_prefix || "Token prefix unavailable")}</span></td>
                <td>${kiosk.active ? renderStatus(online ? "present" : "late") : renderStatus("absent")} ${kiosk.active ? (online ? "Online" : "Offline") : "Revoked"}</td>
                <td class="mono time-cell">${escapeHtml(kiosk.last_seen ? formatTime(kiosk.last_seen, true) : "Never seen")}</td>
                <td class="mono time-cell">${escapeHtml(formatDateTime(kiosk.created_at))}</td>
                ${readOnly ? "" : `<td><button class="btn btn-danger" type="button" data-revoke-kiosk="${kiosk.id}" ${kiosk.active ? "" : "disabled"}>Revoke</button></td>`}</tr>`;
            }).join("")}</tbody></table></div>`
        : showEmpty("No kiosks registered", "Create a kiosk terminal and store its token securely.");
      setContent(`
        <section class="page-section">
          <div class="section-heading"><h2>Terminals</h2>${readOnly ? "" : '<button type="button" class="btn btn-primary" id="create-kiosk">Create kiosk</button>'}</div>
          ${rows}
        </section>
      `);
      document.getElementById("create-kiosk")?.addEventListener("click", openKioskCreate);
      content.querySelectorAll("[data-revoke-kiosk]").forEach((button) => button.addEventListener("click", async () => {
        const kiosk = result.kiosks.find((item) => item.id === Number(button.dataset.revokeKiosk));
        if (!window.confirm(`Revoke ${kiosk?.name || "this kiosk"}? Its token will stop working immediately.`)) return;
        try {
          await api(`/api/kiosks/${button.dataset.revokeKiosk}`, { method: "DELETE" });
          showToast("Kiosk token revoked.", "ok");
          renderKiosks();
        } catch (error) {
          showToast(error.message, "bad");
        }
      }));
    } catch (error) {
      showError(error.message, renderKiosks);
    }
  }

  function openKioskCreate() {
    if (readOnly) return;
    const dialog = dialogShell("Create kiosk", `
      <form id="kiosk-create-form" class="dialog-form">
        <div class="field"><label class="field-label" for="kiosk-name">Kiosk name</label><input class="input" id="kiosk-name" name="name" maxlength="120" required></div>
        <p class="field-hint">The secret token will be shown once after creation. Store it in the kiosk terminal before closing this dialog.</p>
        <div class="dialog-actions"><button class="btn btn-secondary dialog-cancel" type="button">Cancel</button><button class="btn btn-primary" type="submit">Create kiosk</button></div>
      </form>
    `);
    dialog.querySelector(".dialog-cancel").addEventListener("click", () => closeDialog(dialog));
    dialog.querySelector("#kiosk-create-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!event.currentTarget.reportValidity()) return;
      const name = new FormData(event.currentTarget).get("name");
      try {
        const result = await api("/api/kiosks", { method: "POST", body: { name } });
        const token = result.token;
        closeDialog(dialog);
        showKioskToken(result.kiosk.name, token);
        renderKiosks();
      } catch (error) {
        showToast(error.message, "bad");
      }
    });
  }

  function showKioskToken(name, token) {
    const dialog = dialogShell("Kiosk token — shown once", `
      <p class="notice notice-error"><strong>Copy this token now.</strong> It cannot be shown again after you close this dialog.</p>
      <p>Save the token for <strong>${escapeHtml(name)}</strong> in the kiosk setup screen. Do not share it in messages or URLs.</p>
      <div class="field"><label class="field-label" for="one-time-token">Secret token</label><input class="input mono token-field" id="one-time-token" value="${escapeHtml(token)}" readonly></div>
      <div class="dialog-actions"><button class="btn btn-secondary" type="button" id="copy-kiosk-token">Copy token</button><button class="btn btn-primary" type="button" id="stored-token">I’ve stored it</button></div>
    `);
    dialog.querySelector("#stored-token").addEventListener("click", () => closeDialog(dialog));
    dialog.querySelector("#copy-kiosk-token").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(token);
        showToast("Kiosk token copied.", "ok");
      } catch (error) {
        dialog.querySelector("#one-time-token").select();
        showToast("Clipboard is unavailable. Select and copy the token manually.", "bad");
      }
    });
    dialog.addEventListener("close", () => {
      token = "";
    }, { once: true });
  }

  async function renderHolidays() {
    setPageTitle("Holidays");
    showSkeleton();
    try {
      const result = await api("/api/holidays");
      const rows = result.holidays.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Date</th><th scope="col">Holiday</th><th scope="col">Notes</th>${readOnly ? "" : "<th scope='col'>Actions</th>"}</tr></thead>
          <tbody>${result.holidays.map((holiday) => `<tr><td class="mono">${escapeHtml(holiday.date)}</td><td>${escapeHtml(holiday.name)}</td><td>${escapeHtml(holiday.description || "—")}</td>${readOnly ? "" : `<td><button class="btn btn-danger" type="button" data-delete-holiday="${holiday.id}" data-holiday-name="${escapeHtml(holiday.name)}">Delete</button></td>`}</tr>`).join("")}</tbody></table></div>`
        : showEmpty("No holidays scheduled", "Add holidays so automatic absent marking skips those dates.");
      setContent(`
        <section class="page-section">
          <p class="notice notice-info">Absent marking skips configured holidays and non-working days.</p>
          ${readOnly ? "" : `<form class="inline-form" id="holiday-form">
            <div class="field"><label class="field-label" for="holiday-date">Date</label><input class="input" type="date" id="holiday-date" name="date" required></div>
            <div class="field"><label class="field-label" for="holiday-name">Holiday name</label><input class="input" id="holiday-name" name="name" maxlength="120" required></div>
            <div class="field"><label class="field-label" for="holiday-description">Description</label><input class="input" id="holiday-description" name="description" maxlength="500"></div>
            <button class="btn btn-primary" type="submit">Add holiday</button>
          </form>`}
          <div class="section-heading"><h2>Holiday dates</h2></div>
          ${rows}
        </section>
      `);
      document.getElementById("holiday-form")?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!event.currentTarget.reportValidity()) return;
        const values = new FormData(event.currentTarget);
        try {
          await api("/api/holidays", {
            method: "POST",
            body: {
              date: values.get("date"),
              name: values.get("name"),
              description: values.get("description"),
            },
          });
          showToast("Holiday added.", "ok");
          renderHolidays();
        } catch (error) {
          showToast(error.message, "bad");
        }
      });
      content.querySelectorAll("[data-delete-holiday]").forEach((button) => button.addEventListener("click", async () => {
        if (!window.confirm(`Delete holiday “${button.dataset.holidayName}”?`)) return;
        try {
          await api(`/api/holidays/${button.dataset.deleteHoliday}`, { method: "DELETE" });
          showToast("Holiday deleted.", "ok");
          renderHolidays();
        } catch (error) {
          showToast(error.message, "bad");
        }
      }));
    } catch (error) {
      showError(error.message, renderHolidays);
    }
  }

  async function renderAudit() {
    const params = queryState();
    setPageTitle("Audit log");
    showSkeleton();
    try {
      const result = await api(`/api/audit?${params.toString()}`);
      const table = result.items.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col" class="time-heading">Time</th><th scope="col">Actor</th><th scope="col">Action</th><th scope="col">Target</th><th scope="col">Change details</th></tr></thead>
          <tbody>${result.items.map((entry) => `<tr>
            <td class="mono time-cell">${escapeHtml(formatDateTime(entry.timestamp, { seconds: true }))}</td>
            <td>${escapeHtml(entry.actor)}</td><td class="mono">${escapeHtml(entry.action)}</td><td>${escapeHtml(entry.target || "—")}</td>
            <td>${entry.details ? `<details><summary>View safe fields</summary><pre>${escapeHtml(JSON.stringify(entry.details, null, 2))}</pre></details>` : "—"}</td>
          </tr>`).join("")}</tbody></table></div>`
        : showEmpty("No audit entries found", "Try changing the filters or date range.");
      setContent(`
        <section class="page-section">
          <form class="filter-form audit-filters" id="audit-filters">
            <div class="field"><label class="field-label" for="audit-actor">Actor</label><input class="input" id="audit-actor" name="actor" value="${queryValue(params, "actor")}" placeholder="Username"></div>
            <div class="field"><label class="field-label" for="audit-action">Action</label><input class="input" id="audit-action" name="action" value="${queryValue(params, "action")}" placeholder="Action"></div>
            <div class="field"><label class="field-label" for="audit-from">From</label><input class="input" id="audit-from" name="from" type="date" value="${queryValue(params, "from")}"></div>
            <div class="field"><label class="field-label" for="audit-to">To</label><input class="input" id="audit-to" name="to" type="date" value="${queryValue(params, "to")}"></div>
            <button class="btn btn-primary" type="submit">Filter</button>
          </form>
          ${table}${paginationMarkup(result.pagination)}
        </section>
      `);
      document.getElementById("audit-filters").addEventListener("submit", (event) => {
        event.preventDefault();
        const next = new URLSearchParams();
        for (const [key, value] of new FormData(event.currentTarget).entries()) if (value) next.set(key, String(value));
        updateQuery(next);
        renderAudit();
      });
      content.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => {
        const next = queryState();
        next.set("page", button.dataset.page);
        updateQuery(next);
        renderAudit();
      }));
    } catch (error) {
      showError(error.message, renderAudit);
    }
  }

  function reportMetric(label, value) {
    return `<div class="metric-item"><span class="metric-label">${escapeHtml(label)}</span><strong class="metric-value mono">${escapeHtml(value)}</strong></div>`;
  }

  function reportStatus(value) {
    if (value === "off-day") return '<span class="badge badge-accent">Off day</span>';
    if (value === "holiday") return '<span class="badge badge-accent">Holiday</span>';
    return renderStatus(value);
  }

  function reportStrip(row) {
    const accessibleDays = row.days.map((day) => day.label).join(", ");
    const rectangles = row.days.map((day, dayIndex) => {
      const x = dayIndex * 6;
      return `<rect class="report-strip-${escapeHtml(day.status)}" x="${x}" y="1" width="4" height="12" rx="1"><title>${escapeHtml(day.label)}</title></rect>`;
    }).join("");
    return `<svg class="report-day-strip" viewBox="0 0 ${Math.max(6, row.days.length * 6)} 14" role="img" aria-label="Attendance pattern for ${escapeHtml(row.name)}: ${escapeHtml(accessibleDays)}">${rectangles}</svg>`;
  }

  function reportSummary(report, tab) {
    const summary = report.summary;
    if (tab === "daily") {
      return [
        reportMetric("Present", summary.present),
        reportMetric("Late", summary.late),
        reportMetric("Absent", summary.absent),
        reportMetric("Attendance %", summary.attendance_percent === "N/A" ? "N/A" : `${summary.attendance_percent}%`),
      ].join("");
    }
    return [
      reportMetric("Present", summary.days_present),
      reportMetric("Late", summary.days_late),
      reportMetric("Absent", summary.days_absent),
      reportMetric("Attendance %", summary.attendance_percent === "N/A" ? "N/A" : `${summary.attendance_percent}%`),
    ].join("");
  }

  function dailyReportTable(rows, timeFormat = null) {
    if (!rows.length) return showEmpty("No report data for this day", "There are no active people or attendance records for the selected date.");
    return `<div class="table-wrap reports-table-wrap"><table class="data-table reports-table">
      <caption class="sr-only">Daily attendance report</caption>
      <thead><tr><th scope="col">Person</th><th scope="col">Employee ID</th><th scope="col">Status</th><th scope="col" class="time-heading">Check-in</th><th scope="col" class="time-heading">Check-out</th><th scope="col" class="numeric-heading">Worked hours</th><th scope="col">Source</th><th scope="col">Flagged</th></tr></thead>
      <tbody>${rows.map((row) => `<tr>
        <td>${escapeHtml(row.name)}</td><td class="mono">${escapeHtml(row.employee_id || "—")}</td>
        <td>${reportStatus(row.status)}</td><td class="mono time-cell">${escapeHtml(formatTime(row.check_in, false, timeFormat))}</td>
        <td class="mono time-cell">${escapeHtml(formatTime(row.check_out, false, timeFormat))}</td>
        <td class="mono numeric-cell">${escapeHtml(formatHours(row.worked_hours))}</td>
        <td>${row.source ? renderStatus(row.source) : "—"}</td>
        <td>${row.flagged ? "Yes" : "No"}</td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  function monthlyReportTable(rows, params, timeFormat = null) {
    if (!rows.length) return showEmpty("No report data for this month", "There are no active people or attendance records for the selected month.");
    const sort = params.get("sort") || "attendance_percent";
    const order = params.get("order") || "desc";
    const sorted = [...rows].sort((a, b) => {
      let aValue = a[sort];
      let bValue = b[sort];
      if (aValue === "N/A") aValue = -1;
      if (bValue === "N/A") bValue = -1;
      aValue = Number(aValue) || 0;
      bValue = Number(bValue) || 0;
      return (order === "asc" ? 1 : -1) * (aValue - bValue);
    });
    const sortable = (key, label) => `<th scope="col" class="numeric-heading" aria-sort="${sort === key ? (order === "asc" ? "ascending" : "descending") : "none"}"><button class="sort-button" type="button" data-report-sort="${key}" aria-label="Sort by ${label}">${label}${sort === key ? (order === "asc" ? " ↑" : " ↓") : ""}</button></th>`;
    return `<div class="table-wrap reports-table-wrap"><table class="data-table reports-table monthly-reports-table">
      <caption class="sr-only">Monthly attendance report</caption>
      <thead><tr><th scope="col">Person</th><th scope="col">Employee ID</th><th scope="col" class="numeric-heading">Present</th>${sortable("days_late", "Late")}<th scope="col" class="numeric-heading">Absent</th><th scope="col" class="numeric-heading">Manual</th><th scope="col" class="numeric-heading">Worked hours</th><th scope="col" class="time-heading">Avg check-in</th>${sortable("attendance_percent", "Attendance %")}<th scope="col">Days</th></tr></thead>
      <tbody>${sorted.map((row) => `<tr>
        <td>${escapeHtml(row.name)}</td><td class="mono">${escapeHtml(row.employee_id || "—")}</td>
        <td class="mono numeric-cell">${row.days_present}</td><td class="mono numeric-cell">${row.days_late}</td>
        <td class="mono numeric-cell">${row.days_absent}</td><td class="mono numeric-cell">${row.manual_entries}</td>
        <td class="mono numeric-cell">${escapeHtml(formatHours(row.total_worked_hours))}</td><td class="mono time-cell">${escapeHtml(formatTime(row.average_check_in_time, false, timeFormat))}</td>
        <td class="mono numeric-cell">${row.attendance_percent === "N/A" ? "N/A" : `${row.attendance_percent}%`}</td>
        <td>${reportStrip(row)}</td>
      </tr>`).join("")}</tbody>
    </table></div>
    <p class="report-strip-legend"><span><i class="report-strip-key report-strip-present"></i>Present</span><span><i class="report-strip-key report-strip-late"></i>Late</span><span><i class="report-strip-key report-strip-absent"></i>Absent</span><span><i class="report-strip-key report-strip-off"></i>Off</span></p>`;
  }

  async function exportReport(format, query, button) {
    const originalText = button.textContent;
    const exportParams = new URLSearchParams(query);
    exportParams.set("format", format);
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.textContent = `Preparing ${format.toUpperCase()}…`;
    try {
      const response = await fetch(`/api/reports/export?${exportParams.toString()}`, {
        credentials: "same-origin",
        headers: { Accept: "application/octet-stream" },
      });
      if (response.status === 401) {
        window.location.assign("/admin/login?expired=1");
        throw new Error("Your session expired. Sign in again to export this report.");
      }
      if (!response.ok) {
        let payload = {};
        try {
          payload = await response.json();
        } catch (error) {
          payload = {};
        }
        const statusMessages = {
          400: "The selected report period or export format is invalid.",
          403: "You don’t have permission to export reports.",
          404: "The export service is unavailable. Please try again.",
          500: "The server couldn’t prepare the export. Please try again.",
        };
        throw new Error(payload.error || statusMessages[response.status] || "The export failed. Please try again.");
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `presence-report.${format}`;
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(objectUrl);
      showToast(`${format.toUpperCase()} report downloaded.`, "ok");
    } catch (error) {
      const message = error instanceof TypeError
        ? "The server could not be reached. Check the connection and try again."
        : error.message || "The export failed. Please try again.";
      showToast(message, "bad");
    } finally {
      button.disabled = false;
      button.removeAttribute("aria-busy");
      button.textContent = originalText;
    }
  }

  async function renderReports() {
    const params = queryState();
    const tab = params.get("tab") === "monthly" ? "monthly" : "daily";
    const selectedDate = params.get("date") || todayISO();
    const selectedMonth = params.get("month") || todayISO().slice(0, 7);
    if (!params.has("tab")) params.set("tab", tab);
    if (!params.has("date")) params.set("date", selectedDate);
    if (!params.has("month")) params.set("month", selectedMonth);
    if (tab === "monthly" && !params.has("sort")) params.set("sort", "attendance_percent");
    if (tab === "monthly" && !params.has("order")) params.set("order", "desc");
    updateQuery(params);
    setPageTitle("Reports");
    showSkeleton();

    try {
      const periodQuery = new URLSearchParams(
        tab === "daily" ? { date: selectedDate } : { month: selectedMonth },
      );
      const reportUrl = tab === "daily"
        ? `/api/reports/daily?${periodQuery.toString()}`
        : `/api/reports/monthly?${periodQuery.toString()}`;
      const report = await api(reportUrl);
      if (report.time_format) PTime.setFormat(report.time_format);
      const period = tab === "daily" ? selectedDate : selectedMonth;
      const periodLabel = formatReportPeriod(period, tab === "monthly");
      const generatedLabel = formatGeneratedAt(report.generated_at, report.time_format);
      const exportQuery = new URLSearchParams({ type: tab, [tab === "daily" ? "date" : "month"]: period });
      const table = tab === "daily"
        ? dailyReportTable(report.rows, report.time_format)
        : monthlyReportTable(report.rows, params, report.time_format);
      setContent(`
        <section class="page-section reports-page" aria-labelledby="reports-heading">
          <div class="reports-toolbar">
            <div class="reports-tabs" role="tablist" aria-label="Report period">
              <button type="button" role="tab" id="daily-report-tab" aria-selected="${tab === "daily"}" data-report-tab="daily">Daily</button>
              <button type="button" role="tab" id="monthly-report-tab" aria-selected="${tab === "monthly"}" data-report-tab="monthly">Monthly</button>
            </div>
            <form class="reports-period-form" id="reports-period-form">
              <label class="sr-only" for="reports-period">${tab === "daily" ? "Report date" : "Report month"}</label>
              <input class="input" type="${tab === "daily" ? "date" : "month"}" id="reports-period" name="${tab === "daily" ? "date" : "month"}" value="${escapeHtml(period)}" max="${tab === "daily" ? todayISO() : todayISO().slice(0, 7)}" required>
              <button class="btn btn-secondary" type="submit">Show report</button>
            </form>
          </div>
          <div class="metric-grid reports-metrics" aria-label="${tab === "daily" ? "Daily" : "Monthly"} summary">
            ${reportSummary(report, tab)}
          </div>
          <div class="reports-export-actions" aria-label="Export report">
            ${["csv", "xlsx", "pdf"].map((format) => `<button class="btn btn-secondary" type="button" data-report-export="${format}">Export ${format === "xlsx" ? "Excel" : format.toUpperCase()}</button>`).join("")}
          </div>
          <section class="page-section" aria-labelledby="reports-heading">
            <div class="section-heading"><h2 id="reports-heading">${tab === "daily" ? "Daily attendance" : "Monthly attendance"}</h2><span class="section-note reports-generated"><span>${escapeHtml(periodLabel)}</span><span>${escapeHtml(generatedLabel)}</span></span></div>
            ${table}
          </section>
        </section>
      `);

      content.querySelectorAll("[data-report-tab]").forEach((button) => {
        button.addEventListener("click", () => {
          const next = queryState();
          next.set("tab", button.dataset.reportTab);
          updateQuery(next);
          renderReports();
        });
      });
      document.getElementById("reports-period-form").addEventListener("submit", (event) => {
        event.preventDefault();
        const value = new FormData(event.currentTarget).get(tab === "daily" ? "date" : "month");
        const next = queryState();
        next.set(tab === "daily" ? "date" : "month", String(value || ""));
        updateQuery(next);
        renderReports();
      });
      content.querySelectorAll("[data-report-sort]").forEach((button) => {
        button.addEventListener("click", () => {
          const next = queryState();
          const key = button.dataset.reportSort;
          const order = next.get("sort") === key && next.get("order") === "asc" ? "desc" : "asc";
          next.set("sort", key);
          next.set("order", order);
          updateQuery(next);
          renderReports();
        });
      });
      content.querySelectorAll("[data-report-export]").forEach((button) => {
        button.addEventListener("click", () => exportReport(button.dataset.reportExport, exportQuery.toString(), button));
      });
    } catch (error) {
      showError(error.message, renderReports);
    }
  }

  async function renderSettings() {
    setPageTitle("Settings");
    showSkeleton();
    try {
      const settings = await api("/api/settings");
      if (settings.time_format) PTime.setFormat(settings.time_format);

      if (readOnly || settings.read_only) {
        const rows = [
          ["Work hours", `${settings.work_start_display} – ${settings.work_end_display}`],
          ["Late threshold", `${settings.late_after_minutes} minutes after start (cutoff ${settings.late_cutoff_display})`],
          ["Working days", settings.working_days.join(", ")],
          ["Kiosk mode", settings.kiosk_mode],
          ["Minimum check-out gap", `${settings.min_checkout_gap_minutes} minutes`],
          ["Time format", settings.time_format === "12h" ? "12-hour (e.g. 9:04 AM)" : "24-hour (e.g. 09:04)"],
          ["Match threshold", settings.match_threshold],
          ["Match margin", settings.match_margin],
          ["Data-deletion mode", settings.data_deletion_mode],
          ["Timezone", settings.timezone],
        ];
        setContent(`
          <section class="page-section">
            <p class="notice notice-info">Settings are read-only for your account. Contact an administrator to make changes.</p>
            <dl class="settings-list">${rows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd class="mono">${escapeHtml(value)}</dd></div>`).join("")}</dl>
          </section>
        `);
        return;
      }

      const dayNames = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
      const activeDaySet = new Set(settings.working_day_indices || [0, 1, 2, 3, 4]);
      const policyRows = [
        ["Match threshold", settings.match_threshold],
        ["Match margin", settings.match_margin],
        ["Data-deletion mode", settings.data_deletion_mode],
        ["Timezone", settings.timezone],
      ];

      setContent(`
        <form id="settings-form" class="settings-form" novalidate>
          <fieldset class="settings-group panel" data-group="work_hours">
            <div class="settings-group-head">
              <div>
                <legend class="settings-group-title">Work hours</legend>
                <p class="field-hint">Controls present/late status and working days. Currently ${escapeHtml(settings.work_start_display)} – ${escapeHtml(settings.work_end_display)} (late cutoff ${escapeHtml(settings.late_cutoff_display)}).</p>
              </div>
              <button class="btn btn-secondary" type="button" data-reset-group="work_hours" data-group-label="Work hours">Reset to defaults</button>
            </div>
            <div class="settings-fields-grid">
              ${renderTimeControl("setting-work-start", "WORK_START", "Work start", settings.work_start, "Standard shift start time.")}
              ${renderTimeControl("setting-work-end", "WORK_END", "Work end", settings.work_end, "Must be later than work start.")}
              <div class="field">
                <label class="field-label" for="setting-late-after">Late after (minutes)</label>
                <input class="input mono" id="setting-late-after" name="LATE_AFTER" type="number" min="0" max="240" step="1" value="${escapeHtml(settings.late_after_minutes)}" required>
                <span class="field-hint">Grace period after work start (0–240 minutes). Cutoff: <span class="mono">${escapeHtml(settings.late_cutoff_display)}</span>.</span>
              </div>
            </div>
            <div class="field">
              <span class="field-label">Working days</span>
              <div class="working-days-grid" role="group" aria-label="Working days">
                ${dayNames.map((dayName, idx) => `<label class="check-field"><input type="checkbox" name="working_day" value="${idx}" ${activeDaySet.has(idx) ? "checked" : ""}> ${escapeHtml(dayName)}</label>`).join("")}
              </div>
              <span class="field-hint">Unchecked days are treated as off-days for auto-absent marking and reports.</span>
            </div>
          </fieldset>

          <fieldset class="settings-group panel" data-group="check_in">
            <div class="settings-group-head">
              <div>
                <legend class="settings-group-title">Check-in</legend>
                <p class="field-hint">Controls kiosk check-in/check-out behavior.</p>
              </div>
              <button class="btn btn-secondary" type="button" data-reset-group="check_in" data-group-label="Check-in">Reset to defaults</button>
            </div>
            <div class="settings-fields-grid">
              <div class="field">
                <label class="field-label" for="setting-kiosk-mode">Kiosk mode</label>
                <select class="input" id="setting-kiosk-mode" name="KIOSK_MODE">
                  <option value="auto" ${settings.kiosk_mode === "auto" ? "selected" : ""}>Auto (check-in and check-out)</option>
                  <option value="check_in" ${settings.kiosk_mode === "check_in" ? "selected" : ""}>Check-in only</option>
                  <option value="check_out" ${settings.kiosk_mode === "check_out" ? "selected" : ""}>Check-out only</option>
                </select>
                <span class="field-hint">Select whether kiosks record arrivals, departures, or both.</span>
              </div>
              <div class="field">
                <label class="field-label" for="setting-checkout-gap">Minimum check-out gap (minutes)</label>
                <input class="input mono" id="setting-checkout-gap" name="MIN_CHECKOUT_GAP_MINUTES" type="number" min="0" max="720" step="1" value="${escapeHtml(settings.min_checkout_gap_minutes)}" required>
                <span class="field-hint">Wait time after check-in before a scan records check-out (0–720 minutes).</span>
              </div>
            </div>
          </fieldset>

          <fieldset class="settings-group panel" data-group="display">
            <div class="settings-group-head">
              <div>
                <legend class="settings-group-title">Display</legend>
                <p class="field-hint">Applies across the admin console, kiosk clock, and CSV/Excel/PDF exports.</p>
              </div>
              <button class="btn btn-secondary" type="button" data-reset-group="display" data-group-label="Display">Reset to defaults</button>
            </div>
            <div class="settings-fields-grid">
              <div class="field">
                <label class="field-label" for="setting-time-format">Time format</label>
                <select class="input" id="setting-time-format" name="TIME_FORMAT">
                  <option value="12h" ${settings.time_format === "12h" ? "selected" : ""}>12-hour (e.g. 9:04 AM)</option>
                  <option value="24h" ${settings.time_format === "24h" ? "selected" : ""}>24-hour (e.g. 09:04)</option>
                </select>
                <span class="field-hint">Stored database timestamps and calculation rules remain unchanged.</span>
              </div>
            </div>
          </fieldset>

          <div id="settings-error" class="notice notice-error" role="alert" hidden></div>
          <div class="settings-actions">
            <button class="btn btn-primary" type="submit" id="save-settings-btn">Save settings</button>
          </div>
        </form>

        <section class="page-section" aria-labelledby="locked-policy-heading">
          <div class="section-heading">
            <h2 id="locked-policy-heading">Server configuration (locked)</h2>
            <span class="section-note">Managed in server config only</span>
          </div>
          <p class="field-hint">Liveness checks, face matching thresholds, and security secrets stay locked in server configuration and cannot be edited here.</p>
          <dl class="settings-list">${policyRows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd class="mono">${escapeHtml(value)}</dd></div>`).join("")}</dl>
        </section>
      `);

      const form = document.getElementById("settings-form");
      const saveBtn = document.getElementById("save-settings-btn");
      const errorBox = document.getElementById("settings-error");

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        errorBox.hidden = true;
        errorBox.textContent = "";

        const workStart = readTimeControl(form, "setting-work-start");
        if (!workStart) {
          const msg = "Enter a valid work start time.";
          errorBox.textContent = msg;
          errorBox.hidden = false;
          showToast(msg, "bad");
          return;
        }
        const workEnd = readTimeControl(form, "setting-work-end");
        if (!workEnd) {
          const msg = "Enter a valid work end time.";
          errorBox.textContent = msg;
          errorBox.hidden = false;
          showToast(msg, "bad");
          return;
        }
        const workingDays = Array.from(form.querySelectorAll('input[name="working_day"]:checked'))
          .map((input) => Number(input.value));
        const lateRaw = form.querySelector("#setting-late-after").value.trim();
        const gapRaw = form.querySelector("#setting-checkout-gap").value.trim();
        const payload = {
          WORK_START: workStart,
          WORK_END: workEnd,
          LATE_AFTER: lateRaw === "" ? -1 : Number(lateRaw),
          WORKING_DAYS: workingDays,
          KIOSK_MODE: form.querySelector("#setting-kiosk-mode").value,
          MIN_CHECKOUT_GAP_MINUTES: gapRaw === "" ? -1 : Number(gapRaw),
          TIME_FORMAT: form.querySelector("#setting-time-format").value,
        };

        saveBtn.disabled = true;
        saveBtn.setAttribute("aria-busy", "true");
        saveBtn.textContent = "Saving…";
        try {
          const updated = await api("/api/settings", { method: "PUT", body: payload });
          if (updated.time_format) PTime.setFormat(updated.time_format);
          showToast("Settings saved.", "ok");
          await renderSettings();
        } catch (error) {
          errorBox.textContent = error.message;
          errorBox.hidden = false;
          showToast(error.message, "bad");
        } finally {
          if (saveBtn.isConnected) {
            saveBtn.disabled = false;
            saveBtn.removeAttribute("aria-busy");
            saveBtn.textContent = "Save settings";
          }
        }
      });

      content.querySelectorAll("[data-reset-group]").forEach((button) => {
        button.addEventListener("click", async () => {
          const group = button.dataset.resetGroup;
          const label = button.dataset.groupLabel || group;
          if (!window.confirm(`Reset ${label} settings to their defaults?`)) return;
          const originalText = button.textContent;
          button.disabled = true;
          button.setAttribute("aria-busy", "true");
          button.textContent = "Resetting…";
          try {
            const updated = await api("/api/settings/reset", { method: "POST", body: { group } });
            if (updated.time_format) PTime.setFormat(updated.time_format);
            showToast(`${label} reset to defaults.`, "ok");
            await renderSettings();
          } catch (error) {
            errorBox.textContent = error.message;
            errorBox.hidden = false;
            showToast(error.message, "bad");
          } finally {
            if (button.isConnected) {
              button.disabled = false;
              button.removeAttribute("aria-busy");
              button.textContent = originalText;
            }
          }
        });
      });
    } catch (error) {
      showError(error.message, renderSettings);
    }
  }

  function wizardProgress() {
    const labels = ["Details", "Consent", "Capture", "Review"];
    return `<ol class="wizard-progress" aria-label="Registration progress">${labels.map((label, index) => {
      const step = index + 1;
      const complete = step < wizard.step;
      const current = step === wizard.step;
      return `<li class="${complete ? "is-complete" : ""} ${current ? "is-current" : ""}" ${current ? 'aria-current="step"' : ""}>
        <span class="wizard-step-number">${complete ? "✓" : step}</span><span>${label}</span>
      </li>`;
    }).join("")}</ol>`;
  }

  function renderWizardFrame(contentHtml) {
    setPageTitle("Register a person");
    setContent(`<section class="registration-layout" aria-label="Person registration">
      <a class="back-link" href="/admin/people">← Back to People</a>
      ${wizardProgress()}
      <div id="wizard-step-content">${contentHtml}</div>
    </section>`);
    const heading = content.querySelector("#wizard-step-content h2");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }

  function moveWizard(step) {
    stopPosePreviewPolling();
    wizard.step = step;
    renderWizardStep().catch((error) => showError(error.message, () => renderWizardStep()));
  }

  async function renderRegistration() {
    if (wizard.completionTimer) {
      window.clearTimeout(wizard.completionTimer);
      wizard.completionTimer = null;
    }
    stopPosePreviewPolling();
    stopRegistrationCamera();
    if (readOnly) {
      window.location.assign("/admin/people");
      return;
    }
    wizard.step = 1;
    wizard.name = "";
    wizard.employeeId = "";
    wizard.consent = null;
    wizard.consentAt = null;
    wizard.sessionId = "";
    wizard.acceptedPoses = [];
    wizard.poseIndex = 0;
    wizard.finished = false;
    wizard.rejectedPose = "";
    wizard.mismatchNoticeUntil = 0;
    await renderWizardStep();
  }

  async function renderWizardStep() {
    if (wizard.step !== 3) stopPosePreviewPolling();
    if (wizard.step === 1) {
      renderWizardFrame(`
        <form class="wizard-panel" id="wizard-details-form">
          <p class="eyebrow">Step 1 of 4</p><h2>Person details</h2>
          <p class="form-intro">Enter the employee’s identifying details before beginning consent and capture.</p>
          <div class="field"><label class="field-label" for="person-name">Full name</label><input class="input" id="person-name" name="name" maxlength="150" value="${escapeHtml(wizard.name)}" autocomplete="name" required></div>
          <div class="field"><label class="field-label" for="employee-id">Employee ID</label><input class="input mono" id="employee-id" name="employee_id" maxlength="64" value="${escapeHtml(wizard.employeeId)}" required></div>
          <div class="dialog-actions"><button class="btn btn-primary" type="submit">Continue to consent</button></div>
        </form>
      `);
      content.querySelector("#wizard-details-form").addEventListener("submit", (event) => {
        event.preventDefault();
        if (!event.currentTarget.reportValidity()) return;
        const values = new FormData(event.currentTarget);
        wizard.name = String(values.get("name")).trim();
        wizard.employeeId = String(values.get("employee_id")).trim();
        moveWizard(2);
      });
      content.querySelector("#person-name").focus();
      return;
    }

    if (wizard.step === 2) {
      renderWizardFrame('<div class="loading-surface"><span class="skeleton skeleton-line"></span><span class="skeleton skeleton-block"></span></div>');
      try {
        wizard.consent = await api("/api/consent");
      } catch (error) {
        showError(error.message, renderWizardStep);
        return;
      }
      renderWizardFrame(`
        <section class="wizard-panel" aria-labelledby="consent-heading">
          <p class="eyebrow">Step 2 of 4</p><h2 id="consent-heading">${escapeHtml(wizard.consent.title)}</h2>
          <p class="form-intro consent-intro">${escapeHtml(wizard.consent.intro)}</p>
          <div class="consent-summary">
            ${(wizard.consent.sections || []).map((section) => `<article class="consent-row">
              <span class="consent-icon">${consentIcons[section.icon] || ""}</span>
              <div><h3>${escapeHtml(section.title)}</h3><p>${escapeHtml(section.summary)}</p></div>
            </article>`).join("")}
          </div>
          <details class="consent-details">
            <summary>Read full details</summary>
            <p>${escapeHtml(wizard.consent.full_text || wizard.consent.text)}</p>
          </details>
          <label class="check-field consent-accept"><input type="checkbox" id="person-consent" required> I have read this and consent to my face data being used for attendance.</label>
          <p class="field-hint consent-alternative">Not comfortable? An admin can mark your attendance manually instead.</p>
          <div class="dialog-actions"><button class="btn btn-secondary" type="button" id="wizard-back">Back</button><button class="btn btn-primary" type="button" id="consent-continue" disabled>Continue to capture</button></div>
          <p id="consent-error" class="field-error" role="alert" hidden></p>
        </section>
      `);
      content.querySelector("#wizard-back").addEventListener("click", () => moveWizard(1));
      const consentCheckbox = content.querySelector("#person-consent");
      const consentContinue = content.querySelector("#consent-continue");
      consentCheckbox.addEventListener("change", () => {
        consentContinue.disabled = !consentCheckbox.checked;
      });
      consentContinue.addEventListener("click", async () => {
        if (!consentCheckbox.checked) {
          const error = content.querySelector("#consent-error");
          error.textContent = "Please read and accept the consent notice to continue.";
          error.hidden = false;
          return;
        }
        try {
          const started = await api("/api/register/start", {
            method: "POST",
            body: {
              name: wizard.name,
              employee_id: wizard.employeeId,
              consent: true,
              consent_version: wizard.consent.version,
            },
          });
          wizard.sessionId = started.session_id;
          wizard.consentAt = started.consent_at;
          wizard.acceptedPoses = [];
          wizard.poseIndex = 0;
          wizard.rejectedPose = "";
          wizard.mismatchNoticeUntil = 0;
          moveWizard(3);
        } catch (error) {
          const region = content.querySelector("#consent-error");
          region.textContent = error.message;
          region.hidden = false;
          showToast(error.message, "bad");
        }
      });
      content.querySelector("#person-consent").focus();
      return;
    }

    if (wizard.step === 3) {
      if (wizard.poses.every((item) => wizard.acceptedPoses.includes(item))) {
        showCaptureComplete();
        return;
      }
      wizard.lastLiveHint = "";
      const pose = wizard.poses[wizard.poseIndex] || wizard.poses[0];
      const instructions = {
        front: "Look at the camera",
        left: "Turn your head to your left",
        right: "Turn your head to your right",
        up: "Tilt your head up",
        down: "Tilt your head down",
      };
      renderWizardFrame(`
        <section class="wizard-panel capture-panel" aria-labelledby="capture-heading">
          <p class="eyebrow">Step 3 of 4</p><h2 id="capture-heading">Capture five poses</h2>
          <p class="form-intro">Only one person should be in frame. Camera frames are evaluated transiently and are not saved.</p>
          <div class="pose-tracker" aria-label="Pose capture progress">${wizard.poses.map((item) => {
            const done = wizard.acceptedPoses.includes(item);
            const rejected = !done && wizard.rejectedPose === item;
            const active = item === pose;
            return `<button type="button" class="pose-item ${done ? "is-done" : ""} ${active ? "is-active" : ""} ${rejected ? "is-rejected" : ""}" data-pose="${item}" ${done ? "" : "disabled"}>
              <span class="pose-check" aria-hidden="true">${done ? "✓" : rejected ? "!" : "○"}</span><span>${item[0].toUpperCase()}${item.slice(1)}</span>
            </button>`;
          }).join("")}</div>
          <div class="capture-layout">
            <div class="camera-preview">
              <video id="registration-video" autoplay muted playsinline aria-label="Live camera preview"></video>
              <div id="pose-camera-target" class="pose-camera-target" data-pose="${pose}" data-in-target="false" aria-hidden="true">
                <span class="pose-camera-arrow"></span><span class="pose-camera-check">✓</span>
              </div>
              ${body.dataset.debug === "1" ? `<div id="pose-debug" class="pose-debug" aria-live="polite">
                <strong id="pose-debug-direction" class="pose-debug-direction">DETECTED: NONE</strong>
                <p id="pose-debug-values" class="pose-debug-values mono"></p>
                <div class="pose-debug-actions">
                  <button class="btn btn-ghost" type="button" data-flip-axis="yaw">Left/Right look swapped: FLIP</button>
                  <button class="btn btn-ghost" type="button" data-flip-axis="pitch">Up/Down look swapped: FLIP</button>
                </div>
              </div>` : ""}
              <div id="camera-error" class="camera-message" role="alert" hidden></div>
            </div>
            <div class="capture-guidance-copy">
              <div class="capture-instruction-row">
                <div>
                  <p class="field-label">Current pose</p><h3 class="pose-instruction">${instructions[pose]}</h3>
                  <p class="capture-count mono">${wizard.acceptedPoses.length} of 5 accepted</p>
                </div>
                <figure class="pose-guide" id="pose-guide" data-pose="${pose}" data-yaw-bin="0" data-pitch-bin="0" aria-label="Animated head pose guide">
                <svg class="pose-guide-art" viewBox="0 0 180 190" focusable="false">
                  <ellipse class="pose-guide-shadow" cx="90" cy="174" rx="43" ry="7"></ellipse>
                  <g class="pose-guide-head">
                    <g class="pose-guide-face-layer">
                      <path class="pose-guide-neck" d="M68 126h44v42c-13 12-31 12-44 0z"></path>
                      <ellipse class="pose-guide-ear" cx="51" cy="89" rx="9" ry="16"></ellipse>
                      <ellipse class="pose-guide-ear" cx="129" cy="89" rx="9" ry="16"></ellipse>
                      <path class="pose-guide-face" d="M55 76c0-31 15-49 35-49s35 18 35 49v24c0 31-20 49-35 49s-35-18-35-49z"></path>
                      <path class="pose-guide-face-shade" d="M90 29c20 0 35 17 35 47v24c0 29-16 46-35 49z"></path>
                      <path class="pose-guide-hair" d="M55 77c-4-28 9-51 34-53 24-2 40 14 38 44-9-3-15-10-19-20-10 12-28 19-53 19z"></path>
                    </g>
                    <g class="pose-guide-features-layer">
                      <path class="pose-guide-brow" d="M66 81q9-6 18 0m12 0q9-6 18 0"></path>
                      <path class="pose-guide-eye" d="M68 91h13m19 0h13"></path>
                      <g class="pose-guide-nose-layer"><path class="pose-guide-nose" d="M90 88l-5 24 7 2"></path></g>
                      <path class="pose-guide-mouth" d="M79 127q11 6 22 0"></path>
                    </g>
                  </g>
                </svg>
                </figure>
              </div>
              <p id="pose-live-status" class="pose-live-status" role="status" aria-live="polite">${instructions[pose]}</p>
              <p id="pose-hold" class="pose-hold mono" hidden aria-hidden="true"><span class="pose-hold-ring" data-count="0"></span></p>
              <button type="button" class="btn btn-primary" id="capture-frame">Capture ${pose}</button>
              <button type="button" class="btn btn-secondary" id="retry-camera">Retry camera access</button>
            </div>
          </div>
          <div class="dialog-actions"><button class="btn btn-secondary" type="button" id="capture-back">Back</button></div>
        </section>
      `);
      content.querySelectorAll(".pose-item[data-pose]").forEach((button) => button.addEventListener("click", () => {
        stopPosePreviewPolling();
        wizard.poseIndex = wizard.poses.indexOf(button.dataset.pose);
        renderWizardStep();
      }));
      content.querySelector("#capture-back").addEventListener("click", () => {
        stopRegistrationCamera();
        moveWizard(2);
      });
      content.querySelectorAll("[data-flip-axis]").forEach((button) => {
        button.addEventListener("click", async () => {
          button.disabled = true;
          try {
            const result = await api("/api/debug/pose-calibration", {
              method: "POST",
              body: { axis: button.dataset.flipAxis },
            });
            setPoseLiveHint(
              `Calibration saved. Yaw ${result.yaw_sign > 0 ? "normal" : "flipped"}, pitch ${result.pitch_sign > 0 ? "normal" : "flipped"}.`,
            );
          } catch (error) {
            setPoseLiveHint(error.payload?.error || "Could not save pose calibration.");
          } finally {
            button.disabled = false;
          }
        });
      });
      content.querySelector("#capture-frame").addEventListener("click", () => captureRegistrationFrame(false));
      content.querySelector("#retry-camera").addEventListener("click", startRegistrationCamera);
      await startRegistrationCamera();
      return;
    }

    if (wizard.step === 4) {
      const consentTime = wizard.consentAt
        ? formatDateTime(wizard.consentAt, { includeTz: true })
        : "—";
      renderWizardFrame(`
        <section class="wizard-panel" aria-labelledby="review-heading">
          <p class="eyebrow">Step 4 of 4</p><h2 id="review-heading">Review and finish</h2>
          <p class="form-intro">Confirm the person’s details and consent before completing enrollment.</p>
          <dl class="review-list">
            <div><dt>Name</dt><dd>${escapeHtml(wizard.name)}</dd></div>
            <div><dt>Employee ID</dt><dd class="mono">${escapeHtml(wizard.employeeId)}</dd></div>
            <div><dt>Consent version</dt><dd class="mono">${escapeHtml(wizard.consent?.version || "")}</dd></div>
            <div><dt>Consent time</dt><dd class="mono">${escapeHtml(consentTime)}</dd></div>
          </dl>
          <ul class="pose-check-list" aria-label="Five captured poses">
            ${wizard.poses.map((pose) => `<li><span aria-hidden="true">✓</span>${escapeHtml(pose)}</li>`).join("")}
          </ul>
          <p id="finish-status" class="form-intro" role="status" aria-live="polite"></p>
          <div id="finish-error" class="notice notice-error" role="alert" hidden></div>
          <div class="dialog-actions"><button class="btn btn-secondary" type="button" id="review-back">Retake poses</button><button class="btn btn-primary" type="button" id="finish-registration">Complete registration</button></div>
        </section>
      `);
      content.querySelector("#review-back").addEventListener("click", () => {
        wizard.acceptedPoses = [];
        wizard.poseIndex = 0;
        moveWizard(3);
      });
      const finishButton = content.querySelector("#finish-registration");
      const finishStatus = content.querySelector("#finish-status");
      const finishError = content.querySelector("#finish-error");
      const finish = async () => {
        if (finishButton.disabled) return;
        finishButton.disabled = true;
        finishButton.textContent = "Saving…";
        finishStatus.textContent = "Saving registration…";
        finishError.hidden = true;
        finishError.replaceChildren();
        try {
          const result = await api("/api/register/finish", {
            method: "POST",
            body: { session_id: wizard.sessionId },
          });
          if (!result.user || result.status !== "registered") {
            throw new Error("The server could not confirm registration.");
          }
          wizard.finished = true;
          renderRegistrationSuccess(result.user.name);
        } catch (error) {
          finishButton.disabled = false;
          finishButton.textContent = "Complete registration";
          finishStatus.textContent = "";
          let message = "Registration could not be completed. Please retry.";
          let restart = false;
          if (error.status === 409 && error.payload?.code === "registration_requires_recapture") {
            message = error.payload.error;
            restart = true;
          } else if (error.status === 409 && error.payload?.matched_user?.name) {
            message = `This face is already registered as ${error.payload.matched_user.name}`;
          } else if (error.status === 409) {
            message = "This employee ID is already registered.";
          } else if (error.status === 410) {
            message = "Session expired, please start again";
            restart = true;
          } else if (error.status === 404) {
            message = error.payload?.error || "Registration session was not found. Please restart.";
            restart = true;
          } else if (error.status === 422) {
            message = error.payload?.error || "Face samples in this registration session do not match the same person. Please restart registration.";
            restart = true;
          } else if (error.status === 400) {
            message = error.payload?.error || "The registration details were rejected.";
          } else if (error.status === 500) {
            message = "Server error, check the terminal.";
          } else if (error.status) {
            message = error.payload?.error || "The server could not complete registration.";
          } else if (!error.status) {
            message = "Could not reach the server. Check your connection and retry.";
          }
          finishError.textContent = message;
          finishError.hidden = false;
          const action = document.createElement("button");
          action.type = "button";
          action.className = "btn btn-secondary";
          action.textContent = restart ? "Restart" : "Retry";
          action.addEventListener("click", () => {
            if (restart) renderRegistration();
            else finish();
          });
          finishError.append(action);
        }
      };
      finishButton.addEventListener("click", finish);
      return;
    }
  }

  function renderRegistrationSuccess(name) {
    renderWizardFrame(`
      <section class="wizard-panel registration-success" aria-labelledby="registration-success-heading">
        <svg class="registration-success-icon icon icon-lg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
          <circle cx="12" cy="12" r="10"></circle><path d="m7 12 3 3 7-7"></path>
        </svg>
        <p class="eyebrow">Registration complete</p>
        <h2 id="registration-success-heading">Registered successfully</h2>
        <p class="registration-success-name">${escapeHtml(name)}</p>
        <p class="form-intro">Encrypted face data has been saved. No photos were stored.</p>
        <div class="dialog-actions">
          <button class="btn btn-secondary" type="button" id="register-another">Register another person</button>
          <a class="btn btn-primary" href="/admin/people">Go to People</a>
        </div>
      </section>
    `);
    content.querySelector("#register-another").addEventListener("click", renderRegistration);
  }

  async function startRegistrationCamera() {
    const video = content.querySelector("#registration-video");
    const errorRegion = content.querySelector("#camera-error");
    if (!video || !errorRegion) return;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera access is not available in this browser.");
      const activeStream = wizard.stream?.getTracks().some((track) => track.readyState === "live");
      if (!activeStream) {
        stopRegistrationCamera();
        wizard.stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user" }, audio: false });
      }
      video.srcObject = wizard.stream;
      errorRegion.hidden = true;
      content.querySelector("#capture-frame").disabled = false;
      startPosePreviewPolling();
    } catch (error) {
      errorRegion.textContent = "Camera permission is needed for enrollment. Allow camera access and retry.";
      errorRegion.hidden = false;
      content.querySelector("#capture-frame").disabled = true;
    }
  }

  function stopRegistrationCamera() {
    stopPosePreviewPolling();
    wizard.frameController?.abort();
    wizard.frameController = null;
    if (wizard.stream) {
      wizard.stream.getTracks().forEach((track) => track.stop());
      wizard.stream = null;
    }
    const video = content.querySelector("#registration-video");
    if (video) video.srcObject = null;
  }

  function stopPosePreviewPolling(resetHold = true) {
    wizard.previewActive = false;
    wizard.previewGeneration += 1;
    wizard.previewController?.abort();
    wizard.previewController = null;
    if (wizard.previewTimer) {
      window.clearTimeout(wizard.previewTimer);
      wizard.previewTimer = null;
    }
    if (resetHold) {
      wizard.previewHold = 0;
      const hold = content.querySelector("#pose-hold");
      if (hold) hold.hidden = true;
    }
  }

  function startPosePreviewPolling() {
    stopPosePreviewPolling();
    if (wizard.step !== 3 || document.visibilityState === "hidden") return;
    wizard.previewActive = true;
    const generation = wizard.previewGeneration;
    pollPosePreview(generation);
  }

  function setPoseLiveHint(message, isError = false) {
    const hint = content.querySelector("#pose-live-status");
    if (!hint || !message) return;
    wizard.lastLiveHint = message;
    hint.textContent = message;
    hint.classList.toggle("is-error", Boolean(isError));
  }

  function updatePosePreview(data) {
    const guide = content.querySelector("#pose-guide");
    const cameraTarget = content.querySelector("#pose-camera-target");
    const hold = content.querySelector("#pose-hold");
    if (!guide || !cameraTarget) return;

    const yaw = Number.isFinite(data.yaw_delta) ? data.yaw_delta : 0;
    const pitch = Number.isFinite(data.pitch_delta) ? data.pitch_delta : 0;
    const yawBin = Math.max(-4, Math.min(4, Math.round(yaw / 0.55 * 4)));
    const pitchBin = Math.max(-4, Math.min(4, Math.round(pitch / 0.4 * 4)));
    guide.dataset.yawBin = String(yawBin);
    guide.dataset.pitchBin = String(pitchBin);
    const directions = ["front", "left", "right", "up", "down"];
    const targetDirection = wizard.poses[wizard.poseIndex];
    const detectedDirection = directions.includes(data.direction_detected)
      ? data.direction_detected
      : "none";
    cameraTarget.dataset.pose = targetDirection;
    guide.dataset.pose = targetDirection;
    cameraTarget.dataset.detected = detectedDirection;
    cameraTarget.dataset.inTarget = String(
      Boolean(data.face_found && data.in_target && detectedDirection === targetDirection),
    );

    const debug = content.querySelector("#pose-debug");
    if (data.debug_metrics && debug) {
      const { yaw_delta, pitch_delta, direction_detected } = data.debug_metrics;
      const directionLabel = content.querySelector("#pose-debug-direction");
      const valueLabel = content.querySelector("#pose-debug-values");
      if (directionLabel) directionLabel.textContent = `DETECTED: ${(direction_detected || "none").toUpperCase()}`;
      if (valueLabel) {
        const format = (value) => Number.isFinite(value) ? Number(value).toFixed(2) : "—";
        valueLabel.textContent = [
          `yaw_delta ${format(yaw_delta)}`,
          `pitch_delta ${format(pitch_delta)}`,
        ].join(" · ");
      }
    }

    if (Date.now() < wizard.mismatchNoticeUntil) {
      wizard.previewHold = 0;
      if (hold) hold.hidden = true;
      return;
    }

    if (
      data.face_found &&
      data.in_target &&
      detectedDirection === targetDirection
    ) {
      wizard.previewHold += 1;
      const count = Math.min(wizard.previewHold, 5);
      if (hold) {
        hold.hidden = false;
        hold.querySelector(".pose-hold-ring").dataset.count = String(count);
      }
      setPoseLiveHint("Perfect, hold still", false);
    } else {
      wizard.previewHold = 0;
      if (hold) hold.hidden = true;
      setPoseLiveHint(data.hint || (
        data.face_found ? "A little more" : "Face not found, look at the camera"
      ), false);
    }
  }

  async function requestPosePreview(blob, pose, signal) {
    return api("/api/register/pose-preview", {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Registration-Session": wizard.sessionId,
        "X-Pose": pose,
      },
      body: blob,
      signal,
    });
  }

  async function captureVideoFrame(video) {
    if (!video || !video.videoWidth || !video.videoHeight) return null;
    const maxSide = 640;
    const scale = Math.min(1, maxSide / Math.max(video.videoWidth, video.videoHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Could not prepare a frame from the camera.");
    // drawImage reads the untransformed video frame; the CSS selfie mirror is display-only.
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.86));
  }

  async function pollPosePreview(generation) {
    let nextPollDelay = 250;
    if (
      !wizard.previewActive ||
      generation !== wizard.previewGeneration ||
      wizard.step !== 3 ||
      document.visibilityState === "hidden"
    ) return;
    if (wizard.previewInFlight || wizard.autoCapturePending) {
      wizard.previewTimer = window.setTimeout(() => pollPosePreview(generation), nextPollDelay);
      return;
    }

    const video = content.querySelector("#registration-video");
    if (!video || !video.videoWidth || !video.videoHeight || !wizard.sessionId) {
      wizard.previewTimer = window.setTimeout(() => pollPosePreview(generation), nextPollDelay);
      return;
    }

    wizard.previewInFlight = true;
    const controller = new AbortController();
    wizard.previewController = controller;
    try {
      const blob = await captureVideoFrame(video);
      if (!blob) throw new Error("Could not capture a preview frame.");
      if (!wizard.previewActive || generation !== wizard.previewGeneration) return;
      const pose = wizard.poses[wizard.poseIndex];
      const result = await requestPosePreview(blob, pose, controller.signal);
      if (wizard.previewActive && generation === wizard.previewGeneration && wizard.step === 3 && pose === wizard.poses[wizard.poseIndex]) {
        updatePosePreview(result);
        if (result.in_target && result.face_found && wizard.previewHold >= 5 && Date.now() >= wizard.mismatchNoticeUntil) {
          wizard.autoCapturePending = true;
          stopPosePreviewPolling(false);
          captureRegistrationFrame(true);
          return;
        }
      }
    } catch (error) {
      if (wizard.previewActive && generation === wizard.previewGeneration) {
        wizard.previewHold = 0;
        const hold = content.querySelector("#pose-hold");
        if (hold) hold.hidden = true;
        if (error.status === 429) {
          nextPollDelay = 500;
        } else {
          setPoseLiveHint("Live guidance unavailable, use the Capture button");
          stopPosePreviewPolling();
        }
      }
    } finally {
      wizard.previewInFlight = false;
      if (wizard.previewController === controller) wizard.previewController = null;
      if (wizard.previewActive && generation === wizard.previewGeneration && wizard.step === 3) {
        wizard.previewTimer = window.setTimeout(() => pollPosePreview(generation), nextPollDelay);
      }
    }
  }

  async function captureRegistrationFrame(automatic) {
    const video = content.querySelector("#registration-video");
    const button = content.querySelector("#capture-frame");
    if (!video || !video.videoWidth || !video.videoHeight || !wizard.sessionId) {
      setPoseLiveHint("Live guidance unavailable, use the Capture button");
      return;
    }
    stopPosePreviewPolling(!automatic);
    wizard.autoCapturePending = automatic;
    const controller = new AbortController();
    wizard.frameController = controller;
    button.disabled = true;
    if (!automatic) {
      wizard.mismatchNoticeUntil = 0;
      setPoseLiveHint("Checking your pose", false);
    }
    try {
      const blob = await captureVideoFrame(video);
      if (!blob) throw new Error("Could not capture a frame from the camera.");
      const currentPose = wizard.poses[wizard.poseIndex];
      const data = new FormData();
      data.append("frame", blob, "capture.jpg");
      data.append("session_id", wizard.sessionId);
      data.append("pose", currentPose);
      const resultData = await api("/api/register/frame", {
        method: "POST",
        body: data,
        signal: controller.signal,
      });
      if (!resultData.accepted) {
        if (resultData.status === "complete") {
          wizard.acceptedPoses = [...wizard.poses];
          showCaptureComplete();
          return;
        }
        if (resultData.code === "identity_mismatch") {
          wizard.rejectedPose = currentPose;
          wizard.mismatchNoticeUntil = Date.now() + 3000;
          wizard.previewHold = 0;
          const chip = content.querySelector(`.pose-item[data-pose="${currentPose}"]`);
          if (chip) {
            chip.classList.add("is-rejected");
            const chipCheck = chip.querySelector(".pose-check");
            if (chipCheck) chipCheck.textContent = "!";
          }
          setPoseLiveHint(
            resultData.reason || "This looks like a different person. Registration needs one person for all poses.",
            true,
          );
          return;
        }
        setPoseLiveHint(resultData.reason || "A little more", false);
        return;
      }
      wizard.rejectedPose = "";
      wizard.mismatchNoticeUntil = 0;
      setPoseLiveHint("Perfect, hold still", false);
      if (resultData.accepted) {
        wizard.autoCapturePending = false;
        if (!wizard.acceptedPoses.includes(currentPose)) wizard.acceptedPoses.push(currentPose);
        const nextPose = wizard.poses.findIndex((item) => !wizard.acceptedPoses.includes(item));
        if (nextPose >= 0) wizard.poseIndex = nextPose;
        if (wizard.poses.every((item) => wizard.acceptedPoses.includes(item))) {
          showCaptureComplete();
        } else {
          renderWizardStep();
        }
      }
    } catch (error) {
      if (error.status === 409 && error.payload?.code === "already_complete") {
        wizard.acceptedPoses = [...wizard.poses];
        showCaptureComplete();
      } else if (
        error.payload?.code === "registration_requires_recapture"
        || error.payload?.code === "identity_mismatch_cancelled"
      ) {
        stopRegistrationCamera();
        wizard.sessionId = "";
        if (error.payload?.code === "identity_mismatch_cancelled") {
          wizard.rejectedPose = wizard.poses[wizard.poseIndex] || "";
          const chip = content.querySelector(`.pose-item[data-pose="${wizard.rejectedPose}"]`);
          if (chip) {
            chip.classList.add("is-rejected");
            const chipCheck = chip.querySelector(".pose-check");
            if (chipCheck) chipCheck.textContent = "!";
          }
        }
        setPoseLiveHint(error.payload.error || error.payload.reason, true);
        if (button.isConnected) button.disabled = true;
        const status = document.getElementById("pose-live-status");
        if (status && !document.getElementById("registration-restart")) {
          const restartButton = document.createElement("button");
          restartButton.id = "registration-restart";
          restartButton.type = "button";
          restartButton.className = "btn btn-secondary";
          restartButton.textContent = "Restart registration";
          restartButton.addEventListener("click", renderRegistration);
          status.insertAdjacentElement("afterend", restartButton);
        }
      } else if (!controller.signal.aborted) {
        setPoseLiveHint(error.payload?.error || "Live guidance unavailable, use the Capture button", false);
      }
    } finally {
      wizard.autoCapturePending = false;
      if (wizard.frameController === controller) wizard.frameController = null;
      if (button.isConnected && wizard.sessionId) button.disabled = false;
      if (button.isConnected && wizard.step === 3 && wizard.sessionId && document.visibilityState !== "hidden") {
        startPosePreviewPolling();
      }
    }
  }

  function showCaptureComplete() {
    stopRegistrationCamera();
    if (wizard.completionTimer) window.clearTimeout(wizard.completionTimer);
    wizard.completionTimer = null;
    renderWizardFrame(`
      <section class="wizard-panel capture-complete" aria-labelledby="capture-complete-heading">
        <p class="eyebrow">Step 3 of 4</p>
        <h2 id="capture-complete-heading">All 5 poses captured</h2>
        <p class="form-intro" role="status" aria-live="polite">Your camera is off. Opening review…</p>
      </section>
    `);
    wizard.completionTimer = window.setTimeout(() => {
      wizard.completionTimer = null;
      moveWizard(4);
    }, 800);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      stopPosePreviewPolling();
    } else if (wizard.step === 3 && wizard.stream) {
      startPosePreviewPolling();
    }
  });

  window.addEventListener("beforeunload", (event) => {
    if (page === "registration" && wizard.sessionId && !wizard.finished) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  function setPageTitle(value) {
    const title = document.getElementById("page-title");
    const section = document.getElementById("page-section");
    document.title = `${value} — Presence`;
    if (title) title.textContent = value;
    if (section) section.textContent = value;
  }

  async function renderPage() {
    if (refreshTimer) {
      window.clearInterval(refreshTimer);
      refreshTimer = null;
    }
    const renderers = {
      today: async () => {
        setPageTitle("Today");
        await loadToday({ initial: true });
        startTodayRefresh();
      },
      attendance: renderAttendance,
      reports: renderReports,
      people: renderPeople,
      kiosks: renderKiosks,
      holidays: renderHolidays,
      audit: renderAudit,
      settings: renderSettings,
      registration: renderRegistration,
    };
    const renderer = renderers[page];
    if (renderer) await renderer();
    else setContent(showEmpty("Page not found", "Use the navigation to choose an admin section."));
  }

  const navToggle = document.getElementById("nav-toggle");
  navToggle?.addEventListener("click", () => {
    const sidebar = document.getElementById("admin-sidebar");
    const expanded = navToggle.getAttribute("aria-expanded") === "true";
    navToggle.setAttribute("aria-expanded", String(!expanded));
    sidebar.classList.toggle("is-open", !expanded);
  });

  document.querySelector(".sidebar-account form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.currentTarget.querySelector("button");
    button.disabled = true;
    try {
      await api("/auth/logout", { method: "POST" });
      window.location.assign("/admin/login?logged_out=1");
    } catch (error) {
      button.disabled = false;
      showToast(error.message, "bad");
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (page === "today" && !document.hidden) loadToday();
  });

  window.addEventListener("popstate", () => {
    if (page === "attendance") renderAttendance();
    if (page === "people") renderPeople();
    if (page === "audit") renderAudit();
    if (page === "reports") renderReports();
  });

  renderPage();
})();
