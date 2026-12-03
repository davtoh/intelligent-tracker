# Session 4 Runtime Hardening, Studio/DVR Parity & Timestamps Master Roadmap

> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 01–24`, Layers 1–5) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§12, branch `feature/debug-session-4-applications`, `HEAD` `01a1e57`).
> **Audit Scope**: `37` open Debug HUD observations (`OBS-097`–`133`), `5` new trace issues (`TRC-019`–`023`), and `2` runtime/concurrency findings (`ADM-01`, `DVR-01`).
> **Execution Rule**: Execute one Step at a time via child plans registered with `plan_engine.py` (`--parent session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap --milestone <N>`). Only Step 1 is expanded into a child plan upfront; Steps 2–3 remain *Deferred to Next Turn / Milestone* until Step 1 passes its Review Gate. Every Step enforces modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`).
> **Separated Skills Plan**: The `8` DevTools HUD items (`OBS-101`–`103`, `109`, `111`–`112`, `131`–`132`) target `system-diagnostics` and live in `Related plan: debug_hud_session4_usability_backlog`.

---

## Step 1: P0/P1 Runtime Crashes, DVR/Auth Concurrency, Hardware Recovery & Studio/Videos Regressions *(Active)*
- [ ] **Child Plan**: `.TODO/step_1_session4_p0_runtime_hardware_and_ui_fixes.md` (`--parent session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap --milestone 1`).
- [ ] **Goal**: Fix backend P0 crashes (`TRC-021` `ndarray` in `/api/entities/{id}/ground-truth`, `ADM-01` `FrozenInstanceError` on `DvrRingConfig` live update), DVR/auth concurrency hygiene (`DVR-01`), existing-entity ROI avatar refresh (`OBS-106`), non-blocking `"real"` camera save/recovery & active-stream test preview (`OBS-097`–`099`, `105`, `TRC-019`, `TRC-020`), and Studio/Live/Videos UI regressions (`OBS-107`, `110`, `113`–`114`, `117`, `120`, `123`–`124`).
- [ ] **Verifier**:
  - [ ] `diagnose.py audit --path dashboard/services/review_gallery_coupling.py dashboard/services/admin_config_service.py intelligent_tracker/video/dvr_ring.py dashboard/services/stream_recording.py dashboard/services/auth_service.py dashboard/routers/dvr.py dashboard/routers/analytics.py --max-lines 350 --max-fn-lines 40`
  - [ ] `diagnose.py tests tests/test_step1_session4_backend_and_dvr.py tests/test_step1_session4_camera_recovery.py tests/test_step1_session4_studio_and_scrubber.py`
  - [ ] `diagnose.py probe run deep_link_navigation_probe`
  - [ ] `diagnose.py probe run video_studio_contract_probe`
  - [ ] `diagnose.py probe run spa_nine_tab_cdp_probe`
  - [ ] `diagnose.py surface --verify --strict`
- [ ] **Review Gate**: Fresh reviewer inspects diff, modularity budgets (zero expansion of near-ceiling `studio.js` `349L`, `stream_recording.py` `349L`, `analytics_repo.py` `348L`, `gallery_timeline.js` `348L`), and all tests/probes before marking Step 1 complete and planning Step 2.

---

## Step 2: Real-Time Wall-Clock Timestamps Ground Truth *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**: Make real-world wall-clock timestamps the consistent ground truth across recordings, HUDs, tables, and scrubbers (`OBS-127`). Persist recording `started_at` / `base_epoch` on `video_runs` (both `batch` and `live_capture`), display local wall-clock time on `#live` HUD (`CanvasHudOverlay` & telemetry pill), `#live-dvr-time-label` (from `dvr.started_at`), `#videos` scrubber/library/report cards, and normalize `#timeline` UTC DB strings to browser local time consistently with `#alerts` and `#journey`.
- [ ] **Target Scope**: `intelligent_tracker/repositories/video_schema.py`, `intelligent_tracker/repositories/video_run_helpers.py`, `intelligent_tracker/batch_reporting.py`, `dashboard/services/stream_recording.py`, `dashboard/routers/videos.py`, `dashboard/static/js/canvas_hud_overlay.js`, `dashboard/static/js/live_dvr_scrubber.js`, `dashboard/static/js/scrubber_playback_state.js`, `dashboard/static/js/gallery_timeline.js`, `dashboard/static/js/video_library.js`.
- [ ] **Verifier**: `diagnose.py tests tests/test_step2_session4_timestamps.py` + `diagnose.py probe run sightings_provenance_probe` + `diagnose.py surface --verify --strict`.

---

## Step 3: BEV Minimap Trails & Decoupled Canvas-Layer Recording Metadata *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - **BEV Trails (`OBS-125`)**: Maintain bounded per-track trajectory points in `#live` BEV PiP (`bev_minimap.js` / telemetry history) matching `#studio` `#bev-minimap-canvas`, and add a `Trails` toggle to `OverlayControlBar` / `UnifiedCanvasOverlay` / `#videos` `OverlayLayerToolbar`.
  - **Decoupled Burned vs. Canvas-Layer Recording (`OBS-126`)**: Decouple `#rec-annotated-toggle` (burned frames) from canvas-layer metadata capture (`frame_detections`, `zones`, `tripwires`, `entities`, `alerts`) so operators can record clean unburned video while retaining full interactive `#videos` Occurrence Indexing Reports & overlay layers (or burned-only, or both).
