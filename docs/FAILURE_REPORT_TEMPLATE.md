# Presence Failure & Bug Report Template

Copy and fill out this template when reporting a defect, recognition anomaly, or deployment failure. **Never attach real webcam photos of unconsenting people, raw `.env` secrets (`SECRET_KEY`, `FERNET_KEY`, `CRON_SECRET`, `SMTP_PASSWORD`), or kiosk bearer tokens.**

---

## Report Metadata

- **Reported by (Who):** `<your name / role>`
- **Date & Time (When, PKT):** `<YYYY-MM-DD HH:MM AM/PM PKT>`
- **Severity:** `[ ] blocker` / `[ ] major` / `[ ] minor`
  - *Blocker*: Application fails to start, attendance cannot be recorded, authentication broken, or security/privacy leak.
  - *Major*: Core feature degraded with a workaround (e.g., manual entry works while kiosk fails on specific camera).
  - *Minor*: UI copy/formatting flaw or non-critical edge issue.

## 1. Summary

`<One or two plain-language sentences describing the problem and affected page/command.>`

## 2. Steps to Reproduce

1. `<Page or CLI command accessed (e.g., /kiosk or /admin/people/register)>`
2. `<Action taken (input values, browser/camera used, setting changed)>`
3. `<Observed point of failure>`

## 3. Expected vs. Actual Behavior

- **Expected:** `<What should happen according to README / documentation>`
- **Actual:** `<Exact UI status text, HTTP status code, or CLI output observed>`

## 4. Visual Evidence (Redacted)

- **Screenshot or screen-recording link:** `<Attach path or URL; blur or avoid capturing plain kiosk tokens or faces unless authorized>`

## 5. Safe Diagnostics Output

Run this command on the host machine and paste the **entire output** below (it automatically redacts secrets, tokens, Fernet strings, and embedding vectors):

```powershell
.\.venv\Scripts\flask.exe --app run.py diagnostics
```

```text
<Paste flask --app run.py diagnostics output here>
```
