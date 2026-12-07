# Presence — AI-Powered Face-Recognition Attendance System: Final Project Report

**Document Version:** 1.0  
**Target Domain:** Educational Institutions & Workplace Attendance Management  
**Timezone Standard:** `Asia/Karachi` (PKT, UTC+05:00)  

---

## 1. Title & Purpose

**Presence** is a privacy-first, real-time web attendance platform built around live webcam face detection and recognition (`InsightFace` / `ArcFace`). Rather than relying on manual roll-calls, shared PIN pads, or contact-heavy fingerprint scanners, Presence enables authorized kiosks to verify registered personnel continuously through guided pose enrollment, temporal confirmation streaks, randomized challenge-response liveness checks, and server-side attendance rule enforcement—backed by an accessible administration dashboard and auditable daily/monthly reports.

---

## 2. Problem Statement

Traditional classroom and workplace attendance methods suffer from four practical failures:
1. **Time loss and proxy attendance:** Paper sheets and manual entry take minutes per session and are easily forged by proxy signatures or buddy-punching.
2. **Storing sensitive raw face images:** Naive face-recognition prototypes often save raw JPEG photos on disk or pass biometric vectors back to browsers, creating severe privacy exposure under institutional policies.
3. **Photo spoofing and mixed-identity enrollment:** Basic facial-matching demos accept a single photo held in front of a camera and fail to prevent two different people from submitting poses into one person's registration profile.
4. **Operational fragility:** Lack of role-based administration, missing audit trails, inconsistent timezone handling around midnight rollovers, and uncalibrated matching thresholds break real-world reliability.

---

## 3. Objectives

- Deliver live, browser-captured webcam attendance marking via server-side face detection, embedding comparison, and temporal verification without saving raw camera images.
- Enforce explicit biometric consent (`v2`), encrypted vector storage (`Fernet`), and clean data deletion/anonymization workflows.
- Prevent proxy spoofing with multi-frame streaks, replay rejection, and randomized challenge-response liveness (`turn_left`, `turn_right`, `blink`), and prevent enrollment poisoning with strict same-person consistency verification.
- Provide a responsive, calm administrative interface for live monitoring (**Today**), filtering and manual overrides (**Attendance**), registration and integrity checks (**People**), kiosk token management (**Kiosks**), holidays (**Holidays**), immutable-style logging (**Audit log**), exports (**Reports**), and runtime policy administration (**Settings**).

---

## 4. Client Requirements Traceability Matrix

Mapped directly from the project specification (*Team TechWave Developers — AI-Based Face Recognition Attendance System*):

