# Security and privacy

## What Presence stores

- Admin account names, Argon2id password hashes, role, lockout metadata, and session state.
- Person names, employee IDs, consent version/time, active status, attendance, and audit history.
- Enrolled face embeddings in `FaceEncoding` rows encrypted with Fernet. The encryption key is `FERNET_KEY` and must be backed up separately from the database.
- Kiosk token hashes, heartbeat times, recognition counters/challenge metadata, and one-way frame replay hashes.
- Unknown-face event timestamps, counts, kiosk reference, and score only.

Raw camera frames are decoded in memory and discarded. No face images or embeddings are stored in registration-session or kiosk-state rows, returned in API responses, or written to audit entries. Accepted registration embeddings remain in process memory until registration completes; after a process/worker restart, the operator must restart enrollment and recapture all five poses.

## Consent and deletion

Registration displays the exact current consent version. The person must affirm consent, and the administrator confirms they have presented/read it. The consent version and timestamp are stored with the person. A person who does not consent can be recorded manually without biometric enrollment.

`USER_DATA_DELETE_MODE=anonymize` removes the person's encrypted biometric encodings and anonymizes their account while preserving attendance history. `delete` removes the person row and encodings while detaching historical attendance rows. Use the UI's biometric deletion flow; the administrator must re-enter their password.

## Liveness limits

Randomized blink/head-turn challenges and replay checks can deter static photographs and exact/near-identical frame replays. They do not prove a live human is present and do not reliably stop live video replay, real-time deepfakes, or a suitable 3D mask. Dedicated presentation-attack detection and depth/IR hardware would be needed for stronger guarantees.

## Operational limits

- SQLite is suitable for a small deployment. Use a persistent disk and `STATE_STORE=db` for restarts/shared kiosk state; use a single web worker unless the database and model workload have been sized and tested.
- Registration metadata survives restarts, but pending embeddings intentionally do not. If a worker changes during capture, restart enrollment and recapture.
- Keep `SECRET_KEY` and `FERNET_KEY` outside source control. Losing `FERNET_KEY` makes stored face encodings unusable.
- Face matching and liveness thresholds require site-specific evaluation. No threshold can eliminate false matches or spoofing risk.
- Backups contain sensitive attendance and encrypted biometric data. Restrict access, retain them only as long as needed, and preserve the matching Fernet key securely.
