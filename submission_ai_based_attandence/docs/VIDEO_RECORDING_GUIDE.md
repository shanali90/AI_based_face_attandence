# Demo Video Recording Guide (Windows 10 / 11)

This step-by-step guide walks through preparing, recording, trimming, and packaging a clean **5–6 minute** live demonstration following [DEMO_SCRIPT.md](./DEMO_SCRIPT.md).

> **Privacy Reminder:** Use synthetic accounts or consenting demo participants only. Never record plain `SECRET_KEY`, `FERNET_KEY`, `.env` contents, or copy-pasted real kiosk tokens visibly unless rotating them immediately after recording.

---

## 1. Preparation Checklist

- **Display resolution:** Set monitor / browser window to **`1920x1080`** (preferred) or **`1280x720`** at 100%–125% Windows scaling so tables and kiosk cards do not clip.
- **Clean browser profile:** Open a clean Chromium/Edge Guest or Incognito profile with bookmarks bar hidden and extensions off.
- **Suppress interruptions:** Turn on **Windows Focus Assist / Do Not Disturb** (`Win+N` -> Do Not Disturb) and mute messaging notifications.
- **Front lighting:** Face an even window light or desk lamp behind the webcam; avoid strong ceiling or window glare directly behind your head (`QUALITY_MIN_BRIGHTNESS = 45`).
- **Database state:** Ensure `seed-demo` (development mode) is populated for realistic Today/Report charts, or your demo test user/kiosk are prepared, with `TIME_FORMAT` set to `12h` (default).
- **Kiosk token ready in clipboard/notes:** Have an active kiosk token ready off-screen (paste quietly or pre-connect kiosk in a second tab before pressing record if keeping token private).
- **Pre-verify hardware:** Run the server (`python run.py` or `waitress-serve`), wait for the model loader to reach `Ready`, and do one 10-second camera mic/framing check before recording.

---

## 2. Recommended Tools & Recording Settings

| Setting | OBS Studio (Recommended) | Windows Game Bar (`Win + Alt + R`) |
| :--- | :--- | :--- |
| **Container / Codec** | `.mp4` (H.264 / NVENC or x264) | `.mp4` (built-in H.264) |
| **Resolution** | `1920x1080` or `1280x720` | Matches focused app/browser window (`1080p` / `720p`) |
| **Frame Rate** | `30 fps` (constant CFR) | `30 fps` |
| **Audio** | Microphone narration enabled (clean quiet room); desktop audio muted/low | Mic enabled; avoid notification chimes |
| **Capture Source** | **Window Capture** locked to the demo browser (prevents accidental desktop/terminal `.env` leaks) | Capture only the browser window |

---

## 3. Timed Shot List (5–6 Minutes)

Follows [DEMO_SCRIPT.md](./DEMO_SCRIPT.md) while covering live same-person registration security, kiosk liveness, 12-hour UX, Settings, and audit/exports:

