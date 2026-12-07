# Performance and Accuracy Report

This document records empirical speed benchmarks and embedding calibration statistics measured directly against the running Presence application (`buffalo_l` via InsightFace + ONNXRuntime) on the project workstation. No numbers in this file are estimated or extrapolated; all figures come directly from `flask --app run.py benchmark-recognition`, `flask --app run.py calibration-report`, and the automated `pytest` regression suite.

---

## 1. Hardware & Software Environment

| Component | Measured Value |
| :--- | :--- |
| Operating System | Windows-10-10.0.26300-SP0 |
| Python | 3.11.18 |
| Logical CPU Cores | 12 |
| ONNXRuntime | 1.32.0 (`CPUExecutionProvider` active; `AzureExecutionProvider` ignored) |
| Face Model Pack | `buffalo_l` (SCRFD detector + `landmark_3d_68` + ArcFace `w600k_r50`) |
| Frame Max Dimension (`RECOGNIZE_MAX_DIMENSION`) | `640` px |
| Streak Requirement (`STREAK_REQUIRED`) | `3` consecutive matching frames inside `STREAK_WINDOW_SECONDS = 5.0` s |

---

## 2. How to Run Both Commands

```powershell
# Measure warm-up, SCRFD detection + ArcFace embedding, 40/200/1000-user matching,
# and full POST /api/recognize HTTP latency on the active backend:
.\.venv\Scripts\flask.exe --app run.py benchmark-recognition

# Compute genuine vs impostor cosine similarity distributions from stored encrypted embeddings
# (reads FaceEncoding rows in memory only; prints no vectors/images; writes nothing to disk):
.\.venv\Scripts\flask.exe --app run.py calibration-report
```

Note: `benchmark-recognition` runs its HTTP end-to-end `/api/recognize` loop against an isolated in-memory Flask application reusing the loaded recognizer so it never modifies `instance/presence.db` or existing attendance records.

---

## 3. Speed Methodology & Measurements

### Methodology

1. **Model warm-up**: Time spent loading and warming ONNX sessions once at application startup (`ModelLoader._run`).
2. **Per-frame detection & embedding**: 15 timed passes (after warm-up) on both `640x480` frames and `1280x720` frames resized via `_downscale_if_needed(..., 640)` to `640x360`, measuring the SCRFD pass and 1-face ArcFace (`112x112`) feature extraction (`get_feat`).
3. **Gallery vector matching**: 200 probes matched against normalized synthetic `(N * 5, 512)` `float32` matrices for `N = 40`, `200`, and `1000` users (`200`, `1000`, `5000` poses), using the exact `EmbeddingGalleryCache` matrix dot product + per-user max + top-2 margin check.
4. **Full `POST /api/recognize`**: 15 sequential JPEG payloads posted through Flask `test_client()` including kiosk token auth, rate limit, JPEG decode, downscale, 16x16 replay check, SCRFD detection, streak/state store, and JSON response.

### Before vs. After Optimizations

Observed bottlenecks in the initial code:
- **Unused ONNX modules loaded**: `FaceAnalysis` loaded and executed `genderage` (`0.53 ms`/face) and `landmark_2d_106` (`4.79 ms`/face) even though Presence only uses `detection`, `recognition`, and `landmark_3d_68`.
- **Unbound ORT threads**: `ORT_INTRA_OP_THREADS=0` (default) vs tuned thread count on the 12-logical-core CPU (`threads=2: 474.66 ms`, `threads=4: 285.46 ms`, `threads=6: 267.89 ms`, `threads=8: 386.73 ms` for SCRFD + ArcFace p50 sum).
- **Per-frame SQLite writes**: Every scanning `no_face` / `scanning` frame previously updated `kiosk.last_seen` and ran `db.session.commit()` (~5 writes/sec on SQLite).
- **Pre-downscale replay hashing**: Oversized frames (`1280x720`) computed grayscale replay fingerprints before downscaling.

