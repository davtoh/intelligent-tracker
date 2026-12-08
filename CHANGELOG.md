# Changelog

## [2026-12-08] refactor: Scale Full Realtime throughput and add Process Monitor active controls
- **Type**: refactor
- **Files** (14):
  - `dashboard/routers/dvr.py`
  - `dashboard/services/dvr_service.py`
  - `dashboard/services/process_monitor_service.py`
  - `dashboard/services/recording_dvr_bridge.py`
  - `dashboard/services/stream_worker.py`
  - `dashboard/static/css/process_monitor.css`
  - `dashboard/static/js/auth_view_guards.js`
  - `dashboard/static/js/process_monitor.js`
  - ... (+6 more)

## [2026-12-08] feat: Session 6 Step 2: Live/Studio HUDs, BEV Telemetry & Tripwires, CPU% & CSS Containment
- **Type**: feat
- **Summary**: Fixed DVR PiP bounds clamping, split row containment, 2x2 DVR timeshift exit, contain-box HUD reposition parity, Studio P0 vision/telemetry & tripwire projection, Studio/Live overlay decoupling, primed psutil host CPU%, Process Monitor close/header layout, #journey suggest z-index, mobile header row layout, and .video-meta-badge ellipsis containment (OBS-134..139, OBS-142, OBS-149, OBS-157..159).
- **Files** (36):
  - `.TODO/session6_rbac_multiview_dvr_studio_and_perf_master_roadmap.md`
  - `.TODO/step_2_session6_studio_hud_bev_and_layout.md`
  - `dashboard/services/processing_mode_service.py`
  - `dashboard/static/app.js`
  - `dashboard/static/css/hud_hubs.css`
  - `dashboard/static/css/live_dvr.css`
  - `dashboard/static/css/process_monitor.css`
  - `dashboard/static/css/responsive.css`
  - ... (+28 more)

## [2026-12-08] fixed: Session 6 Step 1: RBAC VIEW step-down, multiview churn stability, wall-clock CFR DVR & active-DVR contracts
- **Type**: fixed
- **Summary**: Extended dvr_concurrency_and_rbac_probe, added multiview_churn_and_recording_probe, fixed dvr_library_bridge manifest/DOM IDs and VM setTimeout guards, passed surface/scan/CDP/1560-test/Sphinx sign-off, and resolved OBS-143, OBS-144, OBS-146, OBS-147, OBS-152, OBS-155, OBS-156.
- **Files** (4):
  - `.diagnostics/probes/dvr_concurrency_and_rbac_probe.py`
  - `.diagnostics/probes/multiview_churn_and_recording_probe.py`
  - `dashboard/static/js/dvr_library_bridge.js`
  - `docs/architecture/CURRENT_ARCHITECTURE.md`

## [2026-12-07] docs: Sync Documentation & Architecture Contracts (SWEEP-02..06)
- **Type**: docs
- **Summary**: Synced enterprise_hub_integration.rst (configs/app_settings.yaml), deployment.rst and vms.rst (RollingDvrWriter default + 4x4 Matrix Multi-View), CURRENT_ARCHITECTURE.md (branch/HEAD, <350L counts, cleared resolved BUG-10..30, Session 5 Steps 2-3 contracts), and AGENTS.md (<10 KB refreshed line counts).
- **Files** (6):
  - `.TODO/regress_audit_session5_followups.md`
  - `AGENTS.md`
  - `docs/architecture/CURRENT_ARCHITECTURE.md`
  - `documentation/deployment.rst`
  - `documentation/enterprise_hub_integration.rst`
  - `documentation/vms.rst`
- **Verification**: sphinx -W (0 warnings); unittest discover tests (exit 0)

## [2026-12-06] refactor: Complete dashboard architectural defects, runtime traces, and test catalog cleanup
- **Type**: refactor
- **Files** (3):
  - `.TODO/dashboard_architectural_defects_and_traces_cleanup_plan.md`
  - `tests/test_dashboard_di.py`
  - `tests/test_step4_video_run_repo.py`

## [2026-12-06] refactor: Add Multi-HUB overlays, scoped Process Monitor, and CLI auth parity
- **Type**: refactor
- **Files** (11):
  - `docs/architecture/CURRENT_ARCHITECTURE.md`
  - `documentation/deployment.rst`
  - `documentation/enterprise_hub_integration.rst`
  - `documentation/memory_and_world_query.rst`
  - `documentation/vms.rst`
  - `intelligent_tracker/cli/ask.py`
  - `intelligent_tracker/cli/ctl.py`
  - `intelligent_tracker/cli/ctl_record.py`
  - ... (+3 more)

## [2026-12-06] fixed: Session 5 Step 1 Milestone 3: DVR [hidden], getPairedH264(), Retry UX, Scan Defects & Full Sign-Off
- **Type**: fixed
- **Summary**: Fixed #live-stream-img[hidden] and interactive canvas DVR gating, unwrapped getPairedH264() across navigation/scrubber/jobs, fixed CameraDiagnosticsUI retry reattach & saveCamera() busy/degraded UX, preserved .stream-status-badge, hydrated StudioOverlays, resolved all tactical scan defects, fixed StreamRecordingController _starting/snapshot races, and verified 1478/1478 tests + dvr_concurrency_and_rbac_probe + spa_nine_tab_cdp_probe + Sphinx -W.
- **Files** (23):
  - `dashboard/routers/streaming.py`
  - `dashboard/services/stream_recording.py`
  - `dashboard/static/camera_manager.js`
  - `dashboard/static/css/live_dvr.css`
  - `dashboard/static/js/app_navigation.js`
  - `dashboard/static/js/camera_diagnostics_ui.js`
  - `dashboard/static/js/dvr_library_bridge.js`
  - `dashboard/static/js/dvr_mse_player.js`
  - ... (+15 more)

