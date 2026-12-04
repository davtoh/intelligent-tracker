# Session 5 Concurrency, RBAC, DVR Layouts & Multi-HUB UX Master Roadmap

> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 01–25`, Layers 1–5) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§13, branch `feature/debug-session-4-applications`, `HEAD` `b9df87c`).
> **Audit Scope**: `13` verified post-Session 4 integration/concurrency/RBAC/frontend bugs (`AUD-01`–`AUD-13`), residual `OBS-097`–`099`/`105`, `TRC-019`–`023`, and `13` open product `idea` observations (`OBS-100`, `104`, `108`, `115`–`116`, `118`–`119`, `121`–`122`, `128`–`130`, `133`).
> **Execution Rule**: Execute one Step at a time via child plans registered with `plan_engine.py` (`--parent session5_concurrency_rbac_dvr_layouts_and_hub_ux_master_roadmap --milestone <N>`). Only Step 1 is expanded into a child plan upfront; Steps 2–4 remain *Deferred to Next Turn / Milestone* until Step 1 passes its Review Gate. Every Step enforces modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`).
> **Related Plan (`system-diagnostics`)**: `Related plan: session5_static_di_css_and_contract_guards_plan` (Strict 1-Repo-Per-Plan: static router DI, `[hidden]` CSS/JS, and DOM/global guards live under the skills repository).

---

## Step 1: P0/P1 Runtime, DVR Concurrency, RBAC/DI, Frontend Regressions & Non-Blocking Hardware Watcher (Active)
- [ ] **Child Plan**: `.TODO/step_1_session5_p0_p1_bugs_rbac_and_hardware_watcher.md` (`--parent session5_concurrency_rbac_dvr_layouts_and_hub_ux_master_roadmap --milestone 1`).
- [ ] **Goal**: Fix `GET /entities/{id}` `np.ndarray` HTTP 500 (`AUD-01`), DVR lock/disk/remux concurrency (`AUD-02`, `AUD-04`, `AUD-05`, `AUD-12`), `live_capture` 6x–30x sighting/alert inflation (`AUD-03`), full non-`/api/` & WS `toggle_heatmap` RBAC (`AUD-06`), router DI bypasses (`AUD-07`), residual `OBS-097`–`099`/`105`/`TRC-019` recovery & async camera routes (`AUD-08`), `#live-stream-img[hidden]` DVR flex clipping (`AUD-09`), `getPairedH264()` object contract (`AUD-10`), `7` `scan` defects + DOM micro-bugs (`AUD-11`), `350L` budget trims (`_event_formatters.py`, `video_jobs.py`), and non-blocking OS-moniker `hardware_watcher.py` (`OBS-133`).
- [ ] **Verifier**:
  - [ ] `diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40` (zero regressions on touched files; `_event_formatters.py` & `video_jobs.py` under `350L`)
  - [ ] `diagnose.py tests tests/test_step1_session5_dvr_and_serialization.py tests/test_step1_session5_rbac_di_and_watcher.py tests/test_step1_session5_frontend_contracts.py`
  - [ ] `diagnose.py probe run dvr_concurrency_and_rbac_probe`
  - [ ] `diagnose.py probe run spa_nine_tab_cdp_probe`
  - [ ] `diagnose.py scan --path intelligent_tracker dashboard scripts` (`0` active tactical defects)
  - [ ] `diagnose.py surface --verify --strict`
  - [ ] `MPLBACKEND=Agg python -m unittest discover tests` + `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`
- [ ] **Review Gate**: Fresh reviewer verifies diff, zero expansion of near-cap files (`cameras.py` `348L`, `studio.js` `349L`, `scrubber_library_bridge.js` `349L`, `app.js` `339L`, `live_player.js` `339L`, `video_library.js` `471L`, `studio_overlays.js` `246L`), and all tests/probes before marking Step 1 complete and resolving `OBS-097`/`098`/`099`/`105` & `OBS-133`.

