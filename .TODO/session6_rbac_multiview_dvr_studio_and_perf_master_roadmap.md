# Session 6 RBAC, Multiview, Wall-Clock DVR, Studio Split & Performance Master Roadmap

> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 01–26`, Layers 1–5) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§14, branch `feature/debug-session-6-applications`, `HEAD` `eeecbbb`).
> **Audit Scope**: `20` triaged observation findings (`OBS-134`–`139`, `OBS-142`–`144`, `OBS-146`–`147`, `OBS-149`, `OBS-152`–`159`), `9` extra runtime/concurrency/API defects (`AUD-14`–`22`, `TRC-024`–`031`), and `9` open ideas (`7` product: `OBS-140`, `OBS-141`, `OBS-145`, `OBS-148`, `OBS-150`, `OBS-161`, `OBS-162`; `2` DevTools HUD: `OBS-151`, `OBS-160`).
> **Execution Rule**: Execute one Step at a time via child plans registered with `plan_engine.py` (`--parent session6_rbac_multiview_dvr_studio_and_perf_master_roadmap --milestone <N>`). Only Step 1 is expanded into a child plan upfront; Steps 2–4 remain *Deferred to Next Turn / Milestone* until Step 1 passes its Review Gate. Every Step enforces modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`).
> **Related Plan (`system-diagnostics`)**: `Related plan: debug_hud_session6_backlog` (Strict 1-Repo-Per-Plan: `OBS-151`, `OBS-153`, `OBS-154`, `OBS-160` live under the skills repository).

---

## Step 1: RBAC Step-Down, Multiview Stability, Wall-Clock DVR, Active-DVR `#videos` & Concurrency Hardening
- [ ] **Child Plan**: `.TODO/step_1_session6_rbac_multiview_dvr_and_concurrency.md` (`--parent session6_rbac_multiview_dvr_studio_and_perf_master_roadmap --milestone 1`).
- [ ] **Goal**: Enforce signed `VIEW` step-down cookies on logout in `superuser`/`--debug` mode, full `VIEW` DOM control locks, and `/ws/multiview` auth (`OBS-152`); fix slow-client multiview stalls, tier-switch `_last_sent_seq` resets, stream-restart grace recovery, `ai_active` tile badges, and `#btn-record-start` grid sync (`OBS-143`, `OBS-144`); pace CFR rawvideo DVR against wall clock (`OBS-146`); release `VideoSource._cap`, SQLite, and FFmpeg `stdin.write`/disk sync out of locks, fix stale `mono_ts`, RTSP read spin, duplicate probe traces, and camera `overlays` persistence (`AUD-14`–`22`, `TRC-024`–`031`); fix active-DVR `#videos` live refresh/tab-return (`OBS-156`), filtered `#btn-live-dvr-open-studio`/`video-seek-request` + `is_recording` `/detections` skip (`OBS-155`), and `409 Conflict` + UI disable guards on `/analyze` and `/transcode` (`OBS-147`).
- [ ] **Verifier**:
  - [ ] `diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40` (zero regressions on near-cap files: `capture_worker.py` `349L`, `multiview/session.py` `349L`, `scrubber_library_bridge.js` `347L`, `scrubber_overlay.js` `344L`, `camera_diagnostics.py` `343L`, `camera_grid.js` `342L`, `dvr_ring.py` `339L`, `video_scrubber.js` `339L`, `async_inference_worker.py` `336L`, `video_library.js` `471L`)
  - [ ] `diagnose.py tests tests/test_step1_session6_rbac_recording_and_locks.py tests/test_step1_session6_multiview_and_dvr_ui.py`
  - [ ] `diagnose.py probe run dvr_concurrency_and_rbac_probe`
  - [ ] `diagnose.py probe run multiview_churn_and_recording_probe`
  - [ ] `diagnose.py probe run spa_nine_tab_cdp_probe`
  - [ ] `diagnose.py scan --path intelligent_tracker dashboard scripts` (`0` active tactical defects)
  - [ ] `diagnose.py surface --verify --strict`
  - [ ] `MPLBACKEND=Agg python -m unittest discover tests` + `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`
- [ ] **Review Gate**: Fresh reviewer verifies diff, zero expansion of near-cap files, all tests/probes passing, and resolves `OBS-143`, `OBS-144`, `OBS-146`, `OBS-147`, `OBS-152`, `OBS-155`, `OBS-156` before marking Step 1 complete.

---