- [ ] **Target Scope**: `dashboard/static/js/bev_minimap.js`, `dashboard/static/js/overlay_control_bar.js`, `dashboard/static/js/unified_canvas_overlay.js`, `dashboard/static/js/overlay_layer_toolbar.js`, `dashboard/services/stream_telemetry.py`, `dashboard/services/stream_recording.py`, `dashboard/services/stream_worker.py`, `dashboard/static/js/camera_recording.js`, `dashboard/templates/partials/camera_recording_bar.html`.
- [ ] **Verifier**: `diagnose.py tests tests/test_step3_session4_trails_and_layers.py` + `diagnose.py probe run reversible_review_and_minimap_probe` + `diagnose.py probe run video_studio_contract_probe` + `diagnose.py surface --verify --strict`.

---

## Deferred Product Backlog (Not Yet Scheduled)

| ID | Kind | Page | Summary |
| :--- | :--- | :--- | :--- |
| `OBS-100` | idea | `/#videos` | Dedicated Processes Monitor view (transcoding, batch jobs, live AI pipelines; ADMIN all vs VIEW own). |
| `OBS-104` | idea | `/#live` | Quick pencil edit button inside `#video-stream-title` truncation popover (parity with `#diag-btn-edit-manager`). |
| `OBS-108` | idea | `/#studio` | Click active `#btn-mode-draw-zone` / draw tool again or press `ESC` to cancel drawing. |
| `OBS-115` | idea | `/#live` | Prevent cut side-by-side DVR/live canvases; render inactive stream as toggleable PiP preview with overlay toggle. |
| `OBS-116` | idea | `/#live` | Support side-by-side / PiP preview mode in Fullscreen with mode switcher dropdown. |
| `OBS-118` | idea | `/#live` | Add `"Canvas • RECORDING"` HUD on `#live-dvr-video` when side-by-side (auto-hidden in small PiP). |
| `OBS-119` | idea | `/#live` | Drag-to-reposition BEV minimap, preview PiP, and Canvas HUD directly on `#live` and sync with `#studio`. |
| `OBS-121` | idea | `/#studio` | Rename `#btn-studio-place-hud` to `"Canvas HUB"` and add `"BEV HUB"`, `"Preview HUB"`, and `"Custom HUB"` config. |
| `OBS-122` | idea | `/#studio` | Add per-HUB layer visibility toggles (`Canvas HUB`, `BEV HUB`, `Preview HUB`, custom HUBs). |
| `OBS-128` | idea | `/#videos` | Library filters/grouping/sorting (live vs imported, camera source, transcode root, date/time). |
| `OBS-129` | idea | `/#videos` | Interactive Event Marker Timeline along `#scrubber-timeline-slider` with hover detection bubbles filtered by Layers. |
| `OBS-130` | idea | `/#live` | Add `"Pause"` and `"View in Studio"` buttons directly in `#live-dvr-scrubber-bar` while recording. |
| `OBS-133` | idea | `/#live` | Non-blocking hardware watcher to auto-clear `NO_PHYSICAL_CAMERA_AVAILABLE` when physical camera attaches. |

---

## Scenario Combinations Matrix (Master Level)

| Scenario | Trigger | Expected Outcome | Target Step |
| :--- | :--- | :--- | :--- |
| **Ground-Truth Summary (`TRC-021`)** | `GET /api/entities/{id}/ground-truth` with negative exemplars | Returns JSON-safe negative summaries without `ndarray` `ValueError` (HTTP 200) | Step 1 (M1) |
| **Live DVR Admin Config Update (`ADM-01`)** | `PUT /api/admin/config` while DVR recording is active | Updates runtime config safely without `FrozenInstanceError` | Step 1 (M1) |
| **Existing Entity ROI Avatar (`OBS-106`)** | Submit ROI in `#modal-tag-submit` for existing entity | `GET /entities` returns latest anchor crop as `thumbnail_url` | Step 1 (M1) |
| **Hardware `"real"` Save & Recovery (`OBS-097`–`099`, `105`)** | Update source `"0"` -> `"real"` unplugged, then plug camera in | `update_camera` stays responsive (`to_thread`), `/probe` or `/retry` recovers `#live`, active stream test shows live snapshot | Step 1 (M2) |
| **Studio Isolation, BEV & `#videos` DVR Scrubber (`OBS-107`, `110`, `113`–`114`, `117`, `120`, `123`–`124`)** | Toggle Studio overlays, switch channels, open live DVR in `#videos` | Hidden handles locked, `.mp4` separated from camera scenarios, no leaked bboxes, `#videos` scrubber tracks live DVR duration, stable `#bev-metric-scale` | Step 1 (M3) |
| **Wall-Clock Timestamps (`OBS-127`)** | View live DVR, `#videos` playback, and `#timeline` | Local real-world timestamps shown consistently across HUDs, scrubbers, and tables | Step 2 |
| **Live BEV Trails & Decoupled Metadata (`OBS-125`, `126`)** | Record with Burned HUD off & Canvas Layers on | Clean video recorded + full `#videos` Occurrence Indexing Report & BEV trails toggle | Step 3 |
