"""Runtime-editable settings service with DB overrides, immediate cache refresh, and audit logging."""

from __future__ import annotations

import re
import threading
from datetime import datetime, time, timedelta
from typing import Any

from flask import Flask, current_app, has_app_context
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.extensions import db
from app.models.admin import Admin
from app.models.setting import Setting
from app.services.audit import record_audit
from app.time_format import VALID_TIME_FORMATS, format_time
from app.timezone import KARACHI_TZ, KARACHI_TZ_NAME, now_karachi

SETTING_GROUPS: dict[str, tuple[str, ...]] = {
    "work_hours": ("WORK_START", "LATE_AFTER", "WORK_END", "WORKING_DAYS"),
    "check_in": ("KIOSK_MODE", "MIN_CHECKOUT_GAP_MINUTES"),
    "display": ("TIME_FORMAT",),
}

EDITABLE_SETTING_KEYS: tuple[str, ...] = tuple(
    key for keys in SETTING_GROUPS.values() for key in keys
)

_KEY_ALIASES: dict[str, str] = {
    "WORK_START": "WORK_START",
    "work_start": "WORK_START",
    "LATE_AFTER": "LATE_AFTER",
    "late_after": "LATE_AFTER",
    "late_after_minutes": "LATE_AFTER",
    "WORK_END": "WORK_END",
    "work_end": "WORK_END",
    "WORKING_DAYS": "WORKING_DAYS",
    "working_days": "WORKING_DAYS",
    "working_day_indices": "WORKING_DAYS",
    "KIOSK_MODE": "KIOSK_MODE",
    "kiosk_mode": "KIOSK_MODE",
    "MIN_CHECKOUT_GAP_MINUTES": "MIN_CHECKOUT_GAP_MINUTES",
    "min_checkout_gap_minutes": "MIN_CHECKOUT_GAP_MINUTES",
    "TIME_FORMAT": "TIME_FORMAT",
    "time_format": "TIME_FORMAT",
}

_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_DAY_TOKEN_MAP = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}

_FALLBACK_DEFAULTS: dict[str, Any] = {
    "WORK_START": "09:00",
    "LATE_AFTER": 15,
    "WORK_END": "17:00",
    "WORKING_DAYS": "0,1,2,3,4",
    "KIOSK_MODE": "auto",
    "MIN_CHECKOUT_GAP_MINUTES": 60,
    "TIME_FORMAT": "12h",
}