| # | Client Requirement | Implemented Feature in Presence | Primary Source Files | Proving Tests |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Face Detection** | Real-time SCRFD neural face detection with normalized bounding box feedback and frame-area filtering. | `app/services/recognizer.py`, `app/services/recognition_pipeline.py` | `tests/test_kiosk_ui.py::test_recognize_returns_normalized_bbox_fractions` |
| 2 | **Face Recognition** | 512-d L2-normalized ArcFace (`buffalo_l` / `buffalo_s`) embeddings matched via cosine similarity + runner-up margin (`MATCH_MARGIN`). | `app/services/recognizer.py`, `app/services/gallery.py` | `tests/test_recognition.py::test_margin_rule_cache_invalidation_and_largest_face_first`, `test_mock_accuracy_regression_genuine_impostor_margin_and_streak_reset` |
| 3 | **Automatic Attendance** | Marks `present` or `late` on `Asia/Karachi` schedule (`WORK_START` + `LATE_AFTER`), plus automatic `check_out` after `MIN_CHECKOUT_GAP_MINUTES`. | `app/services/attendance.py`, `app/services/recognition_pipeline.py` | `tests/test_recognition.py::test_attendance_rules_late_present_checkout_gap_and_kiosk_modes` |
| 4 | **Live Camera Integration** | Live `getUserMedia` camera capture in `/kiosk` and `/admin/people/register` posting downscaled JPEG frames adaptively (`~2-5 fps` bounded by server RTT). | `app/static/js/kiosk.js`, `app/static/js/admin.js`, `app/blueprints/kiosk.py` | `tests/e2e/phase5-screenshots.spec.js`, `tests/e2e/failure-states.spec.js` |
| 5 | **Database Management** | SQLAlchemy ORM schema across 12 normalized tables (`users`, `face_encodings`, `attendance_records`, `admins`, `kiosks`, `holidays`, `daily_summaries`, `registration_sessions`, `recognition_states`, `unknown_events`, `audit_logs`, `settings`) with SQLite FK + WAL + `busy_timeout`. | `app/models/*.py`, `app/extensions.py` | `tests/test_attendance.py::test_database_unique_constraint_prevents_duplicate_user_date`, `tests/test_phase7_state.py` |
| 6 | **Registration System** | 4-step wizard with v2 consent, 5 guided poses (`front`, `left`, `right`, `up`, `down`), quality gates, same-person enforcement, and duplicate-face check. | `app/services/registration.py`, `app/services/quality.py`, `app/services/pose_conventions.py` | `tests/test_registration.py::test_v2_registration_encrypts_and_persists_five_pose_encodings`, `tests/e2e/registration-flow.spec.js` |
| 7 | **Attendance Records** | Stores check-in/out in explicit `Asia/Karachi` (`KarachiDateTime`), source (`auto`/`manual`), status (`present`/`late`/`absent`/`manual`), and notes. | `app/models/attendance.py`, `app/models/types.py`, `app/timezone.py` | `tests/test_attendance.py::test_utc_inputs_roll_over_on_asia_karachi_date_boundary` |
| 8 | **Duplicate Prevention** | DB unique constraint `UNIQUE(user_id, date)` + idempotent service check prevents duplicate daily check-ins under concurrent requests. | `app/models/attendance.py`, `app/services/attendance.py` | `tests/test_attendance.py::test_mark_auto_attendance_prevents_duplicates_and_enforces_karachi_tz` |
| 9 | **Unknown Face Detection** | Unmatched faces trigger count-only `unknown` UI alerts and merge into `UnknownEvent` rows inside `UNKNOWN_MERGE_WINDOW_SECONDS` without saving images. | `app/services/recognition_pipeline.py`, `app/models/unknown_event.py` | `tests/test_recognition.py::test_unknown_event_stores_no_image_and_merges_within_30s` |
| 10 | **Admin Dashboard** | Authenticated multi-page console (`Today`, `Attendance`, `People`, `Kiosks`, `Holidays`, `Audit log`, `Reports`, `Settings`) with RBAC (`superadmin`/`admin`/`viewer`), manual overrides, and user activation/deletion. | `app/blueprints/admin.py`, `app/blueprints/api.py`, `app/templates/admin/app.html`, `app/static/js/admin.js` | `tests/test_admin_ui.py`, `tests/test_admin_api.py`, `tests/e2e/admin-smoke.spec.js` |
| 11 | **Reports** | Daily & monthly report calculation, interactive chart/strip UI, and formula-safe **CSV**, **XLSX**, and **PDF** downloads audited without leaking report contents. | `app/services/reports.py`, `app/services/report_exports.py`, `app/blueprints/api.py` | `tests/test_reports.py`, `tests/e2e/reports.spec.js` |
| 12 | **Accuracy & Security** | Argon2id passwords, Fernet-encrypted embeddings, challenge-response liveness + replay detection, CSRF, security headers, hashed kiosk tokens, rate limiters, and enrollment consistency verification. | `app/services/security.py`, `app/services/encryption.py`, `app/services/enrollment_integrity.py`, `app/services/kiosk.py` | `tests/test_auth.py`, `tests/test_encryption.py`, `tests/test_phase7_hardening.py` |

---

## 5. Extra Features Implemented Beyond the Brief

