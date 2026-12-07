# Project cleanup checklist

Before handing back or deleting the project, follow the client's confidentiality and retention requirements:

- [ ] Stop the Flask server, browser tests, and any background workers.
- [ ] Delete the project folder, including `.venv`, `node_modules`, temporary files, and local `.env`.
- [ ] Remove the InsightFace model cache (commonly `C:\Users\<you>\.insightface\models` on Windows).
- [ ] Delete SQLite databases, WAL/SHM files, and every database backup.
- [ ] Delete generated reports, screenshots, PDFs, and XLSX/CSV exports in `Programs/`.
- [ ] Remove any Git history, local clones, remotes, and hosted repositories if they were created for this submission.
- [ ] Remove AI-tool workspaces, task/session artifacts, uploaded files, and generated screenshots that contain project information.
- [ ] Empty recycle bins and any synchronized/cloud trash according to the client's policy.
- [ ] Confirm no project copies remain in Downloads, Desktop, OneDrive, browser downloads, or backup folders.

Do not delete client-owned or shared material without authorization. If retention is required, securely transfer the authorized deliverables first and verify receipt.