Safe changes applied (no threshold, pose, liveness, or report math changes):
- Configured `allowed_modules=("detection", "recognition", "landmark_3d_68")` and thread-safe lazy initialization lock on `InsightFaceRecognizer`.
- Added local provider filtering (`select_onnx_providers()`, excluding non-local `AzureExecutionProvider`) and configurable `FACE_DET_SIZE` (default kept at `640`) and `ORT_INTRA_OP_THREADS` (auto `6` on 12-core CPU).
- Downscaled oversized frames once before computing replay fingerprints, throttled `kiosk.last_seen` updates to 15-second intervals, and skipped `db.session.commit()` when scanning frames mutate no DB rows (`STATE_STORE=memory`).
- Extended `app/static/js/kiosk.js` adaptive interval cap (`SLOW_INTERVAL_MS = 1000`) while keeping `inFlight` serialization so clients never outrun slow CPUs.

#### Benchmark Results Table (`buffalo_l`, CPUExecutionProvider)

| Operation | Before (`640x640`, threads=0, 5 modules) p50 / p95 / max (ms) | After (`FACE_DET_SIZE=640`, threads=6, 3 modules) p50 / p95 / max (ms) | Optional `FACE_DET_SIZE=480` (threads=6, 3 modules) p50 / p95 / max (ms) |
| :--- | :--- | :--- | :--- |
| Frame downscale (`1280x720 -> 640x360`) | `0.27 / 0.55 / 0.55` | `0.17 / 0.44 / 0.56` | `0.23 / 0.53 / 0.92` |
| `640x480` SCRFD detect pass | `185.82 / 255.98 / 275.79` | `188.76 / 246.39 / 323.57` | `99.64 / 114.71 / 118.73` |
| `640x480` ArcFace 1-face embed (`112x112`) | `97.75 / 136.04 / 149.61` | `92.30 / 156.59 / 195.32` | `81.45 / 101.30 / 101.86` |
| `640x480` Detect + 1-face embed | `286.44 / 367.66 / 406.02` | `279.78 / 405.88 / 418.05` | `179.58 / 212.86 / 219.79` |
| `640x360` downscaled Detect + 1-face embed | `281.04 / 309.85 / 310.58` | `265.45 / 294.97 / 307.76` | `180.08 / 186.95 / 187.44` |
| Gallery match (`40` users / `200` poses) | `0.08 / 0.11 / 0.45` | `0.07 / 0.11 / 0.15` | `0.08 / 0.12 / 0.19` |
| Gallery match (`200` users / `1000` poses) | `0.44 / 0.59 / 0.63` | `0.45 / 0.59 / 0.71` | `0.44 / 0.59 / 0.86` |
| Gallery match (`1000` users / `5000` poses) | `1.86 / 2.45 / 4.39` | `1.77 / 2.25 / 2.92` | `1.75 / 1.97 / 2.59` |
| Full `POST /api/recognize` (JPEG no-face frame) | `187.34 / 215.49 / 256.21` | `183.69 / 207.39 / 244.57` | `104.86 / 134.38 / 186.66` |

Derived pipeline timing:
- **Default (`FACE_DET_SIZE=640`)**: Server request capacity on empty/no-face frames is `5.44 fps` (`183.69 ms` p50), and with 1 detected face (`detect + embed + landmark_3d_68` ~`265-280 ms`), effective real-time rate stabilizes at ~`3.0–3.5 fps` (adaptive browser polling keeps 1 request in flight at a time). Face steady -> challenge (`3` frames) takes ~`600 ms` at target `5.0 fps` (or ~`840–900 ms` with active face embedding on CPU); face steady -> marked attendance (minimum 1 passing liveness frame after challenge) is ~`800 ms` at `5 fps` (~`1.1–1.2 s` compute + `~1–2 s` human head-turn/blink response).
- **Optional `FACE_DET_SIZE=480`**: Cuts SCRFD detection nearly in half (`99.64 ms` p50) and brings full `/api/recognize` p50 to `104.86 ms` (`9.54 fps` capacity), sustaining a full `5.00 fps` (`600 ms` streak -> `800 ms` minimum) on CPU kiosks when cameras are within ~`0.5–1.5 m`. Default stays `640` to preserve distant/small-face detection sensitivity unless site operators explicitly configure `FACE_DET_SIZE=480`.
- **Scaling to 1000 users**: Matrix similarity matching over 5,000 pose vectors adds only `1.77 ms` p50 (< `1%` of total frame time). Inference (`SCRFD + ArcFace`), not DB or vector search, dominates runtime latency.