1. **Same-Person Enforcement During Enrollment & `check-enrollments` Audit:** Prevents identity poisoning by comparing later poses against both the `front` embedding and the cumulative prior-pose average (`>= SAME_PERSON_THRESHOLD`), canceling after 3 mismatches, re-verifying inside `/register/finish` (`422`), flagging `MIXED` users in `/admin/people` (`Needs re-enrollment` badge), and automatically excluding `MIXED` users from the live recognition gallery.
2. **Guided Live Head-Pose Overlay:** Transient `/api/register/pose-preview` computes baseline-relative 5-landmark yaw/pitch scores and animates an intuitive guide while throttling previews and invoking zero recognition calls.
3. **Runtime-Editable Settings & Instant Override Cache (`Setting` table):** Admins can live-update work hours, late grace minutes, working days, kiosk mode, minimum checkout gap, and `12h | 24h` time display with validation, per-group reset, CSRF/role checks (`403` viewer), and `AuditLog` before/after diffs without restarting the server.
4. **Unified 12-Hour / 24-Hour Time Formatting:** One Python formatter (`app/time_format.py`) and one JS formatter (`app/static/js/time_format.js`) format every UI screen, 12h `AM`/`PM` manual form, and CSV/XLSX/PDF export consistently while preserving 24h storage.
5. **Non-Blocking Startup Model Loader UI:** Tracks checking, download progress (MB/percent), and RAM load with accessible progress overlays and admin retry (`POST /api/model-retry`).
6. **Scheduled Cron & Aggregate Daily Summaries:** Bearer-authenticated `POST /api/cron/mark-absent` and `POST /api/cron/daily-summary` (plus optional count-only SMTP alerts).
7. **Operational CLI Tooling:** `security-check`, `backup-db`, `purge-unknown-events`, `check-enrollments`, `benchmark-recognition`, `calibration-report`, `diagnostics`, and development-only `seed-demo`.

---

## 6. System Architecture

```mermaid
flowchart LR
    KioskUI["Kiosk Browser (getUserMedia, kiosk.js)"] -->|"POST /api/recognize (X-Kiosk-Token, X-CSRFToken, JPEG <= 640px)"| ApiBP["Flask API Blueprint (api.py)"]
    AdminUI["Admin Browser (admin.js + time_format.js)"] -->|"HTTPS Session Cookie + X-CSRFToken"| AuthAndAdmin["Auth & Admin Blueprints (auth.py, admin.py, api.py)"]
    Cron["Scheduler / CLI (CRON_SECRET / click)"] -->|"Bearer Token / Flask CLI"| Services

    ApiBP --> Pipeline["Recognition Pipeline (streak, replay check, liveness, rules)"]
    Pipeline --> Recognizer["Recognizer Abstraction (InsightFace buffalo_l/s or Mock)"]
    Pipeline --> Gallery["In-Memory Embedding Gallery Matrix (Fernet decrypt -> L2 matrix)"]
    Pipeline --> StateStore["StateStore (memory or DB RecognitionState)"]
    AuthAndAdmin --> Services["Domain Services (registration, attendance, settings, reports, audit)"]

    Gallery --> DB["SQLite (WAL + FK ON + busy_timeout) / SQLAlchemy"]
    StateStore --> DB
    Services --> DB
```

---

## 7. Tech Stack & Rationale

- **Python 3.11 + Flask 3 + SQLAlchemy 2:** Lightweight, explicit server routing without opaque background magic, ideal for embedding local C++/ONNX computer vision pipelines inside one clean WSGI service.
- **InsightFace (`SCRFD` + `ArcFace w600k_r50` + `landmark_3d_68`) via ONNXRuntime:** Runs locally offline once cached, produces discriminative 512-d normalized face vectors, and supports pluggable CPU or GPU execution providers behind an abstract `Recognizer` base class.
- **OpenCV (`opencv-python`) & NumPy:** Fast in-memory image decoding, downscaling, blur/brightness checks, and vectorized `(N, 512) @ (512,)` cosine similarity matching.
- **`cryptography` (Fernet) + `argon2-cffi`:** Authenticated symmetric encryption for stored face vectors and memory-hard Argon2id hashing for administrator credentials.
- **Flask-WTF CSRF + Waitress / Gunicorn WSGI:** Explicit session cookie hardening, anti-CSRF tokens, and zero-build vanilla HTML/CSS/JS frontend with self-hosted fonts (`Fraunces`, `Inter`, `JetBrains Mono`).
- **OpenPyXL + ReportLab:** Zero-external-binary generation of formula-sanitized Excel workbooks and styled A4/landscape PDFs.

