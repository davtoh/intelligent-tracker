# Changelog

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

## [2026-12-01] feat: Step 2: Live Overlays, Pause Feed, BEV/Box Alignment & UI Polish
- **Type**: feat
- **Summary**: Completed Session 3 Step 2 (M1-M3): unobstructed freeze-frame Pause Feed (OBS-086), unified Canvas overlay toggling and Burned-only chip scoping (OBS-055, OBS-085, OBS-087-090), live/studio BEV projection and recorded MP4 box alignment (OBS-056, OBS-057), stable connection-status truncation popovers (OBS-094), long filename dialog wrapping (OBS-050), shared ConfirmDialog destructive action guards (OBS-091), and merged stateful Record MP4 toggle (OBS-083).
- **Files** (15):
  - `dashboard/static/js/confirm_dialog.js`
  - `dashboard/static/js/telemetry.js`
  - `dashboard/static/js/app_ui_helpers.js`
  - `dashboard/static/app.js`
  - `dashboard/static/js/video_jobs_ui.js`
  - `dashboard/static/css/modals.css`
  - `dashboard/static/js/video_batch_reports.js`
  - `dashboard/static/js/alerts_admin.js`
  - ... (+7 more)
- **Verification**: 43/43 targeted tests, strict surface check (0 mismatches), audit PASS (<350L), Sphinx -W PASS

## [2026-12-01] Fixed: Step 1 Milestone 3: Cross-Tab Seek, Timeline Filter Persistence, Analytics View Routing & Recording Reload
- **Type**: Fixed
- **Summary**: Fixed cross-tab Clip/Journey paused seek-after-load (OBS-059/067/072), preserved #timeline entity/zone filters across tab switches (OBS-060), routed Processing Analytics View notifications to exact video/run_id (OBS-096), extracted video_library_refresh.js for live recording completion reload (OBS-064), and resolved M2/M3 line-budget and E2E regressions.
- **Files** (17):
  - `.TODO/session3_regressions_overlays_hardware_and_dvr_master_roadmap.md`
  - `.TODO/step_1_p0_regressions_studio_leaks_and_seek.md`
  - `.diagnostics/probes/spa_nine_tab_cdp_probe.py`
  - `dashboard/static/app.js`
  - `dashboard/static/js/app_navigation.js`
  - `dashboard/static/js/camera_recording.js`
  - `dashboard/static/js/gallery_timeline.js`
  - `dashboard/static/js/scrubber_library_bridge.js`
  - ... (+9 more)
- **Verification**: 1307/1307 full unittest discover tests OK; 0 surface mismatches; 0 audit defects

## [2026-11-28] feat: Step 4: Review Queue Pagination/Triage, Filtered Historical Heatmaps & AST Guard
- **Type**: feat
- **Summary**: Completed Step 4 of tracking_studio_alerts_and_recording_parity_master_roadmap: paginated/filtered #review queue with real DB total_pending badges, bulk-dismiss, and toast deep-linking (OBS-043, OBS-048); filtered historical DB heatmaps in #analytics (OBS-023); METHOD_KWARG_MISMATCH AST guard in system-diagnostics (fixing real kwarg bugs in entity_tagger.py and video_scenario_reeval_service.py).
- **Files** (11):
  - `intelligent_tracker/repositories/learning_repo.py`
  - `dashboard/routers/review.py`
  - `dashboard/routers/analytics.py`
  - `dashboard/services/heatmap_history_service.py`
  - `dashboard/services/entity_tagger.py`
  - `dashboard/services/video_scenario_reeval_service.py`
  - `dashboard/static/js/review_queue_controls.js`
  - `dashboard/static/review_and_rsac.js`
  - ... (+3 more)
- **Verification**: spa_nine_tab_cdp_probe PASS, mini_ci --fast PASS, sphinx -W PASS

## [2026-11-28] feat: Studio Full Modal Editing, Derived BEV Poses & BEV Quad Minimap Filtering (Step 3 M3)
- **Type**: feat
- **Summary**: OBS-024..027: Reused #modal-studio-zone and #modal-studio-tripwire for full PUT editing, staggered uncalibrated cameras and excluded raw-pixel entities from world bounds, derived default CameraWorldPose from 4-point homography on sync and POST /api/scenarios/homography, and added WorldMinimapFovHelper with fov_corners_global polygon rendering and bevQuadMode filtering.
- **Files** (11):
  - `intelligent_tracker/world/minimap.py`
  - `intelligent_tracker/world/_minimap_render.py`
  - `intelligent_tracker/world/_bridge_helpers.py`
  - `intelligent_tracker/world/coordinates.py`
  - `dashboard/routers/scenarios.py`
  - `dashboard/static/js/scenario_modals.js`
  - `dashboard/static/js/studio_shape_editor.js`
  - `dashboard/static/studio.js`
  - ... (+3 more)
