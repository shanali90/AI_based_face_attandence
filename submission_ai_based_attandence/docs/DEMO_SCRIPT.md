# Presence supervisor demo (5 minutes)

Use synthetic accounts and records only. Do not enroll a real person without their informed consent.

1. **Sign in and Today (45 sec).** Open `/admin/login`, sign in as the prepared admin, then show Present/Late/Absent/Not yet in, arrivals, attention events, and kiosk health. Expected: Karachi date/time and no face imagery.
2. **Register a person (60 sec).** Use a consenting demo participant or the synthetic test setup. Enter name and employee ID, show the current consent text, have the person tick consent and the admin confirm, capture front/left/right/up/down, then review and complete. Expected: five accepted poses and a new person; only encrypted embeddings are stored.
3. **Kiosk check-in and liveness (60 sec).** Open the kiosk page, authenticate with a prepared kiosk token, present the enrolled person, and follow the randomized turn/blink prompt. Expected: a liveness challenge, then a verified check-in and a Present/Late attendance row.
4. **Unknown face (30 sec).** Present an unenrolled demo face. Expected: an unknown event with count/time metadata only; no image or embedding is saved or displayed.
5. **Manual attendance (45 sec).** In Attendance, add or edit a record with a reason. Expected: the row is explicitly Manual and flagged, and the change is visible in the audit history.
6. **Reports and audit (60 sec).** Open Reports, switch Daily/Monthly, export CSV, XLSX, and PDF, then open Audit log. Expected: Karachi period/generated labels, one-decimal worked hours, an export audit event with only actor/type/format/period, and no report contents in that audit entry.

For screenshot data, run `flask --app run.py seed-demo` in development or testing. This creates 40 synthetic users and attendance from the start of the previous calendar month through today, but no biometric data. The command is blocked in production.