---

## 8. Data Model

All datetime columns enforce explicit `Asia/Karachi` timezone attachment via `KarachiDateTime`.

- **`users` (`User`):** `id`, `name`, `employee_id` (unique, indexed), `consent_version`, `consent_at`, `active` (indexed), `created_at`, `updated_at`.
- **`face_encodings` (`FaceEncoding`):** `id`, `user_id` (`FK users.id ON DELETE CASCADE`, indexed), `encrypted_blob` (Fernet-encrypted `"PRS1"` + float32 vector), `created_at`. Zero photo columns exist.
- **`attendance_records` (`AttendanceRecord`):** `id`, `user_id` (`FK users.id ON DELETE SET NULL`, indexed), `date` (indexed), `check_in`, `check_out`, `status`, `source`, `flagged`, `notes`, `created_at`, `updated_at`, with `UNIQUE(user_id, date)`.
- **`admins` (`Admin`):** `id`, `username` (unique, indexed), `password_hash`, `role` (`superadmin`/`admin`/`viewer`), `active`, failure counters, `locked_until`, `last_login_at`.
- **`kiosks` (`Kiosk`):** `id`, `name` (unique), `token_hash` (SHA-256 unique, indexed), `token_prefix`, `active`, `last_seen`, `created_at`, `revoked_at`.
- **`holidays` (`Holiday`), `daily_summaries` (`DailySummary`), `settings` (`Setting`):** Non-working dates, count-only aggregate daily counts, and persisted runtime setting overrides.
- **`registration_sessions` (`RegistrationSession`) & `recognition_states` (`RecognitionState`):** Restart-safe metadata only (never images or vectors).
- **`unknown_events` (`UnknownEvent`) & `audit_logs` (`AuditLog`):** Indexed timestamps (`timestamp`, `last_seen_at`, `actor`, `action`), storing counts/scores/metadata with zero imagery.

---

## 9. Recognition & Liveness Pipeline

1. **Authentication & Limits:** Validates `X-Kiosk-Token` (constant-time SHA-256 digest match), `X-CSRFToken`, per-kiosk sliding-window rate limit (`KIOSK_RATE_LIMIT_MAX_REQUESTS`), and payload size (`RECOGNIZE_MAX_FRAME_BYTES`).
2. **In-Memory Decode, Single Downscale & Replay Check:** Decodes JPEG bytes with `cv2.imdecode`, resizes oversized frames once to `RECOGNIZE_MAX_DIMENSION` (`640px`), checks exact SHA-256 hash history (`REPLAY_HISTORY_SIZE=10`) and 16x16 grayscale MAD (`<= REPLAY_MAX_MAD=1.5`) to reject static replays (`400 replay_rejected`).
3. **Detection & Embedding Extraction:** Calls `InsightFaceRecognizer.extract_embeddings`, retaining only faces above `RECOGNIZE_MIN_FACE_AREA_RATIO` (`0.02`) sorted largest-face-first.
4. **Margin-Guarded Vector Match:** Multiplies normalized 512-d probe vector against cached gallery matrix (`matrix @ probe`), computes max cosine similarity per user, and accepts only when `best_score >= MATCH_THRESHOLD (0.45)` and `(best_score - second_best_score) >= MATCH_MARGIN (0.08)` among non-`MIXED` active users.
5. **Temporal Confirmation Streak (`3` frames):** Requires `STREAK_REQUIRED=3` consecutive matches for the same user inside `STREAK_WINDOW_SECONDS=5.0`; any unknown frame or identity switch resets the streak.
6. **Challenge-Response Liveness:** Issues a cryptographically random nonce (`16` bytes) for `turn_left`, `turn_right`, or `blink` with a `6.0s` deadline (`LIVENESS_TIMEOUT_SECONDS`), re-checking identity continuity (`>= LIVENESS_MATCH_THRESHOLD=0.40`), wrong-direction yaw failure, single-face enforcement, and blink EAR drop/threshold before delegating to `process_verified_attendance`.
7. **Throttled Heartbeat & No Scanning Writes:** `kiosk.last_seen` updates at most every `15s` so steady scanning requests commit `0` SQLite writes when `STATE_STORE=memory`.

