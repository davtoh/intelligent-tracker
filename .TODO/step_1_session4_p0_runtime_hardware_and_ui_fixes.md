# Step 1: P0/P1 Runtime Crashes, DVR/Auth Concurrency, Hardware Recovery & Studio/Videos Fixes

> **Parent Master Roadmap**: `.TODO/session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap.md` (`--parent session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap --milestone 1`)
> **Architecture Blueprint**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 04, 05, 06, 15, 21, 23, 24`), `docs/architecture/CURRENT_ARCHITECTURE.md` (§12)
> **Goal**: Eliminate Session 4 P0/P1 backend crashes and concurrency hazards (`TRC-021`, `ADM-01`, `DVR-01`, `OBS-106`), unblock non-blocking `"real"` camera save/recovery and live test previews (`OBS-097`–`099`, `105`, `TRC-019`, `TRC-020`), and resolve Studio/Live/Videos UI regressions (`OBS-107`, `110`, `113`–`114`, `117`, `120`, `123`–`124`).

---

## Public Surface, Modularity Budgets & Contracts

### 1. Modularity Budget Guardrails
- Enforce `<= 350L` soft (`< 500L` hard), `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`, zero CSS `!important`.
- **Near-Ceiling Files (DO NOT EXPAND — extract helpers to sibling modules)**:
  - `dashboard/services/stream_recording.py` (`349L`) — delegate any DVR release/lock extraction to a focused helper module (`dashboard/services/recording_dvr_bridge.py` or `intelligent_tracker/video/dvr_ring.py`).
  - `dashboard/static/studio.js` (`349L`) — extract channel-guard/mode-reset helpers into `studio_overlays.js` / `studio_canvas.js` / `studio_media.js`.
  - `dashboard/static/js/gallery_timeline.js` (`348L`) and `intelligent_tracker/repositories/analytics_repo.py` (`348L`) — leave untouched in Step 1.

### 2. Scenario Combinations Matrix
| Scenario | Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Ground-Truth Serialization (`TRC-021`)** | `GET /api/entities/{id}/ground-truth` when entity has negative exemplars | Negative exemplars serialize metadata (`id`, `label`, `crop_path`, `source`, `notes`, `dim`, `created_at`) without raw `np.ndarray`; HTTP 200 | `tests/test_step1_session4_backend_and_dvr.py` |
| **Live DVR Admin Config Update (`ADM-01`)** | `PUT /api/admin/config` with active `RollingDvrWriter` session | Updates writer limit safely (e.g. `dataclasses.replace` or dedicated mutable/atomic runtime cap) without `FrozenInstanceError` | `tests/test_step1_session4_backend_and_dvr.py` |
| **DVR & Auth Hygiene (`DVR-01`)** | Concurrent DVR writes/stop, `RbacAuthMiddleware` requests, `wipe_custom_data(["dvr"])`, malformed session `exp` | FFmpeg stderr drained, `remux_hls_to_mp4()` outside lock, cached YAML settings invalidated on write, active DVR wipe blocked (`409`), bad `exp` returns `None` | `tests/test_step1_session4_backend_and_dvr.py` |
| **Existing Entity ROI Avatar (`OBS-106`)** | Commit ROI via `POST /api/tag/commit` on existing entity `"Taxi"` | `GET /entities` returns the newest locked anchor `crop_path` as `thumbnail_url` | `tests/test_step1_session4_backend_and_dvr.py` |
| **Unplugged `"real"` Save & Plug-In Recovery (`OBS-097`, `105`, `TRC-019`)** | Update camera `"0"` -> `"real"` unplugged, then attach camera & trigger `/probe`, `/retry`, or re-save `"real"` | `update_camera` offloads blocking probe to worker thread; `/probe` or UI `Retry` restarts stream and clears `NO_PHYSICAL_CAMERA_AVAILABLE`; re-saving `"real"` while errored triggers restart | `tests/test_step1_session4_camera_recovery.py` |
| **Active-Stream Test Preview (`OBS-098`, `099`)** | Click `#btn-test-connection` on active `#live` camera using `?annotated=false` | `_find_active_pool_snapshot()` falls back to `get_latest_frame_jpeg(annotated=False)` so preview shows live frame instead of `"Camera Initializing..."` | `tests/test_step1_session4_camera_recovery.py` |
| **Studio Overlays, Mode, Channel & Canvas HUD (`OBS-107`, `110`, `113`, `120`, `123`)** | Disable Zones/Tripwires, switch channels, place HUD, run `#live` background telemetry | Hidden zones/tripwires neither draw handles nor hit-test; `mode` resets cleanly; `.mp4` files cannot save camera scenarios or leak `#videos`/`SYNTHETIC` bboxes; Studio uses saved `hudPosition`; `#bev-metric-scale` never flickers | `tests/test_step1_session4_studio_and_scrubber.py` + `deep_link_navigation_probe` |
| **`#videos` Live DVR Scrubber, Canvas HUD Label & Title (`OBS-114`, `117`, `124`)** | Open active DVR recording in `#videos`; inspect `#interactive-canvas` & `#scrubber-loaded-title` | `#videos` slider updates as DVR playlist grows; `#interactive-canvas` shows camera title or `"Canvas • LIVE"`; `#scrubber-loaded-title` avoids premature middle truncation when space allows | `tests/test_step1_session4_studio_and_scrubber.py` + `video_studio_contract_probe` |

