# Presence — AI Face-Recognition Attendance System

> **Supervisor Quick Start:** Start with [00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.md](./00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.md) ([PDF](./00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf)) and [Presence_Final_Report.pdf](./Presence_Final_Report.pdf).  
> **Repository:** [https://github.com/shanali90/AI_based_face_attandence](https://github.com/shanali90/AI_based_face_attandence) *(Private GitHub repository — Localhost delivery)*

Presence is an AI-powered face-recognition attendance system built with **Python 3.11**, **Flask**, **SQLAlchemy**, **SQLite**, and **InsightFace (ArcFace)** behind a clean `Recognizer` abstraction, paired with browser-based webcam capture (`getUserMedia` posting frames to `/api/recognize` at ~5 fps) and a vanilla HTML/CSS/JS frontend.

> **Status — Production Audit & Final Handover Ready:** Presence includes real-time webcam recognition and liveness, same-person multi-pose enrollment checks, 12h/24h time formatting, admin-editable runtime settings, reports/exports, benchmarks/calibration tooling, and complete handover documentation. Admin write operations are CSRF-protected and role-enforced server-side; viewers are read-only and may view/export reports.

---

## Project Structure

```text
.
├── 00_IMPORTANT_FOR_SUPERVISOR/   # Supervisor quick-start, localhost rationale & setup (MD + PDF)
├── app/
│   ├── __init__.py              # Flask application factory, CSRF & security headers, CLI commands
│   ├── config.py                # Environment-driven configuration (Development / Production / Testing)
│   ├── consent.py               # Versioned biometric consent notice (current version v2)
│   ├── extensions.py            # SQLAlchemy (SQLite FK, WAL, busy_timeout) and CSRFProtect
│   ├── time_format.py           # Unified 12h/24h PKT display & export formatter
│   ├── timezone.py              # Asia/Karachi timezone utilities
│   ├── blueprints/
│   │   ├── auth.py              # Admin login, logout, session check, CSRF token endpoint
│   │   ├── admin.py             # Admin pages and protected operational health
│   │   ├── kiosk.py             # Kiosk UI and status
│   │   └── api.py               # Registration, kiosks, holidays, settings, reports, /api/recognize
│   ├── models/
│   │   ├── types.py             # KarachiDateTime SQLAlchemy TypeDecorator
│   │   ├── user.py              # User model (consent tracking & active status)
│   │   ├── face_encoding.py     # FaceEncoding model (Fernet encrypted_blob only; no raw photos)
│   │   ├── attendance.py        # AttendanceRecord model with UNIQUE(user_id, date)
│   │   ├── admin.py             # Admin model with Argon2id hash & lockout state
│   │   ├── kiosk.py             # Kiosk model with SHA-256 token_hash, active, last_seen
│   │   ├── holiday.py           # Holiday model for non-working day exclusions
│   │   ├── daily_summary.py     # Aggregate attendance counts for scheduled summaries
│   │   ├── registration_session.py # Expiring registration metadata (no embeddings)
│   │   ├── recognition_state.py # DB-backed kiosk temporal state (no frames/embeddings)
│   │   ├── setting.py           # Persisted non-secret setting overrides
│   │   ├── unknown_event.py     # UnknownEvent alert model (timestamp, kiosk, best_score; no image)
│   │   └── audit_log.py         # AuditLog model timestamped in Asia/Karachi
│   ├── services/
│   │   ├── encryption.py        # Fernet encryption/decryption for float32 facial embeddings
│   │   ├── enrollment_integrity.py # Pairwise enrollment checks & cached MIXED detection
│   │   ├── gallery.py           # In-memory normalized embedding matrix cache with margin matching
│   │   ├── benchmark.py         # Latency benchmark service (benchmark-recognition CLI)
│   │   ├── calibration.py       # Genuine/impostor distribution metrics (calibration-report CLI)
│   │   ├── diagnostics.py       # Redacted support diagnostics summary (diagnostics CLI)
│   │   ├── kiosk.py             # Kiosk token creation/revocation & per-kiosk rate limiter
│   │   ├── model_loader.py      # Non-blocking model warm-up and progress state tracker
│   │   ├── quality.py           # Frame quality checks (face count, size, blur, brightness, pose)
│   │   ├── pose_conventions.py  # Baseline-relative 5-landmark yaw/pitch classifier
│   │   ├── recognition_pipeline.py # /api/recognize state machine (streak, replay, liveness, rules)
│   │   ├── security.py          # Argon2id hashing, rate limiting/lockout, session & header hardening
│   │   ├── recognizer.py        # Abstract Recognizer interface, InsightFaceRecognizer, MockRecognizer
│   │   ├── registration.py      # Persisted metadata, same-person enforcement, data deletion
│   │   ├── settings.py          # Validated live settings cache and audit diffs
│   │   ├── state_store.py       # StateStore with memory and DB implementations
│   │   ├── attendance.py        # Check-in/out rules, holidays, auto-absent, manual overrides
│   │   ├── daily_summary.py     # Previous-working-day cron summary and counts-only email
│   │   ├── reports.py           # Pure daily and monthly report calculations
│   │   ├── report_exports.py    # CSV, XLSX, and PDF report generation
│   │   ├── audit.py             # Audit log recording helper
│   │   ├── demo_seed.py         # Development/test synthetic seed data (no biometrics)
│   │   └── seed.py              # Idempotent first-admin seed service
│   ├── static/                  # Self-hosted fonts, design tokens, CSS, and vanilla JS
│   └── templates/               # Admin, kiosk, login, and error pages
├── scripts/
│   ├── export_final_report_pdf.py # Exports Final Report (root + Programs/) & Supervisor PDF
│   └── make_submission_zip.ps1    # Builds clean handover archive excluding secrets/DB/models
├── tests/                       # Pytest unit/integration suite & Playwright E2E specs
├── docs/                        # Handover reports, performance, demo script, failure template & checklists
├── Programs/                    # Sample XLSX/PDF reports, UI screenshots & Final Report PDF copy
├── seed.py                      # Standalone CLI script to create the first admin
├── run.py                       # Development / WSGI entry point
├── Procfile                     # Single-worker Linux deployment command
├── render.yaml                  # Render deployment example with persistent disk
├── pyproject.toml               # Ruff linter configuration
├── .env.example                 # Environment variable template
├── requirements.txt             # Python runtime dependencies
├── requirements-dev.txt         # Development static analysis tools (ruff)
└── README.md
```

---

## Setup & Installation (Windows, Python 3.11)

1. **Create a Python 3.11 virtual environment and install dependencies:**

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt -r requirements-dev.txt
   npm install
   ```

2. **Create `.env` and generate cryptographic keys:**

   ```powershell
   Copy-Item .env.example .env
   python -c "import secrets; print('SECRET_KEY=' + secrets.token_hex(32))"
   python -c "from cryptography.fernet import Fernet; print('FERNET_KEY=' + Fernet.generate_key().decode())"
   ```

   Put the generated values in `.env`. Presence refuses to start if `FERNET_KEY` is missing or invalid. Keep it stable and backed up while encrypted face encodings exist; losing or changing it makes those encodings unreadable. For local HTTP, set `SESSION_COOKIE_SECURE=false`; keep it `true` in production.

3. **Initialize the database:**

   ```powershell
   flask --app run.py init-db
   ```

4. **Create the first administrator interactively** (the password is prompted and is not stored in shell history):

   ```powershell
   flask --app run.py seed-admin
   ```

5. **Start locally** (the development reloader is disabled):

   ```powershell
   $env:FLASK_ENV = "development"
   python run.py
   ```

6. **Run automated tests and static checks:**

   ```powershell
   .\.venv\Scripts\python.exe -m ruff check app tests scripts run.py seed.py
   Get-ChildItem app\static\js -Filter *.js | ForEach-Object { node --check $_.FullName }
   .\.venv\Scripts\python.exe -m pytest -q
   npm run test:e2e
   ```

### Environment variables

Every variable in `.env.example` maps directly to a setting in [app/config.py](app/config.py), [run.py](run.py), or [seed.py](seed.py):

| Variable(s) | Purpose | Default / notes |
| :--- | :--- | :--- |
| `FLASK_APP`, `FLASK_ENV`, `FLASK_DEBUG`, `PORT` | Flask CLI entrypoint, environment mode, debug flag, and local HTTP port | Use `run.py`, `production`, `0`, `5000`. |
| `SECRET_KEY`, `FERNET_KEY` | Session signing and Fernet biometric encryption key | Required in production (32+ chars / valid Fernet key); never commit. |
| `DATABASE_URL` | SQLAlchemy database URL | `sqlite:///presence.db`; use persistent storage with `STATE_STORE=db`. |
| `APP_TIMEZONE`, `TIME_FORMAT` | Application timezone and default clock/report display format | `Asia/Karachi` and `12h` (`12h` \| `24h`, overridable in Settings). |
| `SESSION_COOKIE_NAME`, `SESSION_COOKIE_SECURE`, `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SAMESITE`, `PERMANENT_SESSION_LIFETIME_SECONDS`, `WTF_CSRF_SSL_STRICT` | Session cookie flags, lifetime, and strict SSL referrer check | `presence_session`, `true`, `true`, `Lax`, `28800`, `false`. |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS`, `LOGIN_LOCKOUT_SECONDS` | Login rate limiting and account lockout window | `5` attempts in `300s`, locked for `900s`. |
| `ARGON2_TIME_COST`, `ARGON2_MEMORY_COST`, `ARGON2_PARALLELISM` | Argon2id password-hashing cost parameters | `3`, `65536` KiB, `4` threads. |
| `RECOGNIZER_BACKEND`, `FACE_MODEL`, `INSIGHTFACE_MODEL`, `INSIGHTFACE_HOME`, `FACE_DET_SIZE`, `ORT_INTRA_OP_THREADS` | Recognition backend, InsightFace pack (`buffalo_l` \| `buffalo_s`), model cache dir, detector input size, and ONNXRuntime intra-op threads | `insightface`, `buffalo_l`, `~/.insightface`, `640`, auto (`6` on 12-core CPU). |
| `MODEL_STATUS_RATE_LIMIT_MAX_REQUESTS`, `MODEL_STATUS_RATE_LIMIT_WINDOW_SECONDS`, `MODEL_EXPECTED_BYTES_BUFFALO_L`, `MODEL_EXPECTED_BYTES_BUFFALO_S` | `/api/model-status` throttling and progress-bar byte denominators | `60` req / `10.0s`; `288621354` / `159000000`. |
| `RECOGNITION_THRESHOLD`, `MATCH_THRESHOLD`, `MATCH_MARGIN` | Cosine similarity acceptance threshold and runner-up margin (`RECOGNITION_THRESHOLD` is a fallback alias) | `0.45`, `0.45`, `0.08`. |
| `KIOSK_RATE_LIMIT_MAX_REQUESTS`, `KIOSK_RATE_LIMIT_WINDOW_SECONDS`, `STATE_STORE`, `STATE_STORE_TTL_SECONDS` | Per-kiosk rate limits and kiosk state storage (`memory` \| `db`) | `120` req / `10s`, `memory`, `120s` TTL. |
| `RECOGNIZE_MAX_FRAME_BYTES`, `RECOGNIZE_MAX_DIMENSION`, `RECOGNIZE_MIN_FACE_AREA_RATIO`, `RECOGNIZE_REJECT_MULTIPLE_FACES` | Frame payload cap, downscale max side, min face ratio, multi-face handling | `2097152` bytes, `640` px, `0.02`, `false`. |
| `STREAK_REQUIRED`, `STREAK_WINDOW_SECONDS`, `REPLAY_HISTORY_SIZE`, `REPLAY_MAX_MAD` | Consecutive match streak requirement and frame replay detection bounds | `3` frames in `5.0s`, `10` hashes, `1.5` max MAD. |
| `LIVENESS_TIMEOUT_SECONDS`, `LIVENESS_BLINK_EAR_THRESHOLD`, `LIVENESS_BLINK_MIN_DROP`, `LIVENESS_MATCH_THRESHOLD`, `UNKNOWN_MERGE_WINDOW_SECONDS` | Liveness prompt timeout, blink EAR thresholds, challenge identity floor, and unknown-event merging | `6.0s`, `0.21`, `0.05`, `0.40`, `30s`. |
| `REGISTRATION_SESSION_TTL_SECONDS`, `MIN_REGISTRATION_POSES`, `REGISTRATION_MAX_FRAME_BYTES`, `POSE_PREVIEW_MAX_REQUESTS`, `POSE_PREVIEW_WINDOW_SECONDS` | Enrollment session lifetime, pose count, frame cap, and live preview throttle | `600s`, `5` poses, `2097152` bytes, `5` req / `1.0s`. |
| `DUPLICATE_THRESHOLD`, `SAME_PERSON_THRESHOLD`, `USER_DATA_DELETE_MODE` | Duplicate-person block, same-person registration threshold, and deletion mode (`anonymize` \| `delete`) | `0.50`, `0.40`, `anonymize`. |
| `QUALITY_MIN_DET_SCORE`, `QUALITY_MIN_FACE_AREA_RATIO`, `QUALITY_MIN_BLUR_VARIANCE`, `QUALITY_MIN_BRIGHTNESS`, `QUALITY_MAX_BRIGHTNESS` | Registration image-quality gates | `0.65`, `0.04`, `50.0`, `45.0`, `220.0`. |
| `QUALITY_FRONT_MAX_YAW_SCORE`, `QUALITY_YAW_MIN`, `QUALITY_PITCH_MIN`, `QUALITY_FRONT_DELTA_MAX`, `QUALITY_YAW_DRIFT_MAX`, `QUALITY_PITCH_DRIFT_MAX`, `QUALITY_YAW_MAX_DELTA`, `QUALITY_PITCH_MAX_DELTA`, `QUALITY_MAX_ROLL_DRIFT_DEG` | Registration head-pose acceptance windows relative to front baseline | Calibrated geometric thresholds in [app/config.py](app/config.py). |
| `WORK_START`, `WORKDAY_START_TIME`, `LATE_AFTER`, `LATE_AFTER_MINUTES`, `WORK_END`, `WORKING_DAYS`, `MIN_CHECKOUT_GAP_MINUTES`, `KIOSK_MODE` | Attendance rules in `Asia/Karachi` (`WORKDAY_START_TIME` and `LATE_AFTER_MINUTES` are fallback aliases) | `09:00`, `15` min, `17:00`, `0,1,2,3,4`, `60` min, `auto`. |
| `CRON_SECRET` | Bearer secret for `POST /api/cron/mark-absent` and `POST /api/cron/daily-summary` | Strong random secret; required in production if cron used. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `ADMIN_ALERT_EMAILS` | Optional count-only daily summary email settings | Leave unset to skip email. |
| `SEED_ADMIN_USERNAME`, `SEED_ADMIN_PASSWORD`, `SEED_ADMIN_ROLE` | Non-interactive defaults for `seed.py` / `flask seed-admin` | Empty / empty / `superadmin`. |

### Architecture

```text
Browser kiosk ──camera frames──> Flask API ──> Recognizer (InsightFace / mock)
     │                              │
     └── HTML/CSS/JS admin UI       ├── SQLite: attendance, audit, session/state metadata
                                    └── Fernet-encrypted FaceEncoding rows
```

Raw camera frames are decoded in memory and discarded. Pending registration embeddings are also process-memory-only and are not written to either state table. If a worker restarts after some poses were accepted, restart capture and collect all five poses again.

---

## Security Architecture (Phase 1)

- **Argon2id Password Hashing:** Admin credentials are hashed and verified with `argon2-cffi` (with automatic rehash checks on login and dummy hash verification for unknown accounts to reduce timing signals).
- **CSRF Protection:** `Flask-WTF` `CSRFProtect` is enabled globally across state-changing endpoints; clients fetch a session-bound token via `GET /auth/csrf-token` and pass `X-CSRFToken`.
- **Secure Session Cookies:** Configured with `HttpOnly=True`, `SameSite=Lax`, `Secure=True` (configurable only for local HTTP dev), and session clearing on login to prevent session fixation.
- **Login Rate Limiting & Lockout:** Combines sliding-window per-IP/per-username throttling with persistent DB-backed account lockout (`Admin.locked_until`), returning `429 Too Many Requests` with `Retry-After`.
- **Security Headers:** Sets `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy: camera=(self), microphone=(), geolocation=()`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, and `Cache-Control: no-store` on `/auth`, `/admin`, and `/api` routes.
- **Biometric Data Protection:** Face embeddings are serialized without `pickle` and encrypted using `Fernet` (`FERNET_KEY` from `.env`). Raw photos are never saved to disk or the database.
- **Timezone Consistency:** All application logic, SQLite datetime column types (`KarachiDateTime`), attendance date rollovers, and audit logs use `Asia/Karachi`.

---

## `/api/recognize` Response Contract (Phase 3)

Every request to `POST /api/recognize` requires a valid `X-Kiosk-Token` header and CSRF token (`X-CSRFToken`), with optional `X-Kiosk-Session` (defaults to `"default"`) and `X-Challenge-Nonce`. Oversized frames (> `RECOGNIZE_MAX_FRAME_BYTES`) return `413`; byte-identical or near-identical replay frames return `400` (`state: "replay_rejected"`).

| `state` | HTTP | Key Fields | Meaning |
| :--- | :--- | :--- | :--- |
| `no_face` | `200` | `faces_detected: 0` | No face above `RECOGNIZE_MIN_FACE_AREA_RATIO` in frame; streak reset. |
| `multiple_faces` | `200` | `faces_detected`, `reason` | Multiple valid faces detected during active challenge (or when `RECOGNIZE_REJECT_MULTIPLE_FACES=true`). |
| `scanning` | `200` | `streak`, `required`, `progress`, `user`, `score` | Temporal confirmation in progress (`n/N` consecutive frames within `STREAK_WINDOW_SECONDS`). |
| `challenge` | `200` | `challenge: {type, nonce, deadline, expires_in_seconds}`, `user` | Streak confirmed; client must perform `turn_left`, `turn_right`, or `blink` within `LIVENESS_TIMEOUT_SECONDS` (6s). |
| `verified` | `200` | `action` (`check_in` \| `check_out`), `name`, `user`, `status`, `time`, `check_in`, `check_out`, `date`, `score` | Liveness passed and attendance check-in or check-out recorded. |
| `already_marked` | `200` | `name`, `user`, `status`, `date`, `check_in`, `check_out` | User already has complete attendance for today (or minimum checkout gap not met). |
| `unknown` | `200` | `best_score`, `reason`, `alert` | Unregistered or ambiguous face (below `MATCH_THRESHOLD` or `MATCH_MARGIN`); merged `UnknownEvent` logged. |
| `liveness_failed` | `200` | `reason` (`timeout` \| `wrong_direction` \| `identity_mismatch` \| `invalid_nonce`), `challenge_type`, `detail` | Challenge failed or expired; no attendance marked, failure audit-logged. |
| `rate_limited` | `429` | `error`, `retry_after` (+ `Retry-After` header) | Kiosk exceeded `KIOSK_RATE_LIMIT_MAX_REQUESTS` in `KIOSK_RATE_LIMIT_WINDOW_SECONDS`. |

---

## Liveness Security Boundaries (Honest Threat Model)

- **What challenge-response liveness protects against:**
  - **Printed photos and static screenshots** held motionless in front of the kiosk camera, because byte-identical and near-identical replay frames are rejected and the user must satisfy a freshly issued random nonce challenge (`turn_left`, `turn_right`, or `blink`) within 6 seconds while matching the same enrolled identity across frames.
- **What it does NOT protect against:**
  - **Live video replay, puppeteered tablet/phone videos, or real-time deepfakes**, where an attacker plays or controls video clips depicting left/right head turns and blinks matching the on-screen challenge prompt.
  - **3D silicone/printed masks** worn by an attacker performing head movements.
  - Achieving resilience against sophisticated presentation attacks requires dedicated passive anti-spoofing neural models (PAD) and/or hardware depth/IR sensors in future iterations.

---

## Auto-Absent & Manual Overrides

- **CLI**: `flask --app run.py mark-absent [--date YYYY-MM-DD]`
- **Local Windows Task Scheduler (`schtasks`)**: Run end-of-day absent marking automatically without external cron webhooks:
  ```powershell
  schtasks /Create /TN "PresenceMarkAbsent" /SC DAILY /ST 23:55 /TR "\"C:\path\to\project\.venv\Scripts\flask.exe\" --app run.py mark-absent" /F
  ```
- **Optional Cloud Cron API**: `POST /api/cron/mark-absent` authenticated with `Authorization: Bearer <CRON_SECRET>` (compatible with GitHub Actions scheduled workflows or `cron-job.org` when hosted remotely)
- **Manual Override**: `POST /api/attendance/manual` (Admin + CSRF) accepting `user_id`, `date`, `status`, optional `check_in`/`check_out`, and a required `reason`. Marks `source="manual"` and `flagged=True`, and preserves prior values in `AuditLog` when editing existing records.

## Admin Dashboard APIs (Phase 5)

The admin dashboard's read endpoints require an authenticated admin session; admin, superadmin, and viewer roles may read them. Responses expose attendance and user metadata only and never include face images or embeddings. Attendance, people, and audit lists use server-side pagination with 25 rows per page.

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/dashboard/today` | Today metrics, arrivals, attention events, and kiosk health; accepts an optional `date` (`YYYY-MM-DD`). |
| `GET` | `/api/attendance` | Filtered attendance list; supports `from`, `to`, `q`, `status`, `source`, `flagged`, `sort`, `order`, and `page`. |
| `GET` | `/api/attendance/<record_id>` | Attendance details and safe manual-edit audit history. |
| `GET` | `/api/users` | Searchable people metadata and enrolled-pose counts; supports `q`, `active`, and `page`. |
| `PATCH` | `/api/users/<user_id>/status` | Activate or deactivate a person; admin/superadmin only and requires CSRF. |
| `GET` | `/api/audit` | Filterable audit log; supports `actor`, `action`, `from`, `to`, and `page`. |
| `GET` | `/api/settings` | Effective work hours, working days, kiosk mode, match thresholds, display format, and data-deletion mode. |
| `PUT` / `PATCH` | `/api/settings` | Validate and save runtime setting overrides (admin/superadmin + CSRF; viewer receives 403). |
| `POST` | `/api/settings/reset` | Reset one settings group (`work_hours`, `check_in`, `display`) back to config defaults (admin/superadmin + CSRF). |
| `POST` | `/api/register/pose-preview` | Admin + CSRF live pose feedback for an active registration session; send an unmirrored JPEG body with `X-Registration-Session` and `X-Pose` headers. Rate-limited to 5 requests/second; creates no embeddings, saved frames, or audit entries. |

The dashboard also reuses existing APIs for consent (`GET /api/consent` returns the v2 summary and full details), kiosk management (`GET /api/kiosks` and kiosk create/revoke routes), holidays, registration, biometric-data deletion, and manual attendance. Existing v1 consent records are retained unchanged; new registrations require v2. A person who does not consent can be recorded manually by an administrator.

### Synthetic demo data

For local development screenshots, run:

```powershell
flask --app run.py seed-demo
```

The command is available only in development or testing, is safe to rerun, and creates synthetic people and attendance history without creating biometric data.
Demo people are dated before the generated attendance history so daily and monthly reports include meaningful expected-day denominators.

## Reports and Exports (Phase 6)

The Reports page is available at `/admin/reports`. Admin, superadmin, and viewer sessions may read and export reports; exports are audited by actor, report type, format, and period without recording report contents. Report responses and files contain attendance metadata only and never include face images, embeddings, or biometric data. Dates and timestamps use Asia/Karachi.

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/reports/daily?date=YYYY-MM-DD` | Per-person daily attendance, holidays/off-days, check-in/out, worked hours, source, and flagged state. |
| `GET` | `/api/reports/monthly?month=YYYY-MM` | Per-person monthly totals, expected working days, attendance percentage, average check-in, and daily status strip values. |
| `GET` | `/api/reports/export?type=daily&date=YYYY-MM-DD&format=csv\|xlsx\|pdf` | Download a daily report in CSV, Excel, or PDF format. |
| `GET` | `/api/reports/export?type=monthly&month=YYYY-MM&format=csv\|xlsx\|pdf` | Download a monthly report in CSV, Excel, or PDF format. |
| `POST` | `/api/cron/daily-summary` | Bearer-authenticated, idempotently stores counts for the previous working day. |

Future periods and malformed dates/months are rejected with HTTP 400. CSV files are UTF-8 with BOM; CSV and XLSX text cells are protected against spreadsheet formula injection. Monthly Excel workbooks include a Summary sheet.
The Today page shows the latest saved aggregate summaries in its Recent days strip. To run the optional daily cron, set a strong `CRON_SECRET` and schedule `POST /api/cron/daily-summary` daily at 00:05 in the `Asia/Karachi` timezone, after the absent-marking job has completed. Send the configured secret as `Authorization: Bearer <CRON_SECRET>`. Optional SMTP alerts use `SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, and comma-separated `ADMIN_ALERT_EMAILS`; without an SMTP host or recipients, email is skipped. Emails include only the summary date and counts.

## Phase 7: Deployment and operations

### Face model memory

The app loads and warms the selected model once during startup; `/api/health` returns only `status` and `model_ready`. Set `FACE_MODEL=buffalo_l` for the larger/stronger model or `FACE_MODEL=buffalo_s` for the smaller package. As a practical deployment budget, reserve at least 4 GB RAM for `buffalo_s` and 8 GB for `buffalo_l`, with additional headroom for the OS, Python, and concurrent requests; actual use depends on provider/runtime. If startup reports insufficient memory, use `buffalo_s` or a larger host. Many free plans provide only roughly 512 MB–1 GB RAM, which is below these recommendations and is not sufficient for dependable InsightFace inference; those hosts may run UI-only/testing demos but not the production recognizer.

### Localhost Delivery & Cloud Hosting Rationale

Presence is delivered in **localhost mode** (`python run.py` or `waitress-serve --listen=0.0.0.0:8000 run:app`) rather than deployed to a free-tier cloud host for three engineering reasons:

- **Memory footprint:** Measured Waitress + `buffalo_l` RSS is **513–724 MB**, exceeding standard **512 MB** free-tier cloud containers before request concurrency headroom.
- **Persistent SQLite & cold starts:** Free cloud tiers wipe ephemeral SQLite disks on restart/redeploy and sleep containers after ~15 minutes of inactivity, forcing repeated cold model reloads.
- **Webcam security context:** Browser `getUserMedia` camera capture requires either `localhost` or valid HTTPS, so remote deployment requires a paid **>= 2 GB RAM** host with HTTPS termination and a persistent volume.

### Create a kiosk and register a person

1. Sign in at `/admin/login` with the administrator account created by `seed-admin`.
2. Open **Kiosks → Create kiosk**. Copy the token from the one-time modal and store it in the kiosk installation; it cannot be shown again. Revoke and replace a lost token.
3. Open **People → Register a person**. Present the consent notice, have the person affirm it, confirm it as the administrator, then capture all five guided poses and complete review.
4. Open the kiosk page and check in with the issued kiosk token. Never place tokens or `.env` values in screenshots or source control.

### Local and production start commands

Windows local development (PowerShell):

```powershell
$env:FLASK_ENV = "development"
$env:FLASK_DEBUG = "0"
flask --app run.py init-db
python run.py
```

Windows production-style WSGI server (run after configuring production environment variables and initializing the database):

```powershell
$env:FLASK_ENV = "production"
$env:FLASK_DEBUG = "0"
$env:STATE_STORE = "db"
flask --app run.py security-check
waitress-serve --listen=0.0.0.0:8000 run:app
```

Linux production (Gunicorn; keep one worker by default and put HTTPS termination in front):

```sh
export FLASK_ENV=production
export FLASK_DEBUG=0
export STATE_STORE=db
flask --app run.py init-db
flask --app run.py security-check
gunicorn --workers 1 --bind 0.0.0.0:${PORT:-8000} run:app
```

The root `Procfile` and `render.yaml` show the single-worker Linux setup. Configure `SECRET_KEY`, a valid generated `FERNET_KEY`, and `CRON_SECRET` as private service secrets. Configure a persistent disk for SQLite and set `STATE_STORE=db`. `FACE_MODEL` defaults to `buffalo_l`; the Render example selects `buffalo_s`. Do not deploy the InsightFace backend to a free host without confirming that its RAM and model-cache storage are sufficient.

### Security, benchmark, diagnostics, and retention commands

```powershell
# Production security check (prints PASS/FAIL without secrets)
flask --app run.py security-check

# Timestamped SQLite snapshot under instance/backups/
flask --app run.py backup-db

# Verify every enrolled user's embeddings belong to one identity (OK vs MIXED)
flask --app run.py check-enrollments

# Benchmark warm-up, detect+embed, 40/200/1000-user gallery matching, and /api/recognize latency
flask --app run.py benchmark-recognition

# Genuine vs impostor cosine distributions on stored embeddings (prints no biometrics)
flask --app run.py calibration-report

# Safe redacted diagnostics summary for support bug reports
flask --app run.py diagnostics

# Purge old unknown-face event metadata
flask --app run.py purge-unknown-events --days 90

# Export Final Report PDF and build submission archive
.\.venv\Scripts\python.exe .\scripts\export_final_report_pdf.py
powershell -ExecutionPolicy Bypass -File .\scripts\make_submission_zip.ps1
```

Store SQLite backups and your `FERNET_KEY` separately with restricted access. `flask --app run.py seed-demo` remains development/testing-only; it creates synthetic 40-person attendance history without creating biometrics.

### Operational health endpoints

- `GET /api/health` is public and returns only `{"status": "...", "model_ready": true|false}`.
- `GET /admin/health` requires an admin session and reports model readiness, database size, most recent kiosk heartbeat, and latest daily-summary run.

### Troubleshooting

- **Startup fails with `FERNET_KEY` error:** Generate a valid key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) and place it in `.env`. Never overwrite `.env` if encrypted face encodings already exist in the database.
- **Session expires immediately / login loops on local `http://127.0.0.1`:** `ProductionConfig` sets `SESSION_COOKIE_SECURE=true`. Over plain local HTTP in development, ensure `.env` sets `FLASK_ENV=development` and `SESSION_COOKIE_SECURE=false`; always keep `true` behind HTTPS in production.
- **Kiosk returns `401` or `403` on Settings:** Re-issue a kiosk token in **Kiosks** if revoked; confirm the signed-in admin holds role `admin` or `superadmin` (`viewer` accounts are intentionally read-only).
- **High CPU latency on kiosks or low-RAM warning:** Use `FACE_DET_SIZE=480` or switch `FACE_MODEL=buffalo_s` and verify `ORT_INTRA_OP_THREADS` fits your physical core count (`benchmark-recognition` prints real latencies).
- **Registration rejects poses (`MIXED` or identity mismatch):** Ensure bright even front lighting and one person only in frame; run `flask --app run.py check-enrollments` to identify mixed profiles requiring re-enrollment.

---

## Documentation & Deliverables

- [Supervisor Must-Read Guide (Markdown)](./00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.md) | [Supervisor Must-Read Guide (PDF)](./00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf)
- [Final Project Report (PDF)](./Presence_Final_Report.pdf) | [Final Report Copy (Programs/)](./Programs/Presence_Final_Report.pdf) | [Final Project Report (Markdown)](./docs/FINAL_REPORT.md)
- [Performance & Accuracy Report](./docs/PERFORMANCE_AND_ACCURACY.md)
- [Live Demo Walkthrough Script](./docs/DEMO_SCRIPT.md)
- [Failure Report Template](./docs/FAILURE_REPORT_TEMPLATE.md) & [Known Issues & Limits](./docs/KNOWN_ISSUES.md)
- [Security & Privacy](./docs/SECURITY_AND_PRIVACY.md)
- [Submission Checklist](./docs/SUBMISSION_CHECKLIST.md) & [Post-Submission Cleanup Checklist](./docs/CLEANUP_CHECKLIST.md)

For an existing database upgrade, take a backup first (`flask --app run.py backup-db`) and run `flask --app run.py init-db` to create new tables such as `settings`. SQLAlchemy `create_all` does not alter existing columns; use a schema migration if a future release alters existing columns.