---

## 10. Registration Pipeline

1. **Details & Duplicate Employee Check:** Validates employee name and unique `employee_id` before camera access.
2. **Consent (`v2`):** Serves current notice (`GET /api/consent`) and requires both employee affirmation (`consent=true`, `consent_version='v2'`) and admin witness confirmation before issuing an expiring server session (`RegistrationSessionStore`, `600s` TTL).
3. **Five-Pose Capture & Quality Gates:** Captures `front`, `left`, `right`, `up`, and `down`. Each frame checks single face only, detection score (`>= 0.65`), face area ratio (`>= 0.04`), brightness (`45–220`), Laplacian blur (`>= 50.0`), roll stability (`<= 12 deg`), and baseline-relative head pose geometry.
4. **Same-Person Enforcement:** Stores the `front` embedding in server memory only (`PendingRegistrationSession`). Every subsequent pose must satisfy both `cos(emb, front) >= SAME_PERSON_THRESHOLD (0.40)` and `mean(cos(emb, prior_poses)) >= 0.40`; 3 mismatches in one session cancel the session with audit `registration.rejected_identity_mismatch`.
5. **Final Consistency, Duplicate Check & Persistence:** `/api/register/finish` re-verifies all 5 embeddings against `front` (`422` refusal if inconsistent), checks cross-user duplicate similarity against existing active users (`>= DUPLICATE_THRESHOLD=0.50` -> `409`), encrypts each 512-d vector separately with `Fernet` (`PRS1` header), invalidates gallery & integrity caches, and discards raw frames and memory state.

---

## 11. Security & Privacy Design

- **No Stored Photographs & No Client Biometrics:** Frames exist briefly in RAM and are never saved on disk or returned by any JSON/HTML/audit/CLI endpoint. Pending registration embeddings live in memory only and vanish on session expiry, cancellation, or restart.
- **Fernet Encryption Without `pickle`:** Vectors serialize as explicit `<4sI` magic header (`PRS1`) + little-endian float32 bytes (`encrypt_embedding`), encrypted with env `FERNET_KEY`.
- **Argon2id + Lockout:** Passwords use `argon2-cffi` (constant-time dummy check for missing usernames), sliding-window IP/user rate limits, and DB lockout (`Admin.locked_until`).
- **RBAC, CSRF & Security Headers:** Global `CSRFProtect` (`X-CSRFToken`), `@role_required` separating `viewer` read/export access from `admin`/`superadmin` writes (`403`), hardened session cookies (`HttpOnly`, `SameSite=Lax`, `Secure=True` in production), `hide_parameters=True` in SQLAlchemy, strict CSP/frame-ancestors/Permissions-Policy headers, and `no-store` caching on `/auth`, `/admin`, `/api`.
- **Tamper-Evident Audit & Data Rights:** Auth, registration, kiosk tokens, manual overrides (preserving before/after snapshots), Settings diffs, report exports (metadata only, no contents), and user deletion (`anonymize` or `delete`, password-reauthenticated) write append-style `AuditLog` entries.

---

## 12. Automated & Manual Verification Summary

Every test count below was executed and observed cleanly in this handover verification loop:

