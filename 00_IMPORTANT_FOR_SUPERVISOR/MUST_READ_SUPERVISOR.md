# MUST READ — Supervisor Setup & Evaluation Guide

**Project:** Presence — AI Face-Recognition Attendance System  
**Repository:** [https://github.com/shanali90/AI_based_face_attandence](https://github.com/shanali90/AI_based_face_attandence) *(Private GitHub repository — Localhost delivery)*  
**Handover Reports:** Root `Presence_Final_Report.pdf` *(also copied under `Programs/Presence_Final_Report.pdf`)* | [docs/FINAL_REPORT.md](../docs/FINAL_REPORT.md) | [docs/DEMO_SCRIPT.md](../docs/DEMO_SCRIPT.md)

---

## 1. Why This Runs on Localhost (Honest Hosting Explanation)

Presence is delivered in **localhost mode** (`python run.py` or `waitress-serve --listen=0.0.0.0:8000 run:app`) rather than deployed on a free-tier cloud host (Render, Vercel, Railway free containers) for four measured engineering reasons:

1. **RAM Exceeds 512 MB Free Containers:** Under real Waitress production measurement with InsightFace `buffalo_l` loaded, server RSS reaches **513–724 MB** (`513.5–723.6 MB` measured across concurrent `/api/recognize` requests), exceeding 512 MB free-tier memory caps before OS or request headroom.
2. **Ephemeral SQLite Disks Are Wiped:** Free cloud tiers reset ephemeral container filesystems on restarts and redeploys, wiping enrolled biometric records and attendance tables unless attached to paid persistent block storage.
3. **15-Minute Sleep Forces Cold Reloads:** Free cloud tiers spin down idle services after ~15 minutes, forcing cold InsightFace (`~281 MB` pack) downloads/reloads on the next visitor.
4. **Browser Webcam Security Context (`getUserMedia`):** Browsers allow webcam capture only on `localhost` / `127.0.0.1` or valid HTTPS. Production remote hosting therefore requires a **paid >= 2 GB RAM host with HTTPS termination and persistent disk** (`4 GB` recommended for `buffalo_s`, `8 GB` for `buffalo_l`).

Production deployment manifests (`Procfile`, `render.yaml`, Waitress/Gunicorn single-worker setup, and authenticated cron endpoints) remain included and verified in this repository for paid/VPS hosting.

---

## 2. Start From Scratch (Fresh Machine Setup on Windows)

Run all commands in **Windows PowerShell** from the project root directory.

### Step 1 — Clone or Extract the Project

```powershell
# Either clone the private GitHub repository:
git clone https://github.com/shanali90/AI_based_face_attandence.git
cd AI_based_face_attandence

# Or extract Presence_Submission_<YYYYMMDD>.zip and cd into the extracted folder.
```

### Step 2 — Create Python 3.11 Virtual Environment & Install Packages

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# Optional: needed only to run ruff linting and Playwright browser E2E specs
python -m pip install -r requirements-dev.txt
npm install
```

### Step 3 — Configure `.env` & Generate Cryptographic Keys

Copy `.env.example` to `.env`, then generate fresh private keys (never share or commit `.env`):

```powershell
Copy-Item .env.example .env
python -c "import secrets; print('SECRET_KEY=' + secrets.token_hex(32))"
python -c "from cryptography.fernet import Fernet; print('FERNET_KEY=' + Fernet.generate_key().decode())"
python -c "import secrets; print('CRON_SECRET=' + secrets.token_hex(32))"
```

Open `.env` and:
- Paste the generated `SECRET_KEY`, `FERNET_KEY`, and `CRON_SECRET`.
- For **local HTTP** (`http://127.0.0.1:5000`), set `SESSION_COOKIE_SECURE=false` and `FLASK_ENV=development`. *(Keep `SESSION_COOKIE_SECURE=true` behind HTTPS in production.)*
- Once face encodings are saved in SQLite, **do not change `FERNET_KEY`** or stored embeddings cannot be decrypted.

### Step 4 — Initialize Database & Create Admin Account

```powershell
flask --app run.py init-db
flask --app run.py seed-admin

# Optional: populate 40 synthetic demo employees & historical logs (no real biometrics)
flask --app run.py seed-demo
```

### Step 5 — Start the Server Locally

**Option A — Standard local server (`http://127.0.0.1:5000`):**

```powershell
$env:FLASK_ENV = "development"
$env:FLASK_DEBUG = "0"
python run.py
```

**Option B — Production-style single-worker Waitress WSGI (`http://127.0.0.1:8000`):**

```powershell
$env:FLASK_ENV = "production"
$env:FLASK_DEBUG = "0"
$env:STATE_STORE = "db"
$env:SESSION_COOKIE_SECURE = "false"  # local HTTP test only; keep true under HTTPS
waitress-serve --listen=0.0.0.0:8000 run:app
```

> **Note:** Wait ~5–25 seconds on the very first run while InsightFace downloads (`~281 MB`) and warms `buffalo_l` into `~/.insightface`. Subsequent boots warm up in ~2–5 seconds from local cache.

---

## 3. How to Verify Everything Is Running Properly

Run through these 5 checks in order:

1. **Health & Model Loader Progress:**
   - Open `http://127.0.0.1:5000/api/health` (or query via PowerShell `Invoke-RestMethod http://127.0.0.1:5000/api/health`).
   - **Expected:** `{"status":"ok","model_ready":true}` once warm-up finishes. When opening `/admin/login` or `/kiosk` on first boot before warm-up completes, the model loader progress overlay polls `/api/model-status` until it reaches **100%**.
2. **Production Security Audit (`19/19 PASS`):**
   ```powershell
   $env:FLASK_ENV = "production"
   $env:STATE_STORE = "db"
   $env:SESSION_COOKIE_SECURE = "true"
   flask --app run.py security-check
   ```
   - **Expected:** All `19` security checks print `PASS` (no secret values are printed).
3. **Diagnostics & Enrollment Integrity (`0 MIXED`):**
   ```powershell
   flask --app run.py diagnostics
   flask --app run.py check-enrollments
   ```
   - **Expected:** Safe redacted configuration/system summary; `check-enrollments` reports `0` `MIXED` users.
4. **Automated Test Suites (`137 passed` + `26 passed`):**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -q
   npm run test:e2e
   ```
   - **Expected:** `137 passed` in `pytest` and `26 passed` Playwright Chromium E2E specs (plus `All checks passed!` from `.\.venv\Scripts\python.exe -m ruff check app tests scripts run.py seed.py`).
5. **Live Webcam Flow Walkthrough (see [docs/DEMO_SCRIPT.md](../docs/DEMO_SCRIPT.md)):**
   - Sign in at `http://127.0.0.1:5000/admin/login` with your seeded admin credentials.
   - Open **Kiosks** (`/admin/kiosks`) -> create a kiosk and copy its one-time token (`prs_kiosk_...`).
   - Open **People -> Register a person** (`/admin/people/register`) -> accept consent -> capture **all 5 guided poses** (`front`, `left`, `right`, `up`, `down`) -> submit. *(Attempts by a second person mid-session are rejected automatically.)*
   - Open `http://127.0.0.1:5000/kiosk` -> paste the kiosk token -> stand in front of the webcam -> complete the **3-frame streak + randomized liveness challenge** (`turn_left`, `turn_right`, or `blink`) until **Verified**.
   - Confirm the live entry immediately on **Today** (`/admin/today`), exportable **Reports** (`/admin/reports`), and the tamper-evident **Audit log** (`/admin/audit`).

---

## 4. Common Problems & Quick Fixes

| Symptom / Problem | Cause | Quick Fix |
| :--- | :--- | :--- |
| **Camera blocked / permission prompt never appears** | Browsers block `getUserMedia()` on insecure `http://` LAN IPs (`192.168.x.x`) | Always open via `http://127.0.0.1:5000` or `http://localhost:5000`, allow webcam access in browser site settings, and close other apps using the webcam. |
| **First startup pauses or shows loader overlay** | First launch downloads `buffalo_l` (~281 MB / 288,621,354 expected archive bytes) | Wait for the overlay progress bar to reach 100%; verify outbound internet for first download, or set `INSIGHTFACE_HOME` if pre-cached offline. |
| **App refuses to start (`FERNET_KEY` error)** | `.env` missing or invalid 32-byte URL-safe base64 key | Generate a fresh key via `Fernet.generate_key().decode()`. **Never overwrite an existing `.env` key** if enrolled biometrics are already saved in SQLite. |
| **`flask` is not recognized in PowerShell** | `.venv` not activated in the current shell | Run `.\.venv\Scripts\Activate.ps1` first, or invoke directly via `.\.venv\Scripts\flask.exe --app run.py ...`. |
| **Port `5000` or `8000` already in use** | Earlier server instance or another local app holds the port | Stop the old process or run on an alternate port: `$env:PORT = "5050"; python run.py`. |
| **Admin login loops / won't stay signed in on localhost** | `SESSION_COOKIE_SECURE=true` prevents cookies over plain HTTP | Set `SESSION_COOKIE_SECURE=false` in `.env` during local HTTP evaluation; restore `true` behind HTTPS in production. |
| **Head turn Left/Right or Up/Down feels inverted** | Certain USB/integrated cameras mirror preview axes differently | Run with `$env:FLASK_DEBUG = "1"`, open Registration Step 3, and click **`Left/Right look swapped: FLIP`** or **`Up/Down look swapped: FLIP`** (`instance/pose_calibration.json`). |
| **End-of-day `mark-absent` needs automation locally** | External cloud webhooks cannot reach `127.0.0.1` | Register a daily Windows Task Scheduler job (`schtasks`):<br>`schtasks /Create /TN "PresenceMarkAbsent" /SC DAILY /ST 23:55 /TR "\"C:\path\to\project\.venv\Scripts\flask.exe\" --app run.py mark-absent" /F` |
