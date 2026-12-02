# Changelog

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

## [2026-11-28] feat: Step 2 M3: Alerts Dwell Window UI, Min-Severity Policy & Promotion Rules CRUD
- **Type**: feat
- **Summary**: Added #alerts-filter-min-severity, collapsible #alerts-rules-panel + alert_rules.js controller, ev.summary dwell-window rendering (OBS-033), canonical deduplicated zone facets, hardened alerts_store_probe, Node VM frontend tests, and restored CameraPool <=10 methods budget.
- **Files** (8):
  - `dashboard/static/partials/tabs/alerts.html`
  - `dashboard/static/js/alerts_view.js`
  - `dashboard/static/js/alerts_admin.js`
  - `dashboard/static/js/alert_rules.js`
  - `dashboard/static/index.html`
  - `dashboard/camera_pool.py`
  - `.diagnostics/probes/alerts_store_probe.py`
  - `tests/test_step2_alerts_governance_frontend.py`
- **Verification**: audit PASS, surface 0 mismatches, alerts_store_probe PASS, mini_ci --fast (1264 tests + Sphinx) PASS

## [2026-11-27] fixed: Step 1 P0 runtime tracking, Re-ID parity, studio overlays & timeline reset
- **Type**: fixed
- **Summary**: Added track_id support to MultiCameraHandoffCoordinator.record_zone_exit, aligned CANONICAL_REID_DIM to 2560D, added SortTracker bounded centroid fallback and stream telemetry ghost filtering, enforced 1-to-1 per-frame entity uniqueness in GalleryMatcher, isolated CameraAIConfig preset chips, switched #studio live streams to ?annotated=false with ScrubberOverlay.getCurrentTracks(), normalized float Unix epoch sightings bounds, and added #timeline active window chip and Reset button.
- **Files** (25):
  - `.diagnostics/probes/deep_link_navigation_probe.py`
  - `.diagnostics/probes/effective_config_probe.py`
  - `.diagnostics/probes/replay_pipeline_probe.py`
  - `.diagnostics/probes/sightings_provenance_probe.py`
  - `dashboard/services/stream_telemetry.py`
  - `dashboard/static/js/active_source_context.js`
  - `dashboard/static/js/camera_ai_config.js`
  - `dashboard/static/js/gallery_timeline.js`
  - ... (+17 more)
- **Verification**: 67 unit tests + 5 probes + surface --verify --strict PASS

## [2026-11-27] feat: Step 4: Layout Overflow Containment, Status Popover Cleanup & Long-Fixture Tooling Guards
- **Type**: feat
- **Summary**: Fixed flex/select overflow regressions on #videos, #analytics, and #review (OBS-011, OBS-013, OBS-015), cleared stale #connection-status-text popover state on camera/mode changes (OBS-012), added 71-char filename CDP checks, added JS runtime guard rules in system-diagnostics, and resolved Step 1/3 budget and surface regressions.
- **Files** (17):
  - `dashboard/static/css/sidebar.css`
  - `dashboard/static/css/scrubber.css`
  - `dashboard/static/css/views.css`
  - `dashboard/static/css/analytics_alerts.css`
  - `dashboard/static/css/review.css`
  - `dashboard/static/js/analytics_view.js`
  - `dashboard/static/js/text_truncation_manager.js`
  - `dashboard/static/js/app_ui_helpers.js`
  - ... (+9 more)
- **Verification**: 1227/1227 unittest OK; spa_nine_tab_cdp_probe ok; scan --strict 0 active defects; surface --verify 0 mismatches; sphinx -W 0 warnings

## [2026-11-27] feat: Step 2: Synthetic Re-ID Parity, Live ROI-Draw Enrollment & Camera/Batch Config
- **Type**: feat
- **Summary**: Aligned MockDetector with SyntheticFrameGenerator P1/P2, added debounced ROI collision and recognize-roi suggestions, auto-reset #gallery filters on enrollment, preserved tracked_categories and agnostic_nms across camera edit, preserved tracked_categories in batch config_meta, and added gallery entity pickers and COCO vs RSAC helper copy.
- **Files** (16):
  - `intelligent_tracker/detectors/mock_detector.py`
  - `dashboard/schemas.py`
  - `dashboard/routers/cameras.py`
  - `dashboard/camera_pool.py`
  - `dashboard/services/camera_pool_queries.py`
  - `dashboard/services/video_analytics_service.py`
  - `dashboard/routers/system.py`
  - `dashboard/static/js/universal_enrollment.js`
  - ... (+8 more)
- **Verification**: tests/test_step2_synthetic_reid_and_config.py + 9 related suites (73 passed), replay_pipeline_probe PASS, video_studio_contract_probe PASS, surface --verify (0 mismatches), scan --strict (0 tactical defects)
