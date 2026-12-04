# Step 2: Real-Time Wall-Clock Timestamps Ground Truth

> **Parent Master Roadmap**: `.TODO/session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap.md` (`--parent session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap --milestone 2`)
> **Architecture Blueprint**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 10, 15, 21, 24`), `docs/architecture/CURRENT_ARCHITECTURE.md` (§12)
> **Goal**: Make real-world wall-clock timestamps the consistent ground truth across recordings, HUDs, tables, and scrubbers (`OBS-127`). Persist recording `started_at`, `base_epoch`, and `epoch_source` on `video_runs` (both `batch` and `live_capture`), display local wall-clock time on `#live` HUD (`CanvasHudOverlay` & telemetry pill), `#live-dvr-time-label` (from `dvr.started_at`), `#videos` scrubber/library/report cards, and normalize `#timeline` UTC DB strings to browser local time consistently with `#alerts` and `#journey`.

---

## Public Surface, Modularity Budgets & Contracts

### 1. Modularity Budget Guardrails
- Enforce `<= 350L` soft (`< 500L` hard), `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`.
- **Near-Ceiling Files (Keep Line-Neutral or Extract)**:
  - `dashboard/services/stream_recording.py` (`348L`, cap `<= 349L`) — reflow existing `save_report_run` call line-neutrally.
  - `dashboard/services/video_analytics_service.py` (`349L`) — extract duplicated `config_meta` dict into `_build_config_meta(opts)` so net line count does not grow.
  - `dashboard/static/js/video_library.js` (`471L`, cap `<= 471L`) — keep strictly line-neutral.
  - `dashboard/static/js/video_batch_reports.js` (`347L`, cap `<= 348L`) — keep strictly line-neutral.
  - `dashboard/static/js/gallery_timeline.js` (`348L`) — keep strictly line-neutral.
  - `dashboard/static/index.html` (`178L`, cap `<= 179L`), `dashboard/static/video_scrubber.js` (`339L`, cap `<= 339L`), `dashboard/static/js/scrubber_timeline_slider.js` (`180L`, cap `<= 180L`) — do NOT modify.
- **Core Semantics**:
  - `started_at`: real-world Unix epoch of media frame 0 (`NULL` when unknown).
  - `base_epoch`: Unix epoch actually used as base for event timestamps (`base_epoch + media_offset_sec`).
  - `epoch_source`: `live_capture` | `filename` | `processing`.
  - Frontend displays wall-clock time ONLY when `started_at` (or live telemetry `timestamp` / `dvr.started_at`) is present; when `NULL`, keep relative-only labels.

### 2. Scenario Combinations Matrix
| Scenario | Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Batch on Timestamped Filename** | Run `VideoIndexer` / analytics on `<cam>_YYYYMMDD_HHMMSS_<hex6>.mp4` | `epoch_source == "filename"`, `started_at == base_epoch == local epoch`, step timestamps = `base_epoch + video_ts` | `tests/test_step2_session4_timestamps.py` |
| **Batch on Re-Indexed Live Recording** | Re-index recording that already has a `live_capture` `video_runs` row | `resolve_recording_epoch` picks newest `live_capture` `started_at`, `epoch_source == "live_capture"` | `tests/test_step2_session4_timestamps.py` |
| **Batch on Arbitrary Upload** | Run analytics on `upload_clip.mp4` without timestamp pattern | `started_at` is `None`, `epoch_source == "processing"`, `base_epoch` = processing wall start; `#videos` keeps relative-only label | `tests/test_step2_session4_timestamps.py`, `tests/test_step2_session4_timestamps_frontend.py` |
| **Live Capture Stop** | Stop active recording in `StreamRecordingController` | Persists `live_capture` row with `started_at == meta["started_at"]`, `base_epoch == started_at`, `epoch_source == "live_capture"` | `tests/test_step2_session4_timestamps.py` |
| **`#live` HUD & Telemetry Pill** | Telemetry with valid Unix `timestamp` | `CanvasHudOverlay.drawCanvasHud` appends ` • HH:MM:SS` to `line2` (`line1` unchanged); `#stream-telemetry-hud` appends ` • HH:MM:SS` | `tests/test_step2_session4_timestamps_frontend.py` |
| **DVR Timeshift Label** | `#live-dvr-time-label` with `dvr.started_at` | Displays local clock at `dvr.started_at + playheadOffset` alongside relative DVR span | `tests/test_step2_session4_timestamps_frontend.py` |
| **`#videos` Scrubber & Library** | Load video/run with `started_at` or `recorded_at` | Scrubber shows `• 🕒 HH:MM:SS` when `baseEpoch` valid and `"0:16.00"` when null; library card shows `recorded_at`; report switcher shows local datetime | `tests/test_step2_session4_timestamps_frontend.py` |
| **`#timeline` Sighting Cards** | Render UTC DB timestamp `"YYYY-MM-DD HH:MM:SS"` | `WallClock.formatDbUtc` parses as UTC and renders browser-local datetime consistently with `#alerts`/`#journey` | `tests/test_step2_session4_timestamps_frontend.py` |