## Step 2: Live/Studio HUDs, BEV Telemetry & Tripwires, Process Monitor UI/CPU & CSS Containment *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Live DVR Swap Clamp & Reposition Coordinate Parity (`OBS-157`, `OBS-158`, `OBS-159`)**: Clamp PiP edge coordinates against `#video-wrapper` bounds, add `grid-template-rows: minmax(0, 1fr)` on split layout, exit DVR timeshift cleanly when switching `1x1 -> 2x2`, mount `#live-hud-reposition-layer` on the active `#live-stream-pane` `computeContainBox()` rect with layout/resize/fullscreen listeners, and unify CSS-px vs. source-px HUD anchor math across `#live` and `#studio`.
  - [ ] **Studio BEV Live Telemetry & Tripwires (`OBS-136`, `OBS-137`)**: Keep focused camera vision active on `#studio`, wire Studio channel-select WS/telemetry syncing, and project Tripwires in Camera BEV (`bev_minimap.js`) and `/api/topology/world-map` (`world/minimap.py`).
  - [ ] **Studio Persistent Config vs. Live Local Display Overrides (`OBS-138`, `OBS-139`)**: Deduplicate pointer+mouse handlers in `studio_canvas.js`, suppress idle-timer snapback during `StudioHudTool` preview, render `bev_hub`/`preview_hub` placeholders in Studio idle mode, decouple `#live` local overlay checkboxes from `#studio` `hubs.*.visible`, un-hide `bevPip` cleanly, and isolate Studio pills to `#studio-camera-select`.
  - [ ] **Host CPU Metric, Modal Close Chrome & CSS Stacking/Overflow (`OBS-142`, `OBS-134`, `OBS-135`, `OBS-149`)**: Reuse a primed `psutil.Process` instance in `lifecycle.py` for real host CPU %, apply `.modal-close-btn` and flush-right `.pm-header-actions` in `process_monitor_modal.html`, fix `.glass-panel` stacking context for `#journey-suggest-list`, restore `.app-header` row layout on `<=768px`/`<=580px` + prioritize `.header-right` controls, and add `min-width: 0` + ellipsis truncation on `.video-meta-badge`.
- [ ] **Verifier**: `diagnose.py tests tests/test_step2_session6_studio_hud_and_layout.py` + `diagnose.py probe run spa_nine_tab_cdp_probe` + `diagnose.py surface --verify --strict` + resolve `OBS-134`–`139`, `OBS-142`, `OBS-149`, `OBS-157`–`159`.

---

## Step 3: `Full Realtime` Throughput Scaling & Process Monitor Active Controls *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Scaled `Full Realtime` Inference (`OBS-141`)**: Replace fixed `SCHEDULER_MAX_CONCURRENT_INFERENCES = 2` with CPU-core-aware concurrency and raised `full_realtime` `P2` FPS floor (`analytics_scheduler.py`), share ONNX detector/Re-ID sessions with explicit `intra_op_num_threads`/`inter_op_num_threads` tuning (`onnx_detector.py`, `onnx_extractor.py`, `dual.py`), decouple synchronous per-track `DualModel` Re-ID cadence inside `FrameProcessor.step()`, and reduce single-thread `StreamWorker` encode/write bottlenecks.
  - [ ] **Process Monitor Active Controls (`OBS-145`)**: Add stop DVR Ring Buffer actions (reusing `POST /api/cameras/{id}/record/stop` + orphan `DvrService` finalize endpoint) and Live AI Scheduler pause/hibernate/evict controls (`POST /api/system/processing-mode`, `/evict`, `/hibernate_all`) inside `process_monitor.js` gated behind `ADMIN` RBAC and explicit confirmation warning dialogs.
- [ ] **Verifier**: `diagnose.py tests tests/test_step3_session6_perf_and_process_controls.py` + `diagnose.py probe run spa_nine_tab_cdp_probe` + `diagnose.py surface --verify --strict` + resolve `OBS-141`, `OBS-145`.

---

