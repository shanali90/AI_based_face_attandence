# Known Issues & Operational Limitations

This file honestly lists known software, hardware, model, and operational limits observed during development, benchmarking, and server verification of Presence.

---

## 1. Biometric & Environmental Constraints

- **Lighting and glare:** Strong backlighting, dim illumination (mean luma `< 45`), or overexposed highlights (`> 220`) degrade SCRFD landmark accuracy and ArcFace embeddings.
- **Webcam hardware & motion blur:** USB webcams under `640x480`, aggressive hardware smoothing, or slow shutter speeds during head-turn challenges increase pose or liveness timeouts.
- **Occlusion & appearance changes:** Sunglasses, heavy lens reflections, medical masks, or hats obscuring eyes/brows block `landmark_3d_68` Eye Aspect Ratio (EAR) measurement and reduce cosine similarity.
- **Identical twins & close lookalikes:** 512-d ArcFace embeddings may exhibit elevated impostor similarity between identical twins; run `flask --app run.py calibration-report` and evaluate `MATCH_THRESHOLD` / `MATCH_MARGIN` before deployment.
- **Presentation-attack (liveness) boundaries:** Challenge-response (`turn_left`, `turn_right`, `blink`) combined with 16x16 frame replay checks deters motionless photographs and replayed single frames, but **does not stop** synchronized smartphone/tablet video replay, deepfakes, or realistic 3D masks.

## 2. Performance & Concurrency Boundaries

- **CPU inference latency (`buffalo_l`):** On a 12-logical-core CPU (`CPUExecutionProvider`), SCRFD + 1-face ArcFace inference at `FACE_DET_SIZE=640` takes `~265-280 ms` p50 (`~184 ms` empty-frame HTTP p50; `~529 ms` p50 under 4-thread concurrent Waitress load). Hosts needing higher headroom should set `FACE_DET_SIZE=480` (`~105 ms` HTTP p50) or `FACE_MODEL=buffalo_s`.
- **Memory footprint:** Production Waitress running `buffalo_l` starts at `~513.5 MB` RSS and reaches `~723.6 MB` under sustained `/api/recognize` load (with peak OS/model overhead requiring `4 GB` RAM for `buffalo_s` and `8 GB` for `buffalo_l` cleanly). 512 MB–1 GB cloud free tiers will fail or OOM.
- **Multi-worker caution:** Run a **single** WSGI worker (`--workers 1` in Gunicorn or single `waitress-serve` process) backed by SQLite WAL (`STATE_STORE=db`). Multiple OS processes sharing an un-pooled SQLite file would contend under concurrent enrollment/check-ins.

## 3. Workflow & Deployment Behaviors

- **Ephemeral in-memory registration poses:** Intentionally, pending registration embeddings stay strictly in process memory (`RegistrationSessionStore`) rather than database rows (`RegistrationSession` holds metadata only). Restarting the server mid-capture requires restarting Step 3 capture.
- **SQLite schema updates (`db.create_all()`):** `flask --app run.py init-db` creates new tables (`settings`, etc.) but does not run `ALTER TABLE` migrations on pre-existing schemas; existing deployments upgrading schemas should back up first (`backup-db`) or recreate schema.
- **HTTPS vs local HTTP cookies:** `ProductionConfig` enforces `SESSION_COOKIE_SECURE=True` by default. Plain HTTP access without HTTPS termination (or setting `SESSION_COOKIE_SECURE=false` strictly for local HTTP testing) prevents browsers from storing session cookies.
- **No built-in rotating log file:** Errors log to standard error / WSGI console by default unless captured by a process supervisor or placed under `instance/logs/*.log` for `flask --app run.py diagnostics`.