---

## Milestone 1: Backend Contracts & Persistence

- [x] **intelligent_tracker/repositories/video_schema.py**: Add `("video_runs", "started_at", "REAL")`, `("video_runs", "base_epoch", "REAL")`, and `("video_runs", "epoch_source", "TEXT DEFAULT ''")` to `_MEDIA_COLUMN_MIGRATIONS`, extend `UPSERT_VIDEO_RUN_SQL` to 15 columns with `COALESCE` preservation on conflict, and update module docstring.
- [x] **intelligent_tracker/repositories/video_run_helpers.py**: Extend `build_save_params` with `started_at`, `base_epoch`, and `epoch_source`, rejecting non-finite floats and defaulting `base_epoch = started_at` when only `started_at` is provided.
- [x] **intelligent_tracker/repositories/video_run_repo.py**: Pass `started_at`, `base_epoch`, and `epoch_source` through `save_video_run`, add columns to `_RUN_COLS`, detection-stream queries, and `_hydrate_video_run`, and remove unused `_normalize_detector_sig` if unreferenced.
- [x] **intelligent_tracker/video/recording_epoch.py**: Create domain module with `parse_recording_filename_epoch(filename)` and `resolve_recording_epoch(video_path, db=None)` implementing `live_capture` -> `filename` -> `(None, "processing")` resolution without importing `dashboard`.
- [x] **intelligent_tracker/batch.py**: Add optional `base_epoch: float | None = None` to `VideoIndexer.process_video()` so `state["base_epoch"]` drives frame step timestamps while `start_wall_time` stays exclusively for elapsed/FPS reporting.
- [x] **intelligent_tracker/batch_reporting.py**: Include `"base_epoch": state.get("base_epoch")` in `build_final_report()`.
- [x] **dashboard/services/video_analytics_service.py**: Extract `_build_config_meta(opts)` to stay under 349L, resolve `(epoch, src)` via `resolve_recording_epoch(path, db=db)`, pass `base_epoch=epoch` into `process_video()`, and forward `started_at`, `base_epoch`, and `epoch_source` in `finalize_analytics_report()`.
- [x] **dashboard/services/video_report_store.py**: Forward optional `started_at`, `base_epoch`, and `epoch_source` through `save_report_run()` to `save_video_run()`.
- [x] **dashboard/services/stream_recording.py**: Reflow `_persist_live_capture_run()` line-neutrally (`<= 348L`) to pass `started_at=meta.get("started_at")` and `epoch_source="live_capture"` into `save_report_run()`.
- [x] **dashboard/routers/videos.py** & **dashboard/services/recording_dvr_bridge.py**: Add `"recorded_at"` from `parse_recording_filename_epoch(filename)` in `/api/videos` file helper and `session.get("started_at")` on active DVR entries.
- [x] **tests/test_step2_session4_timestamps.py**: Add isolated unit/API tests covering schema migration, `video_runs` round-trip & `COALESCE` preservation, filename/DB epoch resolution, `VideoIndexer` `base_epoch` propagation, `live_capture` persistence, and `/api/videos` `recorded_at`.
- [x] **Verifier (Milestone 1)**:
  - [x] `diagnose.py tests tests/test_step2_session4_timestamps.py tests/test_step2_clock_and_coordinates.py tests/test_step4_live_recording_handoff.py`
  - [x] `diagnose.py probe run sightings_provenance_probe`

---

## Milestone 2: Frontend Wall-Clock Display