def _parse_hhmm(raw: Any, label: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{label} must use HH:MM format (for example 09:00).")
    cleaned = raw.strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", cleaned)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
        raise ValueError(f"{label} must be a valid 24-hour time between 00:00 and 23:59.")
    match_12 = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(AM|PM)", cleaned, re.IGNORECASE)
    if match_12:
        hour12 = int(match_12.group(1))
        minute = int(match_12.group(2))
        period = match_12.group(3).upper()
        if 1 <= hour12 <= 12 and 0 <= minute <= 59:
            hour24 = 0 if (hour12 == 12 and period == "AM") else (
                12 if (hour12 == 12 and period == "PM") else (
                    hour12 + 12 if period == "PM" else hour12
                )
            )
            return f"{hour24:02d}:{minute:02d}"
    raise ValueError(f"{label} must be a valid time (for example 09:00).")


def _parse_int_range(raw: Any, *, label: str, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{label} must be a whole number between {minimum} and {maximum}.")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ValueError(
                f"{label} must be a whole number between {minimum} and {maximum}."
            ) from exc
    else:
        raise ValueError(f"{label} must be a whole number between {minimum} and {maximum}.")
    if value < minimum or value > maximum:
        raise ValueError(f"{label} must be between {minimum} and {maximum}.")
    return value


def _parse_working_days_canonical(raw: Any) -> str:
    tokens: list[Any]
    if isinstance(raw, str):
        tokens = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        tokens = list(raw)
    else:
        raise ValueError("Select at least one valid working day (Monday through Sunday).")

    days: set[int] = set()
    for token in tokens:
        if isinstance(token, bool):
            raise ValueError("Working days must contain valid weekday indices (0-6).")
        if isinstance(token, int):
            if 0 <= token <= 6:
                days.add(token)
                continue
            raise ValueError("Working day numbers must be between 0 (Monday) and 6 (Sunday).")
        cleaned = str(token).strip().lower()
        if cleaned.isdigit():
            val = int(cleaned)
            if 0 <= val <= 6:
                days.add(val)
                continue
        if cleaned in _DAY_TOKEN_MAP:
            days.add(_DAY_TOKEN_MAP[cleaned])
            continue
        raise ValueError(f"Unknown working day: {token!r}.")

    if not days:
        raise ValueError("Select at least one working day.")
    return ",".join(str(day) for day in sorted(days))


def _parse_kiosk_mode(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Kiosk mode must be auto, check_in, or check_out.")
    cleaned = raw.strip().lower()
    if cleaned not in {"auto", "check_in", "check_out"}:
        raise ValueError("Kiosk mode must be auto, check_in, or check_out.")
    return cleaned


def _parse_time_format(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Time format must be 12h or 24h.")
    cleaned = raw.strip().lower()
    if cleaned not in VALID_TIME_FORMATS:
        raise ValueError("Time format must be 12h or 24h.")
    return cleaned


def validate_setting_value(key: str, raw: Any) -> Any:
    """Validate and coerce one editable setting key, raising ValueError with plain language."""
    if key == "WORK_START":
        return _parse_hhmm(raw, "Work start time")
    if key == "WORK_END":
        return _parse_hhmm(raw, "Work end time")
    if key == "LATE_AFTER":
        return _parse_int_range(raw, label="Late threshold", minimum=0, maximum=240)
    if key == "WORKING_DAYS":
        return _parse_working_days_canonical(raw)
    if key == "KIOSK_MODE":
        return _parse_kiosk_mode(raw)
    if key == "MIN_CHECKOUT_GAP_MINUTES":
        return _parse_int_range(raw, label="Minimum check-out gap", minimum=0, maximum=720)
    if key == "TIME_FORMAT":
        return _parse_time_format(raw)
    raise ValueError(f"Setting {key!r} is not editable.")


def _serialize_db_value(value: Any) -> str:
    return str(value)


def _deserialize_db_value(key: str, raw_str: str) -> Any:
    return validate_setting_value(key, raw_str)


class SettingsCache:
    """Thread-safe cache of DB setting overrides layered on top of Flask config."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded = False
        self._overrides: dict[str, Any] = {}

    def invalidate(self) -> None:
        with self._lock:
            self._loaded = False
            self._overrides = {}

    def refresh(self) -> dict[str, Any]:
        loaded = self._query_db_overrides()
        with self._lock:
            if loaded is not None:
                self._overrides = loaded
                self._loaded = True
            return dict(self._overrides)

    def _query_db_overrides(self) -> dict[str, Any] | None:
        if not has_app_context():
            return None
        try:
            rows = Setting.query.filter(Setting.key.in_(EDITABLE_SETTING_KEYS)).all()
        except (OperationalError, ProgrammingError):
            # Table may not exist yet before db.create_all() runs.
            return None
        overrides: dict[str, Any] = {}
        for row in rows:
            try:
                overrides[row.key] = _deserialize_db_value(row.key, row.value)
            except ValueError:
                continue
        return overrides

    def overrides(self) -> dict[str, Any]:
        with self._lock:
            if self._loaded:
                return dict(self._overrides)
        loaded = self._query_db_overrides()
        if loaded is None:
            return {}
        with self._lock:
            self._overrides = loaded
            self._loaded = True
            return dict(self._overrides)


def get_settings_cache(app: Flask | None = None) -> SettingsCache:
    target_app = app or current_app
    cache = target_app.extensions.get("settings_cache")
    if cache is None:
        cache = SettingsCache()
        target_app.extensions["settings_cache"] = cache
    return cache


def capture_settings_defaults(app: Flask) -> None:
    """Snapshot baseline config values for editable settings before any DB overrides."""
    defaults: dict[str, Any] = {}
    for key in EDITABLE_SETTING_KEYS:
        raw = app.config.get(key, _FALLBACK_DEFAULTS[key])
        try:
            defaults[key] = validate_setting_value(key, raw)
        except ValueError:
            defaults[key] = _FALLBACK_DEFAULTS[key]
        app.config[key] = defaults[key]
    app.config["WORKDAY_START_TIME"] = defaults["WORK_START"]
    app.config["LATE_AFTER_MINUTES"] = defaults["LATE_AFTER"]
    app.extensions["settings_defaults"] = defaults


def get_settings_defaults(app: Flask | None = None) -> dict[str, Any]:
    target_app = app or (current_app if has_app_context() else None)
    if target_app is not None and "settings_defaults" in target_app.extensions:
        return dict(target_app.extensions["settings_defaults"])
    return dict(_FALLBACK_DEFAULTS)


def get_setting(key: str, default: Any = None) -> Any:
    """Return effective setting value: DB Setting override -> Flask config -> default."""
    if not has_app_context():
        return default if default is not None else _FALLBACK_DEFAULTS.get(key)
    overrides = get_settings_cache().overrides()
    if key in overrides:
        return overrides[key]
    if key in current_app.config:
        val = current_app.config[key]
        if key in EDITABLE_SETTING_KEYS:
            try:
                return validate_setting_value(key, val)
            except ValueError:
                return default if default is not None else _FALLBACK_DEFAULTS.get(key)
        return val
    return default if default is not None else _FALLBACK_DEFAULTS.get(key)


def _sync_app_config(values: dict[str, Any]) -> None:
    if not has_app_context():
        return
    for key, val in values.items():
        current_app.config[key] = val
    if "WORK_START" in values:
        current_app.config["WORKDAY_START_TIME"] = values["WORK_START"]
    if "LATE_AFTER" in values:
        current_app.config["LATE_AFTER_MINUTES"] = values["LATE_AFTER"]


def _time_to_minutes(hhmm: str) -> int:
    hour, minute = (int(part) for part in hhmm.split(":", 1))
    return hour * 60 + minute


def _compute_late_cutoff_hhmm(work_start: str, late_after: int) -> str:
    hour, minute = (int(part) for part in work_start.split(":", 1))
    dt = datetime.combine(
        datetime(2026, 1, 1).date(),
        time(hour=hour, minute=minute),
        tzinfo=KARACHI_TZ,
    ) + timedelta(minutes=late_after)
    return dt.strftime("%H:%M")


def save_settings(
    updates: dict[str, Any],
    *,
    admin: Admin,
    ip: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Validate and persist editable settings overrides, log audit diff, and refresh cache."""
    if not isinstance(updates, dict) or not updates:
        return {"error": "Provide at least one setting to update."}, 400

    normalized_updates: dict[str, Any] = {}
    for raw_key, raw_val in updates.items():
        canonical = _KEY_ALIASES.get(str(raw_key))
        if canonical is None:
            return {"error": f"Setting '{raw_key}' cannot be modified here."}, 400
        try:
            normalized_updates[canonical] = validate_setting_value(canonical, raw_val)
        except ValueError as exc:
            return {"error": str(exc)}, 400

    current_effective = {key: get_setting(key) for key in EDITABLE_SETTING_KEYS}
    candidate = {**current_effective, **normalized_updates}
    if _time_to_minutes(candidate["WORK_START"]) >= _time_to_minutes(candidate["WORK_END"]):
        return {"error": "Work start time must be earlier than work end time."}, 400

    actor = f"admin:{admin.username}"
    now = now_karachi()
    changes: dict[str, dict[str, Any]] = {}

    for key, new_val in normalized_updates.items():
        old_val = current_effective[key]
        row = db.session.get(Setting, key)
        serialized = _serialize_db_value(new_val)
        if row is None:
            row = Setting(key=key, value=serialized, updated_by=actor, updated_at=now)
            db.session.add(row)
        else:
            row.value = serialized
            row.updated_by = actor
            row.updated_at = now
        if old_val != new_val:
            changes[key] = {"old": old_val, "new": new_val}

    if changes:
        record_audit(
            actor=actor,
            action="settings.updated",
            target="settings:system",
            ip=ip,
            details={"changes": changes},
        )
    db.session.commit()
    _sync_app_config(normalized_updates)
    get_settings_cache().refresh()

    payload = serialize_settings_payload(admin=admin)
    payload["changed"] = sorted(changes.keys())
    return payload, 200


def reset_settings_group(
    group: str,
    *,
    admin: Admin,
    ip: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Reset one settings group (or 'all') back to application config defaults."""
    clean_group = (group or "").strip().lower()
    if clean_group == "all":
        target_keys = EDITABLE_SETTING_KEYS
    elif clean_group in SETTING_GROUPS:
        target_keys = SETTING_GROUPS[clean_group]
    else:
        return {"error": "Choose work_hours, check_in, display, or all."}, 400

    defaults = get_settings_defaults()
    current_effective = {key: get_setting(key) for key in EDITABLE_SETTING_KEYS}

    # Check work hours cross-field consistency if resetting only part would ever conflict
    candidate = {**current_effective, **{key: defaults[key] for key in target_keys}}
    if _time_to_minutes(candidate["WORK_START"]) >= _time_to_minutes(candidate["WORK_END"]):
        return {"error": "Default work start time must be earlier than work end time."}, 400

    actor = f"admin:{admin.username}"
    changes: dict[str, dict[str, Any]] = {}
    for key in target_keys:
        row = db.session.get(Setting, key)
        if row is not None:
            db.session.delete(row)
        old_val = current_effective[key]
        default_val = defaults[key]
        if old_val != default_val:
            changes[key] = {"old": old_val, "new": default_val}

    record_audit(
        actor=actor,
        action="settings.reset",
        target=f"settings:{clean_group}",
        ip=ip,
        details={"group": clean_group, "changes": changes},
    )
    db.session.commit()
    _sync_app_config({key: defaults[key] for key in target_keys})
    get_settings_cache().refresh()

    payload = serialize_settings_payload(admin=admin)
    payload["reset_group"] = clean_group
    payload["changed"] = sorted(changes.keys())
    return payload, 200


def serialize_settings_payload(admin: Admin | None = None) -> dict[str, Any]:
    """Return effective settings payload without secrets or biometric data."""
    effective = {key: get_setting(key) for key in EDITABLE_SETTING_KEYS}
    defaults = get_settings_defaults()
    day_indices = [
        int(token)
        for token in str(effective["WORKING_DAYS"]).split(",")
        if token.strip().isdigit() and 0 <= int(token.strip()) <= 6
    ]
    time_format = str(effective["TIME_FORMAT"])
    cutoff_hhmm = _compute_late_cutoff_hhmm(effective["WORK_START"], int(effective["LATE_AFTER"]))
    editable = bool(admin is not None and admin.role in {"superadmin", "admin"})

    return {
        "timezone": KARACHI_TZ_NAME,
        "time_format": time_format,
        "work_start": effective["WORK_START"],
        "work_end": effective["WORK_END"],
        "work_start_display": format_time(effective["WORK_START"], time_format=time_format),
        "work_end_display": format_time(effective["WORK_END"], time_format=time_format),
        "late_after_minutes": int(effective["LATE_AFTER"]),
        "late_cutoff_display": format_time(cutoff_hhmm, time_format=time_format),
        "working_days": [_DAY_NAMES[day] for day in day_indices],
        "working_day_indices": day_indices,
        "kiosk_mode": effective["KIOSK_MODE"],
        "min_checkout_gap_minutes": int(effective["MIN_CHECKOUT_GAP_MINUTES"]),
        "match_threshold": float(current_app.config.get("MATCH_THRESHOLD", 0.45)),
        "match_margin": float(current_app.config.get("MATCH_MARGIN", 0.08)),
        "data_deletion_mode": current_app.config.get("USER_DATA_DELETE_MODE", "anonymize"),
        "editable": editable,
        "read_only": not editable,
        "defaults": {
            "WORK_START": defaults["WORK_START"],
            "LATE_AFTER": int(defaults["LATE_AFTER"]),
            "WORK_END": defaults["WORK_END"],
            "WORKING_DAYS": defaults["WORKING_DAYS"],
            "KIOSK_MODE": defaults["KIOSK_MODE"],
            "MIN_CHECKOUT_GAP_MINUTES": int(defaults["MIN_CHECKOUT_GAP_MINUTES"]),
            "TIME_FORMAT": defaults["TIME_FORMAT"],
        },
        "groups": {group: list(keys) for group, keys in SETTING_GROUPS.items()},
    }