---

## Step 2: Live DVR PiP/Split/Fullscreen Layouts, Recording HUD, Pause/Studio Jump & Quick UX *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Live DVR Layout Switcher (`OBS-115`, `OBS-116`, `OBS-118`)**: Create `dashboard/static/js/live_dvr_layout.js` + extend `dashboard/static/css/live_dvr.css` to default DVR timeshift to **PiP** (DVR main + toggleable Live corner preview) with a compact mode switcher (`Single` | `PiP` | `Side-by-Side`, working cleanly inside `#live-video-card` Fullscreen) and a `"Canvas • RECORDING"` HUD on `#live-dvr-video` when side-by-side (auto-hidden in small PiP).
  - [ ] **DVR Scrubber Controls (`OBS-130`)**: Add `#btn-live-dvr-pause` and `#btn-live-dvr-open-studio` (`CameraRecording.openInVideoStudio(dvr.filename)`) to `#live-dvr-scrubber-bar` (`dashboard/static/partials/tabs/live.html`, `live_dvr_scrubber.js`).
  - [ ] **Studio & Live Quick UX (`OBS-108`, `OBS-104`)**: Click active draw tool button again or press `ESC` (outside modals) to cancel Studio drawing mode (`studio_shape_editor.js` / helper); add quick-edit camera pencil action inside `#video-stream-title` truncation popover (`text_truncation_manager.js` / `live_title_quick_edit.js` calling `CameraManager.editCamera()`).
- [ ] **Verifier**: `diagnose.py tests tests/test_step2_session5_live_dvr_layouts.py` + `diagnose.py probe run spa_nine_tab_cdp_probe` + `diagnose.py surface --verify --strict`.

---

## Step 3: Video Library Metadata Enrichment, Filters/Grouping/Sort & Event Marker Timeline *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Library Metadata, Filters, Grouping & Sort (`OBS-128`)**: Enrich `GET /api/videos` (`dashboard/routers/videos.py` + new `dashboard/services/video_library_metadata.py`) with `camera_id`, `source_type` (`live_capture` vs `uploaded`), `transcode_root`, and `has_analytics`; add compact filter/group/sort controls in `dashboard/static/partials/tabs/videos.html` + new `dashboard/static/js/video_library_filters.js` (leaving `video_library.js` `471L` & `scrubber_library_bridge.js` `349L` unexpanded).
  - [ ] **Layer-Filtered Event Marker Timeline (`OBS-129`)**: Create `dashboard/static/js/scrubber_timeline_markers.js` (and optional combined run timeline helper) subscribing to `OverlayLayers` & `ScrubberOverlay.getFeatureVisibility()` to render layer-colored detection/crossing/alarm markers along `#scrubber-timeline-slider` with floating `.scrubber-marker-popover` hover bubbles (`WallClock` local time, entity/class, confidence) and 1-click seek.
- [ ] **Verifier**: `diagnose.py tests tests/test_step3_session5_library_and_markers.py` + `diagnose.py probe run video_studio_contract_probe` + `diagnose.py surface --verify --strict`.

---

