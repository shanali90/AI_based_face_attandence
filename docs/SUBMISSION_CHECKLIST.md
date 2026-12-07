# Final Submission & Handover Checklist

Use this checklist before packaging the submission archive, delivering to the supervisor, and wiping local development artifacts.

---

## 1. Pre-Submission Verification Gates

- [ ] **Automated tests green:** Both `.\.venv\Scripts\python.exe -m pytest -q` and `npm run test:e2e` pass with zero failures and zero skipped assertions.
- [ ] **Static checks clean:** `.\.venv\Scripts\python.exe -m ruff check app tests scripts run.py seed.py` reports `All checks passed!` and `node --check` passes on every `app/static/js/*.js` file.
- [ ] **Security check passes:** Run production security audit cleanly:
  ```powershell
  $env:FLASK_ENV="production"; $env:FLASK_DEBUG="0"; $env:STATE_STORE="db"
  .\.venv\Scripts\flask.exe --app run.py security-check
  ```
  Confirm every line prints `PASS`.
- [ ] **Enrollment integrity verified:** Run `.\.venv\Scripts\flask.exe --app run.py check-enrollments` and confirm no unexpected `MIXED` enrollments remain.
- [ ] **Final report & supervisor PDFs exported:** Verify [Presence_Final_Report.pdf](../Presence_Final_Report.pdf), [Programs/Presence_Final_Report.pdf](../Programs/Presence_Final_Report.pdf), and [00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf](../00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf) render cleanly with zero literal `**` strings.
- [ ] **Live walkthrough verified:** Practiced end-to-end localhost demo using [DEMO_SCRIPT.md](./DEMO_SCRIPT.md) with no `.env` values or kiosk tokens exposed on screen.
- [ ] **Submission archive built & verified:** Run:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\make_submission_zip.ps1
  ```
  Confirm zero errors and verify the script lists only approved source, docs, `00_IMPORTANT_FOR_SUPERVISOR/`, `Presence_Final_Report.pdf`, `.gitignore`, `.env.example`, `tests/`, `scripts/`, and `Programs/presence-monthly-demo.{pdf,xlsx}`—zero `.venv`, `node_modules`, `.env`, `instance/`, `*.db`, `*.sqlite*`, `.insightface`, `__pycache__`, `test-results`, `.git`, raw PNGs, or face images.
- [ ] **Submission format confirmed with supervisor:** Verify preferred transfer mechanism (LMS/portal upload, shared drive, encrypted link) for `Presence_Submission_<YYYYMMDD>.zip` and `Presence_Final_Report.pdf`.

---

## 2. Client Confidentiality Notice & Post-Submission Cleanup

This project was built against client attendance workflows and privacy rules prohibiting retention of confidential credentials, model binaries, database copies, or facial embeddings on unapproved personal machines after handover.

Once supervisor receipt and grading/acceptance confirmation are complete, execute **every step** in [CLEANUP_CHECKLIST.md](./CLEANUP_CHECKLIST.md):

1. Stop all running Flask / Waitress / Playwright / Node processes.
2. Delete the local `.env`, `instance/` databases (`presence.db`, `-wal`, `-shm`), and `instance/backups/`.
3. Remove the local InsightFace cache (`%USERPROFILE%\.insightface\models`) and any temporary browser downloads or generated report files.
4. Remove working project folders (`.venv`, `node_modules`, build zips, local Git repositories/remotes created solely for development) and empty system & cloud recycle bins (including OneDrive trash if synced) after supervisor sign-off.