---

## Milestone 1: Backend P0 Crashes, DVR/Auth Concurrency & Gallery Avatar *(Active)*

- [ ] **dashboard/services/review_gallery_coupling.py**: Add a `_serialize_negative_exemplar` helper strip-converting `embedding` (`np.ndarray`) to `dim: int` in `get_entity_ground_truth_summary` so `GET /api/entities/{id}/ground-truth` never raises `ValueError` in FastAPI `jsonable_encoder` (`TRC-021`).
- [ ] **dashboard/services/admin_config_service.py**: Fix `_propagate_live_dvr()` (`ADM-01`) to update `RollingDvrWriter` via a clean public `DvrService` / `RollingDvrWriter.update_max_storage_mb()` method instead of mutating frozen `DvrRingConfig` attributes; guard `get_admin_config_service()` with a lock, cache parsed YAML settings with mtime/write invalidation so `RbacAuthMiddleware` avoids per-request disk reads, and reject `wipe_custom_data(["dvr"])` when active DVR sessions exist (`DVR-01`).
- [ ] **intelligent_tracker/video/dvr_ring.py**: Drain FFmpeg `stderr` in a lightweight daemon reader thread (preventing 64KB pipe deadlock), move `remux_hls_to_mp4()` outside `self._lock` in `release()`, and expose thread-safe `update_max_storage_mb(mb)` (`DVR-01`).
- [ ] **dashboard/services/recording_dvr_bridge.py**: Extract or coordinate writer `release()` outside `StreamRecordingController._lock` (keeping `dashboard/services/stream_recording.py` strictly `<= 349L`) so DVR finalization never blocks `status()` / `is_recording` callers (`DVR-01`).
- [ ] **dashboard/services/auth_service.py**: Move `float(payload["exp"])` inside the `try...except` block of `verify_session_token` so malformed payloads fail closed to `None` (`DVR-01`).
- [ ] **dashboard/routers/dvr.py**: Remove unused `from pathlib import Path` import (`DVR-01`).
- [ ] **dashboard/routers/analytics.py**: Update `_resolve_entity_thumbnail_url()` to prefer the **newest** `is_anchor=1` signature (descending `id` among anchors) so ROI submissions for existing entities update `GET /entities` `thumbnail_url` immediately (`OBS-106`).
- [ ] **tests/test_step1_session4_backend_and_dvr.py**: Add isolated unit/API tests covering `/api/entities/{id}/ground-truth` with numpy negative exemplars (`TRC-021`), live DVR `PUT /api/admin/config` (`ADM-01`), `verify_session_token` malformed `exp` + active DVR wipe guard (`DVR-01`), and existing-entity ROI avatar precedence (`OBS-106`).
- [ ] **Verifier (Milestone 1)**:
  - [ ] `diagnose.py audit --path dashboard/services/review_gallery_coupling.py dashboard/services/admin_config_service.py intelligent_tracker/video/dvr_ring.py dashboard/services/recording_dvr_bridge.py dashboard/services/stream_recording.py dashboard/services/auth_service.py dashboard/routers/dvr.py dashboard/routers/analytics.py --max-lines 350 --max-fn-lines 40`
  - [ ] `diagnose.py tests tests/test_step1_session4_backend_and_dvr.py`
  - [ ] `diagnose.py surface --verify --strict`

---

## Milestone 2: Hardware `"real"` Non-Blocking Save, Recovery & Active-Stream Test Preview *(Deferred to Next Turn / Milestone)*