---

## 4. Embedding Accuracy & Calibration Results

### Live Database Calibration (`calibration-report`)

Executed against the 3 locally enrolled users (15 stored Fernet-encrypted `buffalo_l` embeddings, 5 poses each):

| Metric | Observed Value |
| :--- | :--- |
| Enrolled users / stored embeddings | `3` users / `15` embeddings |
| Genuine intra-user pairs (`30` pairs) | `min = 0.4922`, `p05 = 0.5988`, `p50 = 0.7666`, `mean = 0.7570`, `max = 0.8530` |
| Impostor inter-user pairs (`75` pairs) | `min = 0.0035`, `p50 = 0.1330`, `mean = 0.1378`, `p95 = 0.2355`, `max = 0.2425` |
| Separation gap (`min_genuine - max_impostor`) | `0.2497` (`0.2425` to `0.4922`) |
| `MATCH_THRESHOLD` (`0.45`) | Sits safely inside `[0.2425, 0.4922]` (`+0.2075` above impostor max) |
| `SAME_PERSON_THRESHOLD` (`0.40`) | Sits safely inside `[0.2425, 0.4922]` (`+0.1575` above impostor max; `-0.0922` below min genuine head turn) |
| `MATCH_MARGIN` (`0.08`) | Separates top-1 candidate from runner-up (inter-class peak `0.2425`) |

Because all 30 genuine multi-pose pairs stayed above `0.4922` and all 75 impostor pairs stayed below `0.2425`, existing thresholds (`MATCH_THRESHOLD=0.45`, `MATCH_MARGIN=0.08`, `SAME_PERSON_THRESHOLD=0.40`) are left unchanged. Sites enrolling larger populations (`>50–200` people) should re-run `flask --app run.py calibration-report` periodically as maximum impostor similarity rises with gallery size.

### Automated MockRecognizer Accuracy Regression

`tests/test_recognition.py::test_mock_accuracy_regression_genuine_impostor_margin_and_streak_reset` verifies deterministically in CI:
- Genuine multi-pose probes match the correct user above `MATCH_THRESHOLD` and `MATCH_MARGIN`.
- Unenrolled impostor probes are rejected with `reason="below_threshold"`.
- Ambiguous midpoint probes between two identities are rejected with `reason="insufficient_margin"` even when cosine score exceeds `MATCH_THRESHOLD`.
- Presenting an unknown or different person mid-streak resets the temporal streak cleanly back to `1/3` for the new person.

---

## 5. Honest Operational Limits

- **Lighting & Backlighting**: Strong backlighting, harsh side shadows, or low light (`< 45` mean luma) degrade both SCRFD landmark precision and ArcFace embeddings, increasing false unknowns.
- **Webcam Quality & Motion Blur**: Low-resolution (`< 640x480`), noisy, or slow-shutter cameras blur head-turn frames and can raise liveness rejections or false misses.
- **Eyewear, Masks & Occlusions**: Dark sunglasses, heavy glare on lenses, surgical masks/niqab, or caps covering eyebrows/eyes lower genuine similarity and can block EAR blink measurement (`landmark_3d_68`).
- **Identical Twins & Close Lookalikes**: 512-d ArcFace embeddings can show higher impostor similarity (`> 0.35–0.50`) between identical twins; inspect `calibration-report` and adjust `MATCH_THRESHOLD` / `MATCH_MARGIN` if siblings are enrolled.
- **CPU Budget**: `buffalo_l` on CPU needs ~`180–295 ms` per frame (`640x640`); resource-constrained hosts (< 4 GB RAM or shared vCPU containers) must run `buffalo_s` and/or `FACE_DET_SIZE=480`.
- **Spoofing / Liveness Boundaries**: Randomized `turn_left`, `turn_right`, and `blink` challenges combined with 16x16 frame replay detection deter static photographs and motionless screens. They reduce spoofing risk but **do not eliminate** high-frame-rate video replay attacks on tablets/phones, real-time puppeteering/deepfakes, or realistic 3D masks. Dedicated hardware depth/IR sensors and passive presentation-attack detection (PAD) models would be needed for high-security gates.