| Time | Segment | On-Screen Actions | One-Line Narration |
| :--- | :--- | :--- | :--- |
| `0:00 – 0:45` | **1. Sign-in & Today** | Open `/admin/login`, sign in as prepared admin, land on `/admin/today`. Hover KPI cards (*Present*, *Late*, *Absent*, *Not yet in*), Recent days chart, Arrivals, Needs attention, and Kiosk health. | *"After Argon2id sign-in, Today summarizes Asia/Karachi 12-hour arrivals, late alerts, kiosk heartbeats, and previous-day aggregate trends without exposing any face imagery."* |
| `0:45 – 2:00` | **2. Registration, Consent & Same-Person Check** | Open **People -> Register a person**. Enter demo Name/Employee ID, show Consent v2 text, tick both boxes. In Step 3 camera: capture **Front**; optionally have a helper lean into **Left** briefly (showing immediate red rejection + red pose chip!), then have the **same person** complete `Left`, `Right`, `Up`, `Down` cleanly -> Review -> **Complete registration**. | *"Registration enforces explicit v2 consent, guides five head poses with baseline checks, and immediately rejects a different person mid-session so each profile stays tied to one identity."* |
| `2:00 – 3:10` | **3. Kiosk Check-In, Streak & Liveness** | Switch to `/kiosk` (connected to kiosk terminal), stand steady (`3`-frame scanning progress dots -> randomized **Turn Left / Turn Right / Blink** challenge ring), perform the prompt -> **Verified** outcome card in `12h` PKT time and updated Today strip counter. | *"The kiosk confirms identity across three consecutive frames and then issues a randomized timed liveness prompt to defeat static photographs before marking check-in."* |
| `3:10 – 3:40` | **4. Failure Case: Unknown Face** | Present an unregistered participant (or hold briefly while obscured/unmatched) -> show **Unregistered face detected** card on kiosk, then show the count-only Unknown row in **Today -> Needs attention** (no image saved). | *"Unregistered faces never create false check-ins and log only timestamp and score metadata—never images."* |
| `3:40 – 4:25` | **5. Manual Attendance Override & Audit** | Open **Attendance**, click **Add manual record** (or edit row), show `12-hour` input + `AM/PM` selector, enter required audit reason, save -> show **Manual / Flagged** badge and inspect row history drawer. | *"If someone opts out of biometrics or a camera is offline, admins can log or adjust attendance with 12-hour times and a mandatory audit reason."* |
| `4:25 – 5:25` | **6. Settings Live Toggle, Reports & Audit Log** | Open **Settings** -> briefly show **Display**, **Work hours**, **Check-in** -> toggle `24h` -> save toast -> glance at Today/Kiosk clock -> switch back to `12h`. Open **Reports**, preview Daily & Monthly tabs, export CSV/XLSX/PDF, then open **Audit log** showing `settings.updated`, `registration.finish`, and `report.export` (metadata only). | *"Admins can update work hours, check-in rules, and 12h/24h display live without restarting the server, while every export and override leaves a tamper-evident audit entry."* |

---

## 4. What to Highlight for Success & Failure Cases

- **Success cases:** Consent v2 checkbox pair, green/check pose progression (`5 of 5`), 3-frame streak dots -> pass liveness ring -> verified green badge, exported PDF/XLSX opened cleanly with 12h PKT times (`9:04 AM`, `Generated: ... PKT`).
- **Failure cases:** Same-person mismatch red warning & pose chip during enrollment (or liveness timeout/wrong direction if triggered), Unknown face alert on kiosk, validation error toast when manual reason is omitted, and empty/zero biometric visibility across Admin & Audit views.

---

## 5. Trimming, Naming & Target File Size

- **Trim dead air:** Trim startup loading delays and pauses cleanly using **Windows Clipchamp** (built into Windows 11), **OBS remux** (`File -> Remux Recordings`), or **LosslessCut** without re-encoding if possible.
- **File naming:** Save as **`Presence_Demo_<YourName>.mp4`** (e.g., `Presence_Demo_ShanAli.mp4`).
- **Target file size:** Aim for **`80–150 MB`** at `1280x720 @ 30 fps` (or **`150–300 MB`** at `1920x1080 @ 30 fps`; keep video bitrate around `2.5–4.5 Mbps` H.264 + `128 kbps` AAC audio so it uploads reliably while keeping dashboard text crisp).

---

## 6. Pre-Flight Checklist (Right Before Clicking Record)

- [ ] Browser zoomed cleanly at `100%`, bookmarks hidden, no developer console clutter.
- [ ] Window Capture only (no `.env` or secret terminal tabs visible on screen).
- [ ] Kiosk tab connected with an active kiosk token beforehand or token pasted off-screen.
- [ ] Camera lighting checked (face evenly lit, no harsh window behind you).
- [ ] `README` dev/prod server running (`model_ready = true`), mic test recorded and played back cleanly.
- [ ] Reset any temporary Setting tweaks (`12h` default) after practice run so demo matches production defaults.