- **Static Analysis & Syntax Checks:** `ruff check app tests run.py seed.py` (`All checks passed!`) and `node --check` on all 6 JS files (`admin.js`, `admin_login.js`, `design_system.js`, `kiosk.js`, `model_loader.js`, `time_format.js`) with `0` errors.
- **Python Test Suite (`pytest`):** **`137 passed`** (`0` failed, `0` skipped) across auth, attendance, encryption, registration, recognition pipeline, daily summaries, demo seeding, model loader, Phase 7 state/hardening, reports/exports, settings/time formatting, and benchmark/calibration/diagnostics CLI tests.
- **End-to-End Browser Suite (`Playwright`):** **`26 passed`** Chromium specs across `admin-smoke`, `failure-states`, `keyboard-navigation`, `model-loading`, `phase5-screenshots`, `registration-flow` (including live 5-pose capture and cross-identity mismatch rejection), `reports` (desktop/mobile CSV/XLSX/PDF exports), and `settings-and-time-format` (live 12h/24h update on Today and Kiosk clock).
- **Production WSGI & Security Checks:** Verified `waitress-serve --listen=0.0.0.0:8000 run:app` (`FLASK_ENV=production`, `FLASK_DEBUG=0`, `STATE_STORE=db`) across all endpoints, all 17 static assets (`200`), designed error pages (`404` HTML / `403` viewer API with zero tracebacks), security headers, cookie flags, `security-check` (all 19 checks `PASS`), `backup-db`, `check-enrollments` (`0` MIXED users), sequential + concurrent load tests (`0` HTTP 500s), and clean `429` throttling.

---

## 13. Performance & Accuracy Results

Detailed methodology and full breakdown are recorded in [PERFORMANCE_AND_ACCURACY.md](./PERFORMANCE_AND_ACCURACY.md):

- **Model Warm-up (`buffalo_l` CPU):** `5,408.95 ms` startup check/load (`1.95 s` direct `FaceAnalysis.prepare` without disk scan).
- **Default Detection + Embedding (`FACE_DET_SIZE=640`, `ORT_INTRA_OP_THREADS=6`):**
  - `640x480` Detect + 1-face Embed: **`279.78 ms` p50** / `405.88 ms` p95 (`188.76 ms` detect + `92.30 ms` ArcFace 112x112).
  - `640x360` Downscaled Detect + 1-face Embed: **`265.45 ms` p50** / `294.97 ms` p95 (improved from `281.04 ms` / `309.85 ms` before thread & module cleanup).
  - Full `POST /api/recognize` (test client JPEG): **`183.69 ms` p50** / `207.39 ms` p95 (`5.44 fps` server capacity; `600 ms` steady -> 3-frame challenge).
- **Optional Fast Profile (`FACE_DET_SIZE=480`):** `640x480` Detect + 1-face Embed drops to **`179.58 ms` p50** / `212.86 ms` p95, and full `POST /api/recognize` drops to **`104.86 ms` p50** (`9.54 fps` capacity).
- **Gallery Matching Scaling (200 probes, synthetic 512-d vectors):** `40` users = `0.07 ms` p50; `200` users = `0.45 ms` p50; `1,000` users (`5,000` poses) = **`1.77 ms` p50**.
- **Production Waitress Load Test (`STATE_STORE=db`):** `50` sequential + `10` concurrent `/api/health` (`100%` 200, p95 `26.73 / 10.87 ms`), `/api/model-status` (`429` cleanly enforced beyond `60/10s`), `100` concurrent `/api/recognize` requests (`100%` HTTP 200, p50 `529.38 ms`, p95 `634.53 ms`, `0` 500s), plus `140` rapid burst confirming HTTP `429` with `Retry-After: 10`. Server RSS progressed from `513.5 MB` -> `723.6 MB`.
- **Live Embedding Calibration (`calibration-report` on 3 real enrolled users, 15 embeddings):** Genuine pairs (`30`): `min = 0.4922`, `p50 = 0.7666`, `max = 0.8530`; Impostor pairs (`75`): `min = 0.0035`, `p50 = 0.1330`, `max = 0.2425`; Clean separation gap = **`0.2497`**, leaving `MATCH_THRESHOLD=0.45` and `SAME_PERSON_THRESHOLD=0.40` safely centered between impostor max and genuine min.

---

## 14. Deployment Notes & Memory Constraints