- [ ] **Scope**:
  - [ ] Offload `pool.update_camera()` / hardware probing in `dashboard/routers/cameras.py` (`update_camera`) via `asyncio.to_thread` so unplugged `"real"` probing never stalls the FastAPI event loop (`OBS-105`).
  - [ ] Fix `CameraConfigStore.update_entry()` (`dashboard/services/camera_config_store.py`) and `dashboard/camera_pool.py` so re-saving an errored/offline camera triggers `restart_stream()` even when `source` text (`"real"`) is unchanged (`OBS-097`).
  - [ ] Wire `POST /api/cameras/{camera_id}/probe` (`dashboard/routers/camera_diagnostics.py`) or a UI `"Retry Connection"` action in `dashboard/static/js/camera_diagnostics_ui.js` to `POST /api/cameras/{camera_id}/retry`, and allow `/release` on `"real"` auto-resolved channels so plugging in a camera recovers `#live` without a server restart (`OBS-097`, `TRC-019`, `TRC-020`).
  - [ ] Fix `_find_active_pool_snapshot()` (`dashboard/services/camera_diagnostics.py`) and `StreamWorker` (`dashboard/services/stream_worker.py`) to fall back to `get_latest_frame_jpeg(annotated=False)` when `#live` only has `?annotated=false` subscribers (`OBS-098`, `OBS-099`).
  - [ ] Record accurate `"NO_PHYSICAL_CAMERA_AVAILABLE"` messaging in `dashboard/services/camera_source_bootstrap.py:_record_probe_error()` (`OBS-097`).
- [ ] **Target Files**: `dashboard/routers/cameras.py`, `dashboard/routers/camera_diagnostics.py`, `dashboard/services/camera_diagnostics.py`, `dashboard/services/camera_config_store.py`, `dashboard/services/camera_source_bootstrap.py`, `dashboard/services/stream_worker.py`, `dashboard/static/js/camera_diagnostics_ui.js`, `tests/test_step1_session4_camera_recovery.py`.

---

## Milestone 3: Studio Isolation, BEV Badge Stability, Live HUD & `#videos` Live-DVR Scrubber *(Deferred to Next Turn / Milestone)*

- [ ] **Scope**:
  - [ ] Guard `StudioShapeEditor.drawSelection` and `hitTest` (`dashboard/static/js/studio_shape_editor.js`) against disabled `overlayVisibility.zones` / `tripwires`, and reset `studioState.mode` to `'idle'` on channel switches, HUD placement completion, and saves (`OBS-107`).
  - [ ] Separate recorded `.mp4` files from camera scenario editing in `dashboard/static/studio.js` / `studio_overlays.js` / `dashboard/routers/scenarios.py` (never saving camera zones/tripwires onto `.mp4` filenames, `OBS-110`), and isolate `resolveStudioTracks()` + pass explicit `bboxes: false` when Studio feature pills omit `bboxes` so `#videos` / `SYNTHETIC` boxes never leak onto `#studio-drawing-canvas` (`OBS-113`).
  - [ ] Pass `hudPosition`, `cameraId`, `cameraName`, and `telemetry` from `studio_canvas.js` and `interactive_canvas.js` into `UnifiedCanvasOverlay.renderScene()` (`OBS-120`), and simplify `CanvasHudOverlay` fallback title from `'Live Canvas'` to `'Canvas'` (`OBS-117`).
  - [ ] Pass `{ skipBadge: true }` in `StudioOverlays.syncLiveBevPip` (`dashboard/static/js/studio_overlays.js`) and guard `WorldTacticalMinimapView` fallback so `#bev-metric-scale` never vibrates (`OBS-123`).
  - [ ] Wire `onPlaylistUpdate` in `dvr_library_bridge.js`, update `mediaSource.duration` in `dvr_mse_player.js`, accept `NaN`/`Infinity` fallback duration in `scrubber_playback_state.js`, and subscribe `durationchange`/`progress` in `scrubber_timeline_slider.js` so `#videos` scrubber updates live during active recordings (`OBS-114`).
  - [ ] Check actual element overflow (`scrollWidth > clientWidth`) before middle-truncating `#scrubber-loaded-title` in `scrubber_library_bridge.js` / `text_truncation_manager.js` (`OBS-124`).
- [ ] **Target Files**: `dashboard/static/js/studio_shape_editor.js`, `dashboard/static/js/studio_canvas.js`, `dashboard/static/js/studio_overlays.js`, `dashboard/static/studio.js` (keep `<= 349L`), `dashboard/static/js/interactive_canvas.js`, `dashboard/static/js/canvas_hud_overlay.js`, `dashboard/static/js/dvr_library_bridge.js`, `dashboard/static/js/dvr_mse_player.js`, `dashboard/static/js/scrubber_playback_state.js`, `dashboard/static/js/scrubber_timeline_slider.js`, `dashboard/static/js/scrubber_library_bridge.js`, `dashboard/static/js/text_truncation_manager.js`, `dashboard/routers/scenarios.py`, `tests/test_step1_session4_studio_and_scrubber.py`.
