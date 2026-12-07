"""Versioned biometric consent text and validation for Presence."""

from __future__ import annotations

from typing import Any

CONSENT_VERSION = "v2"
CONSENT_TITLE = "Face data consent"
CONSENT_INTRO = "Please read how Presence uses face data for attendance before continuing."
CONSENT_SECTIONS = (
    {
        "icon": "camera",
        "title": "What we capture",
        "summary": "Your face, through the camera, only to recognize you for attendance.",
    },
    {
        "icon": "lock",
        "title": "How it's stored",
        "summary": "As an encrypted code, never as photos.",
    },
    {
        "icon": "eye",
        "title": "Who can see it",
        "summary": "Only authorized admins can manage records; nobody can view your face data.",
    },
    {
        "icon": "trash",
        "title": "Your control",
        "summary": "You can ask an admin to delete your face data at any time.",
    },
)

CONSENT_TEXT = (
    "Presence Face Data Consent (Version v2)\n\n"
    "Purpose: Presence uses face recognition to match you to your attendance record at "
    "an authorized kiosk. If you do not consent, an administrator can record your "
    "attendance manually instead.\n\n"
    "Capture and processing: During enrollment, the camera sends five still frames for "
    "temporary processing to create numerical face data. Kiosk frames are also processed "
    "temporarily for recognition. These frames are not saved as photographs or stored "
    "in the database.\n\n"
    "Storage and access: The numerical face data is encrypted at rest. The recognition "
    "service uses it to match attendance; authorized administrators can manage your "
    "person and attendance records, but the admin interface does not display face data.\n\n"
    "Your choices and deletion: You may decline consent and use manual attendance. You "
    "may also ask an administrator to delete your face data at any time. Deletion removes "
    "the enrolled face data; historical attendance is retained or anonymized according "
    "to the configured data-deletion policy.\n\n"
    "By checking the consent box, you confirm that you have read and agree to this use "
    "of face data for attendance."
)


def parse_consent_flag(raw_value: Any, *, strict_bool: bool = False) -> bool:
    """Parse explicit affirmative consent flag."""
    if isinstance(raw_value, bool):
        return raw_value
    if strict_bool:
        return False
    if isinstance(raw_value, str):
        return raw_value.strip().lower() in {"true", "1", "yes"}
    return False


def validate_consent_payload(
    consent: Any,
    consent_version: Any,
    *,
    strict_bool: bool = False,
) -> tuple[bool, str | None]:
    """Validate that explicit consent was granted for the current CONSENT_VERSION."""
    if not parse_consent_flag(consent, strict_bool=strict_bool):
        return False, "Explicit user consent (consent=true) is required for facial enrollment."

    if not isinstance(consent_version, str) or consent_version.strip() != CONSENT_VERSION:
        return (
            False,
            f"Unsupported or missing consent_version; expected current version {CONSENT_VERSION!r}.",
        )

    return True, None