## Step 4: Multi-HUB/Custom HUB Registry, Draggable `#live` Overlays, Scoped Process Monitor & CLI Auth Parity *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Generalized Multi-HUB Registry & Draggable Overlays (`OBS-119`, `OBS-121`, `OBS-122`)**: Generalize `hud_position` into backward-compatible `hubs` (`canvas_hub`, `bev_hub`, `preview_hub`, `custom_*`) with per-HUB layer visibility toggles (`dashboard/schemas.py`, `dashboard/services/stream_media.py`, new `dashboard/static/js/hud_hub_manager.js`), update `#btn-studio-place-hud` -> `"Canvas HUB"` + `"BEV HUB"` / `"Preview HUB"` / `"+ Custom HUB"`, and add a `#live` `"Reposition HUDs"` toggle so dragging BEV PiP / Preview PiP / Canvas HUD never collides with `RoiDrawTagger` and syncs immediately to `#studio`.
  - [ ] **Header Process Monitor Drawer/Modal (`OBS-100`)**: Add `dashboard/services/process_monitor_service.py` + `dashboard/routers/processes.py` + header-accessible Process Monitor Drawer/Modal (`partials/modals/process_monitor_modal.html`, `js/process_monitor.js`), surfacing transcodes (`pid`, `last_progress_at`), batch jobs, DVR rings, and live AI scheduler tiers. Tag `VideoJob.created_by = auth.subject` and allow `Role.VIEW` to spawn/cancel/view only their own user jobs while `Role.ADMIN` sees/manages all core + user processes.
  - [ ] **CLI Auth & Layer Parity (`AUD-13`)**: Add cookie/CSRF/bearer token auth flags (`--token`, `--password`, `IT_AUTH_TOKEN`) to `intelligent_tracker/cli/ctl.py`, `ctl_world.py`, `ctl_record.py`, and `ask.py`, plus `--no-layers` on `ctl record start`.
- [ ] **Verifier**: `diagnose.py tests tests/test_step4_session5_hubs_and_processes.py` + `diagnose.py probe run spa_nine_tab_cdp_probe` + `diagnose.py surface --verify --strict` + `python scripts/mini_ci.py --fast`.

---

## Scenario Combinations Matrix (Master Level)

| Scenario | Trigger | Expected Outcome | Target Step |
| :--- | :--- | :--- | :--- |
| **Entity Signature JSON Safety (`AUD-01`)** | `GET /entities/{id}` with `np.ndarray` embeddings | Returns HTTP 200 JSON metadata/dim without `ValueError` | Step 1 (M1) |
| **DVR Lock, Telemetry & Remux (`AUD-02, 04, 05`)** | Auto-finalize `write_frame()`, per-frame telemetry, failed remux | Locks stay free during FFmpeg spawn/remux, zero per-frame disk `glob`, failed remux writes no orphan `video_runs` row | Step 1 (M1) |
| **`live_capture` Sighting Dedup (`AUD-03`)** | Record multiple capture frames per async AI step | `total_sightings` & `alerts` match unique `inference_frame_seq` steps | Step 1 (M1) |
| **Full RBAC & Router DI (`AUD-06, 07, 12`)** | `VIEW` / unauth calls on `/stream/*`, `/videos/*`, `/entities`, WS `toggle_heatmap`, `/api/system/debug/summary` | Enforced fail-closed HTTP `401`/`403` and WS rejection; `dvr.py` & `video_jobs.py` honor `dependency_overrides` | Step 1 (M2) |
| **Hardware Auto-Watcher & Recovery (`OBS-097..105, 133`)** | Plug in physical USB camera while `NO_PHYSICAL_CAMERA_AVAILABLE` | `hardware_watcher.py` detects moniker change & recovers `#live` without restart; UI retry & save feedback work | Step 1 (M2/M3) |
| **DVR Single-View & PiP/Split/Studio Jump (`AUD-09`, `OBS-115..118, 130`)** | Scrub `#live-dvr-scrubber-bar` in normal & Fullscreen | `#live-stream-img[hidden]` hides cleanly in Single; PiP default switches to Split/Single; Pause & `"View in Studio"` work | Steps 1 & 2 |
| **Library Grouping & Marker Timeline (`OBS-128, 129`)** | Filter `#videos` by live/camera/date; hover timeline markers | Grouped/filtered recordings; layer-filtered hover bubbles jump to exact offsets | Step 3 |
| **Multi-HUB Drag & Scoped Process Monitor (`OBS-119..122, 100`)** | Reposition HUDs on `#live`; open Process Monitor as `ADMIN` vs `VIEW` | HUD positions & per-HUB layers sync `#live` <-> `#studio`; `VIEW` sees/cancels only own jobs, `ADMIN` sees all | Step 4 |
