(() => {
  "use strict";

  const KARACHI_TZ = "Asia/Karachi";
  const MONTHS_SHORT = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
  ];

  let activeFormat = null;

  function normalizeFormat(value) {
    if (typeof value === "string") {
      const cleaned = value.trim().toLowerCase();
      if (cleaned === "12h" || cleaned === "24h") return cleaned;
    }
    return "12h";
  }

  function getFormat() {
    if (activeFormat) return activeFormat;
    const fromBody = document.body?.dataset?.timeFormat;
    activeFormat = normalizeFormat(fromBody);
    return activeFormat;
  }

  function setFormat(value) {
    const normalized = normalizeFormat(value);
    activeFormat = normalized;
    if (document.body) {
      document.body.dataset.timeFormat = normalized;
    }
    return normalized;
  }

  function extractKarachiParts(value) {
    if (value === null || value === undefined || value === "") return null;
    if (typeof value === "string") {
      const text = value.trim();
      if (!text) return null;
      const m24 = text.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/);
      if (m24) {
        const hour = Number(m24[1]);
        const minute = Number(m24[2]);
        const second = Number(m24[3] || 0);
        if (hour >= 0 && hour <= 23 && minute >= 0 && minute <= 59 && second >= 0 && second <= 59) {
          return { hour, minute, second, hasDate: false };
        }
      }
      const m12 = text.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)$/i);
      if (m12) {
        const h12 = Number(m12[1]);
        const minute = Number(m12[2]);
        const second = Number(m12[3] || 0);
        const period = m12[4].toUpperCase();
        if (h12 >= 1 && h12 <= 12 && minute >= 0 && minute <= 59 && second >= 0 && second <= 59) {
          const hour = h12 === 12
            ? (period === "AM" ? 0 : 12)
            : (period === "PM" ? h12 + 12 : h12);
          return { hour, minute, second, hasDate: false };
        }
      }
    }

    const parsed = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(parsed.getTime())) return null;

    const parts = Object.fromEntries(
      new Intl.DateTimeFormat("en-GB", {
        timeZone: KARACHI_TZ,
        year: "numeric",
        month: "numeric",
        day: "numeric",
        weekday: "short",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hourCycle: "h23",
      })
        .formatToParts(parsed)
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, part.value]),
    );
    const monthIndex = Math.max(0, Math.min(11, Number(parts.month) - 1));
    return {
      year: Number(parts.year),
      month: Number(parts.month),
      monthShort: MONTHS_SHORT[monthIndex],
      day: Number(parts.day),
      weekdayShort: parts.weekday,
      hour: Number(parts.hour) % 24,
      minute: Number(parts.minute),
      second: Number(parts.second),
      hasDate: true,
    };
  }

  function formatClockParts(hour, minute, second = 0, { seconds = false, format = null } = {}) {
    const fmt = format ? normalizeFormat(format) : getFormat();
    const mm = String(minute).padStart(2, "0");
    const ss = String(second).padStart(2, "0");
    if (fmt === "24h") {
      const hh = String(hour).padStart(2, "0");
      return seconds ? `${hh}:${mm}:${ss}` : `${hh}:${mm}`;
    }
    const period = hour >= 12 ? "PM" : "AM";
    const h12 = hour % 12 === 0 ? 12 : hour % 12;
    return seconds ? `${h12}:${mm}:${ss} ${period}` : `${h12}:${mm} ${period}`;
  }

  function formatTime(value, { seconds = false, format = null, empty = "—" } = {}) {
    if (value === null || value === undefined || value === "") return empty;
    const parts = extractKarachiParts(value);
    if (!parts) return String(value);
    return formatClockParts(parts.hour, parts.minute, parts.second, { seconds, format });
  }

  function formatDate(value, options = { timeZone: KARACHI_TZ, year: "numeric", month: "short", day: "numeric" }) {
    if (!value) return "—";
    const parsed = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(parsed.getTime())) return String(value);
    return new Intl.DateTimeFormat("en-PK", { timeZone: KARACHI_TZ, ...options }).format(parsed);
  }

  function formatDateTime(value, { seconds = false, includeTz = false, format = null, empty = "—" } = {}) {
    if (value === null || value === undefined || value === "") return empty;
    const parts = extractKarachiParts(value);
    if (!parts) return String(value);
    if (!parts.hasDate) {
      return formatClockParts(parts.hour, parts.minute, parts.second, { seconds, format });
    }
    const timeStr = formatClockParts(parts.hour, parts.minute, parts.second, { seconds, format });
    return `${parts.day} ${parts.monthShort} ${parts.year}, ${timeStr}${includeTz ? " PKT" : ""}`;
  }

  function formatGeneratedAt(value, { format = null } = {}) {
    if (!value) return "Generated time unavailable";
    const parts = extractKarachiParts(value);
    if (!parts || !parts.hasDate) return "Generated time unavailable";
    const timeStr = formatClockParts(parts.hour, parts.minute, parts.second, { seconds: false, format });
    return `Generated: ${parts.day} ${parts.monthShort} ${parts.year}, ${timeStr} PKT`;
  }

  function formatHourTick(hour24, { format = null } = {}) {
    return formatClockParts(hour24, 0, 0, { seconds: false, format });
  }

  function to12HourParts(value) {
    if (value === null || value === undefined || value === "") {
      return { time: "", period: "AM" };
    }
    const parts = extractKarachiParts(value);
    if (!parts) return { time: "", period: "AM" };
    const period = parts.hour >= 12 ? "PM" : "AM";
    const h12 = parts.hour % 12 === 0 ? 12 : parts.hour % 12;
    return {
      time: `${h12}:${String(parts.minute).padStart(2, "0")}`,
      period,
    };
  }

  function to24HourValue(value) {
    if (value === null || value === undefined || value === "") return "";
    const parts = extractKarachiParts(value);
    if (!parts) return "";
    return `${String(parts.hour).padStart(2, "0")}:${String(parts.minute).padStart(2, "0")}`;
  }

  function parseInputTo24Hour(rawTime, period = "AM", use12h = true) {
    const text = String(rawTime || "").trim();
    if (!text) return "";
    const explicit12 = text.match(/^(\d{1,2}):(\d{2})\s*(AM|PM)$/i);
    if (explicit12) {
      const h12 = Number(explicit12[1]);
      const mm = Number(explicit12[2]);
      const p = explicit12[3].toUpperCase();
      if (h12 < 1 || h12 > 12 || mm < 0 || mm > 59) return null;
      const h24 = h12 === 12 ? (p === "AM" ? 0 : 12) : (p === "PM" ? h12 + 12 : h12);
      return `${String(h24).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
    }
    const m = text.match(/^(\d{1,2}):(\d{2})$/);
    if (!m) return null;
    const h = Number(m[1]);
    const mm = Number(m[2]);
    if (mm < 0 || mm > 59) return null;
    if (!use12h) {
      if (h < 0 || h > 23) return null;
      return `${String(h).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
    }
    // In 12h mode, interpret 1..12 with AM/PM selector, or accept 0 / 13..23 directly as 24h fallback.
    if (h === 0 || (h >= 13 && h <= 23)) {
      return `${String(h).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
    }
    if (h < 1 || h > 12) return null;
    const cleanPeriod = String(period || "AM").toUpperCase() === "PM" ? "PM" : "AM";
    const h24 = h === 12 ? (cleanPeriod === "AM" ? 0 : 12) : (cleanPeriod === "PM" ? h + 12 : h);
    return `${String(h24).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  }

  window.PresenceTime = {
    KARACHI_TZ,
    normalizeFormat,
    getFormat,
    setFormat,
    extractKarachiParts,
    formatTime,
    formatDate,
    formatDateTime,
    formatGeneratedAt,
    formatHourTick,
    to12HourParts,
    to24HourValue,
    parseInputTo24Hour,
  };
})();