## [2026-12-04] feat: Step 3: BEV Minimap Trails & Decoupled Canvas-Layer Recording (OBS-125, OBS-126)
- **Type**: feat
- **Summary**: Implemented bounded BEV minimap trails and Trails overlay toggles across #live and #videos, and decoupled burned-in MP4 overlays (annotated) from interactive canvas-layer metadata capture (record_layers) on live_capture runs.
- **Files** (17):
  - `dashboard/schemas_recording.py`
  - `dashboard/schemas.py`
  - `dashboard/services/live_recording_metadata.py`
  - `dashboard/services/stream_recording.py`
  - `dashboard/services/stream_worker.py`
  - `dashboard/services/stream_telemetry.py`
  - `dashboard/stream_manager.py`
  - `dashboard/routers/camera_recording.py`
  - ... (+9 more)

## [2026-12-04] feat: Step 2: Real-time wall-clock timestamps ground truth (OBS-127)
- **Type**: feat
- **Summary**: Persisted started_at, base_epoch, and epoch_source on video_runs with live_capture -> filename -> processing epoch resolution, and added window.WallClock browser-local formatting across #live HUD/DVR, #videos scrubber/library/reports, and #timeline.
- **Files** (4):
  - `intelligent_tracker/video/recording_epoch.py`
  - `intelligent_tracker/repositories/video_schema.py`
  - `dashboard/static/js/wall_clock_format.js`
  - `docs/architecture/CURRENT_ARCHITECTURE.md`
- **Verification**: sightings_provenance_probe + surface --verify --strict + full unittest + mini_ci --fast

## [2026-12-02] feat: Step 5 M3: DVR Timeshift UI, #videos MSE Bridge & Admin RBAC Modal
- **Type**: feat
- **Summary**: Zero-CDN CMAF/fMP4 DVR MSE player, unified #live timeshift/seek scrubber, #videos DVR bridge, AuthSession RBAC CSRF interceptor, and #modal-admin-config UI (OBS-062, OBS-063, OBS-065, OBS-084)
- **Files** (15):
  - `dashboard/static/index.html`
  - `dashboard/static/partials/tabs/live.html`
  - `dashboard/static/video_scrubber.js`
  - `docs/architecture/CURRENT_ARCHITECTURE.md`
  - `dashboard/static/css/admin_modal.css`
  - `dashboard/static/css/live_dvr.css`
  - `dashboard/static/js/admin_config_modal.js`
  - `dashboard/static/js/auth_session.js`
  - ... (+7 more)
- **Verification**: tests/test_step5_dvr_timeshift_and_rbac.py (8/8), sphinx -W, surface --verify --strict (0 mismatches)

## [2026-12-02] feat: Step 4 M3: Journey Events Merger, UTC Filters/Pagination, Padded Video Cuts & Transcripts
- **Type**: feat
- **Summary**: Unified sightings + world_timeline_events journey assembly, UTC ISO timestamp filtering & pagination, ffmpeg/OpenCV padded source-video clip cuts with synced .vtt/.srt sidecars, GET /api/journey/export-transcript, and #journey controls/ExportDialog/deep-link (OBS-068, OBS-069, OBS-070, OBS-073).
- **Files** (20):
  - `dashboard/routers/topology.py`
  - `dashboard/routers/videos.py`
  - `dashboard/schemas_journey.py`
  - `dashboard/services/journey_export_service.py`
  - `dashboard/static/js/app_navigation.js`
  - `dashboard/static/js/journey_controls.js`
  - `dashboard/static/js/journey_search.js`
  - `dashboard/static/partials/scripts_studio.html`
  - ... (+12 more)

## [2026-12-02] Fixed: Session 3 Step 3: Cross-Platform Camera Discovery, Low-Overhead Debug Runtime & Trace Hardening
- **Type**: Fixed
- **Summary**: Completed OBS-079..082 (DirectShow/AVFoundation/V4L2 enumeration & virtual camera filtering), OBS-049 (EventLoopStallWatchdog, opt-in --asyncio-debug & scheduler-aware AI lag), and TRC-015/017/018 (AsyncInferenceWorker None safety, StreamPoolCoordinator/CameraPoolQueryMixin non-dict config guards, deterministic SQLite/EventBus init-failure rollback).
- **Files** (8):
  - `dashboard/services/async_inference_worker.py`
  - `dashboard/services/stream_pool_coordinator.py`
  - `dashboard/services/camera_pool_queries.py`
  - `dashboard/camera_pool.py`
  - `dashboard/services/app_lifecycle_helpers.py`
  - `dashboard/app.py`
  - `.diagnostics/probes/cold_boot_world_probe.py`
  - `tests/test_step3_hardware_discovery_and_traces.py`
- **Verification**: diagnose.py audit + 44 targeted tests + cold_boot_world_probe + camera_hardware + sphinx -W