## Step 4: Persistent Studio Config (`Active/Inactive` Zones, HUB Styling) & Video-Scoped Studio/Metadata *(Deferred to Next Turn / Milestone)*
- [ ] **Goal**:
  - [ ] **Active / Inactive Zones & Tripwires (`OBS-162`)**: Add idempotent `active INTEGER DEFAULT 1` column migration on `spatial_zones` and `spatial_tripwires` (`schema_manager.py`), propagate `active` through `ZoneROI`/`Tripwire`, schemas, `spatial_repo.py`, `scenario_edits.py`, `scenario_storage.py`, and gate `zone_stats.py` evaluation (clearing stale occupancy on deactivation) with Studio toggle buttons and dimmed canvas rendering while hiding inactive items from `#live` view filters.
  - [ ] **Studio HUB Drag-Reposition & Styling (`OBS-140`)**: Support direct canvas drag handles and style editing (background color, transparency/opacity, text color palette/picker) on built-in and custom HUBs in `#studio` persisted across restarts via `camera_config_store.py`.
  - [ ] **Video-Scoped Metadata, HUD Timeline & `#studio` Edits (`OBS-148`, `OBS-150`, `OBS-161`)**: Add `video_metadata` SQLite table keyed by `transcode_root` (`video_schema.py`, `repositories/video_metadata_repo.py`), snapshot `overlays.hubs` + sparse `hud_timeline` during `live_capture`, enrich `GET /api/videos` & `video_library_filters.js` with search/group by HUD title/label/tags (`OBS-150`), render/reposition HUDs in `#videos` (`OBS-148`), and add `dashboard/routers/video_scenarios.py` + `dashboard/services/video_scenario_service.py` so `#studio` can author video-scoped zones/tripwires/HUBs displayed in `#videos` while preserving the `OBS-110` live-camera isolation invariant (`OBS-161`).
- [ ] **Verifier**: `diagnose.py tests tests/test_step4_session6_zones_hub_styling_and_video_studio.py` + `diagnose.py probe run video_studio_contract_probe` + `diagnose.py probe run spa_nine_tab_cdp_probe` + `diagnose.py surface --verify --strict` + full regression & Sphinx `-W` + resolve `OBS-140`, `OBS-148`, `OBS-150`, `OBS-161`, `OBS-162`.

---

## Scenario Combinations Matrix (Master Level)

| Scenario | Trigger | Expected Outcome | Target Step |
| :--- | :--- | :--- | :--- |
| **Superuser Logout & `/ws/multiview` RBAC (`OBS-152`)** | Click Sign Out in `--debug` / `superuser` mode; connect `/ws/multiview` unauthenticated with `require_login_for_view=True` | `it_view_stepdown` cookie drops `/api/auth/status` to `VIEW`, `#studio`/camera/entity mutations locked in UI & `403` on API, `/ws/multiview` rejects unauth | Step 1 (M1) |
| **Wall-Clock DVR Recording Speed & Lock Safety (`OBS-146`, `AUD-14`–`18`)** | Record stream with capture drops/slow worker; disconnect RTSP; stop `VideoSource` | `1x` DVR playback matches elapsed wall time within `±10%`; no `_cap`/SQLite/FFmpeg `stdin.write` under locks; RTSP exhaustion stops `read()` | Step 1 (M1) |
| **Multiview Churn, `AI` Toggle & Active-DVR `#videos` (`OBS-143`, `144`, `147`, `155`, `156`)** | Switch `3x3 -> 1x1 -> 4x4 -> 2x2`; toggle video-cam `AI OFF`->`ON`; jump from `#live` DVR to `#videos` with active filters; click Analyze on active DVR | No blank `CONNECTING` tiles or permanent `offline/removed`; `AI ON/OFF` reflects `ai_active`; `#videos` refreshes DVR duration live; Analyze/Transcode return `409` & disable in UI | Step 1 (M2) |
| **DVR Swap Clamp, HUD Contain Parity & Studio BEV/Visibility (`OBS-134`–`139`, `142`, `149`, `157`–`159`)** | Swap DVR PiP/Split/Single; drag HUD handle on 4:3 stream; open `#studio` BEV & toggle HUB pills; inspect Process Monitor & `#journey` suggest | Panes/handles stay inside stream contain-rect; Studio BEV shows live tracks & tripwires; Studio pills don't break `#live` checkboxes; Host CPU > 0% under load & `X` flush-right; zero CSS overlaps | Step 2 |
| **`Full Realtime` Scaling & Process Controls (`OBS-141`, `OBS-145`)** | Enable `Full Realtime` on multi-camera pool; stop DVR or pause AI scheduler in Process Monitor | Higher concurrent throughput & lower lag at idle host CPU; confirmation modal gates DVR stop & scheduler pause/hibernate | Step 3 |
| **Active/Inactive Zones, HUB Styling & Video-Scoped Studio (`OBS-140`, `148`, `150`, `161`, `162`)** | Toggle zone `inactive`; restyle/drag HUB in `#studio`; edit video-scoped scenario & search `#videos` by HUD tag | Inactive zones stop firing/showing in `#live` without deleting history; HUB colors/timeline persist; video-scoped Studio edits appear in `#videos` with zero `scenarios.yaml` pollution | Step 4 |