- **Repository & Delivery Scope:** Hosted privately at `https://github.com/shanali90/AI_based_face_attandence`; start with [00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.md](../00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.md) (`MUST_READ_SUPERVISOR.pdf`) before setup or evaluation.
- **Localhost Delivery & Cloud Hosting Rationale:** Presence is intentionally delivered in **localhost mode** (`python run.py` or `waitress-serve --listen=0.0.0.0:8000 run:app`) rather than on a free-tier cloud host for three measured technical reasons: (1) InsightFace `buffalo_l` reaches `513–724 MB` RSS (`513.5–723.6 MB` measured under Waitress), exceeding `512 MB` free cloud containers; (2) free tiers wipe ephemeral SQLite disks on restart/redeploy and sleep after ~15 minutes of inactivity, triggering slow cold model reloads; and (3) browser webcam capture (`getUserMedia`) works natively on `localhost`, whereas remote deployment requires HTTPS on a paid host with `>= 2 GB` RAM (ideally `4–8 GB` headroom) and a persistent disk volume.
- **RAM Sizing:** For sustained production load (`buffalo_l` loaded in memory plus OS/request headroom), provision `>= 2 GB` minimum (`4 GB` for `buffalo_s`, `8 GB` for `buffalo_l`).
- **Process Topology:** Run **one worker process** (`waitress-serve --listen=0.0.0.0:8000 run:app` on Windows or `gunicorn --workers 1` on Linux per `Procfile` / `render.yaml`) with `STATE_STORE=db` and persistent storage for SQLite (`WAL` + `busy_timeout=10000` enabled automatically).
- **Scheduled Auto-Absent (`mark-absent`):** On localhost Windows deployments, schedule daily runs via Windows Task Scheduler (`schtasks`) calling `.venv\Scripts\flask.exe --app run.py mark-absent`; on remote/cloud hosts, trigger `POST /api/cron/mark-absent` from GitHub Actions or `cron-job.org` using `Authorization: Bearer <CRON_SECRET>`.
- **Cryptographic Key Safety:** Keep `SECRET_KEY`, `FERNET_KEY`, and `CRON_SECRET` solely in private environment configuration. Back up `FERNET_KEY` separately from `instance/backups/*.sqlite3`; losing `FERNET_KEY` permanently renders stored biometric rows unreadable.

---

## 15. Limitations & Honest Risks

- **Challenge-Response Liveness Scope:** Randomized turn/blink prompts + replay hashing raise a meaningful barrier against static photographs, **but cannot stop** synchronized video replay from high-DPI screens, real-time deepfakes, or realistic 3D masks.
- **Environmental Sensitivity:** Severe backlighting, dim rooms (`< 45` brightness), dark sunglasses, medical masks, or blurry USB webcams increase false rejects and challenge timeouts.
- **Mono-Device Threshold Drift:** Gallery growth increases maximum impostor similarity; identical twins or large organizations (`>100` people) must periodically re-evaluate thresholds using `flask --app run.py calibration-report`.
- **Single-Host SQLite Limits:** WAL concurrency cleanly serves typical single-kiosk or small campus traffic, whereas high-throughput multi-campus deployments would require PostgreSQL + a shared Redis/DB state plane.

---

## 16. Future Work

- Passive anti-spoofing / presentation-attack detection (PAD) ONNX model alongside active head-turn/blink challenges (or IR depth camera integration).
- Explicit Alembic schema migrations (`Flask-Migrate`) for zero-downtime upgrades on existing installations.
- Optional multi-camera worker pool backed by PostgreSQL + pgvector if enrolled user counts exceed several thousand with simultaneous multi-gate load.
- Self-service consent renewal workflow and automated encrypted off-site backup rotation.

---

## 17. Conclusion

Presence delivers every functional requirement of an AI-powered live attendance platform while elevating privacy, security, and maintainability above typical prototypes. By combining encrypted server-side embeddings, same-person registration verification, margin-checked recognition, timed liveness prompts, runtime-configurable policies, reproducible test suites, and measured CPU benchmarks, the system provides an honest, auditable foundation ready for controlled supervised deployment.