- [ ] **dashboard/static/js/wall_clock_format.js**: Create `window.WallClock` helper module (`toEpochSeconds`, `formatDateTime`, `formatClock`, `formatDbUtc`, `mediaWallClock`) rejecting relative offsets (`<= 1e8`) and converting UTC DB strings (`YYYY-MM-DD HH:MM:SS[.fff]`) to browser local time.
- [ ] **dashboard/static/partials/scripts_traceability.html**: Load `/static/js/wall_clock_format.js` as the first script tag in the partial without touching `index.html`.
- [ ] **dashboard/static/js/canvas_hud_overlay.js**: Append local clock `• HH:MM:SS` to `line2` in `drawCanvasHud()` when `scene.telemetry?.timestamp` resolves via `WallClock`, keeping `line1` untouched.
- [ ] **dashboard/static/js/live_player.js**: Append local clock `• HH:MM:SS` to `#stream-telemetry-hud` in `updateInferenceLagHud()` when `telemetryData.timestamp` resolves cleanly.
- [ ] **dashboard/static/js/live_dvr_scrubber.js**: Store `state.startedAt = data.dvr?.started_at ?? null` in `onTelemetry()` and append local playhead clock to `#live-dvr-time-label` in `dvr_timeshift` mode.
- [ ] **dashboard/static/js/scrubber_playback_state.js** & **dashboard/static/js/scrubber_overlay.js** (or library bridge with headroom): Add `setBaseEpoch(epochOrNull)` / `getBaseEpoch()`, display `• 🕒 HH:MM:SS` in `updateTimelineUI()` only when `baseEpoch` is valid (keeping `"0:16.00"` otherwise), and wire `started_at` on detection/DVR source loads and resets.
- [ ] **dashboard/static/js/video_library.js**: Append `• 🕒 <local datetime>` to `renderVideoFileCard()` filesize line when `file.recorded_at` is set, staying line-neutral (`<= 471L`).
- [ ] **dashboard/static/js/video_batch_reports.js**: Format history switcher timestamps with `WallClock.formatDateTime(r.started_at ?? r.timestamp)` line-neutrally (`<= 348L`).
- [ ] **dashboard/static/js/gallery_timeline.js**: Normalize DB UTC strings via `WallClock.formatDbUtc(s.timestamp)` in `buildSightingCardHtml()`, staying line-neutral (`<= 348L`).
- [ ] **tests/test_step2_session4_timestamps_frontend.py**: Add TZ-independent Node VM tests covering `WallClock`, `gallery_timeline.js`, `canvas_hud_overlay.js`, `live_dvr_scrubber.js`, `scrubber_playback_state.js`, and `video_library.js`.
- [ ] **Verifier (Milestone 2)**:
  - [ ] `diagnose.py tests tests/test_step2_session4_timestamps.py tests/test_step2_session4_timestamps_frontend.py`
  - [ ] `diagnose.py audit --path intelligent_tracker/repositories/video_schema.py intelligent_tracker/repositories/video_run_helpers.py intelligent_tracker/repositories/video_run_repo.py intelligent_tracker/video/recording_epoch.py intelligent_tracker/batch.py intelligent_tracker/batch_reporting.py dashboard/services/video_analytics_service.py dashboard/services/video_report_store.py dashboard/services/stream_recording.py dashboard/routers/videos.py dashboard/services/recording_dvr_bridge.py dashboard/static/js/wall_clock_format.js dashboard/static/js/canvas_hud_overlay.js dashboard/static/js/live_player.js dashboard/static/js/live_dvr_scrubber.js dashboard/static/js/scrubber_playback_state.js dashboard/static/js/video_library.js dashboard/static/js/video_batch_reports.js dashboard/static/js/gallery_timeline.js --max-lines 350 --max-fn-lines 40`

---

## Milestone 3: Sign-Off, Docs & Review Gate Handoff

- [ ] **docs/architecture/CURRENT_ARCHITECTURE.md** & **changelog**: Document `video_runs` wall-clock columns (`started_at`, `base_epoch`, `epoch_source`) and epoch resolution order, plus record milestone via `diagnose.py changelog add`.
- [ ] **Verifier (Milestone 3)**:
  - [ ] `diagnose.py probe run sightings_provenance_probe`
  - [ ] `diagnose.py surface --verify --strict`
  - [ ] Full suite: `MPLBACKEND=Agg python -m unittest discover tests`
  - [ ] Fast Mini-CI: `python scripts/mini_ci.py --fast`
