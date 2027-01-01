# Changelog

## [2027-01-01] fix: Hide live DVR scrubber on camera switch/offline and clear stale traces/defects
- **Type**: fix
- **Summary**: Resolved OBS-183 with LiveDvrScrubber.resetForCamera() and LivePlayer camera-switch/offline wiring (tested in Node VM); verified TRC-033 fixed in c89aa37; resolved stale traces TRC-038..041 (TRC-042 kept active for offline LAN RTSP camera); dismissed false-positive defects DEFECT-002 and DEFECT-015.
- **Files** (4):
  - `.TODO/retro_backlog_20270101.md`
  - `dashboard/static/js/live_dvr_scrubber.js`
  - `dashboard/static/js/live_player.js`
  - `tests/test_step2_session5_live_dvr_layouts.py`
- **Verification**: diagnose.py tests (75/75 OK) and plan_engine.py verify (6/6 OK)

## [2026-12-31] feat: Add Session 10 live stall hygiene, synthetic UX, LAN IP rebind & scoped probe guard
- **Type**: feat
- **Summary**: Resolved OBS-179..182 and TRC-038/040/041 with identity/ARP discovery, Tier 1/2 rebind matching, opt-in credential verification, atomic 1-click IP rebind backend/UI, and scoped CameraProbeGuard USB isolation.
- **Files** (20):
  - `.TODO/session10_live_recovery_synthetic_and_ip_rebind_plan.md`
  - `dashboard/routers/camera_discovery.py`
  - `dashboard/schemas.py`
  - `dashboard/services/camera_config_store.py`
  - `dashboard/services/camera_discovery_match.py`
  - `dashboard/services/camera_route_helpers.py`
  - `dashboard/static/js/camera_diagnostics_ui.js`
  - `dashboard/static/js/camera_discovery.js`
  - ... (+12 more)
- **Verification**: python -m unittest tests/test_session10_ip_rebind_and_probe_recovery.py tests/test_session10_live_stall_rebind_and_synthetic.py tests/test_camera_probe_guard.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_modernization.py

## [2026-12-28] refactor: Add discovery already-added badges, opt-in video customization promotion, and stdlib ONVIF/vendor LAN discovery
- **Type**: refactor
- **Files** (17 in `7300fbf`; 28 across Step 2 `79157ec..7300fbf`, excl. `CHANGELOG.md`):
  - `dashboard/routers/cameras.py`
  - `dashboard/services/camera_route_helpers.py`
  - `dashboard/static/js/camera_discovery.js`
  - `dashboard/static/js/camera_form_helpers.js`
  - `dashboard/static/partials/modals/camera_modals.html`
  - `docs/architecture/CURRENT_ARCHITECTURE.md`
  - `intelligent_tracker/discovery/__init__.py`
  - `intelligent_tracker/discovery/onvif.py`
  - ... (+9 more)

## [2026-12-28] feat: Session 9 Step 1: Zero-leak credentials, suspend/wake RTSP recovery, cross-tab sync & lock hardening
- **Type**: feat
- **Summary**: Completed URI redaction SSOT and local secret store, masked URI UI with password eye toggle and cross-tab camera dropdown sync, monotonic subscriber leases, _eof reset on start, FFmpeg RTSP timeouts with decode-stall/sleep-jump recycle (capture_stall.py), RtspRecoveryWatcher with exponential backoff, wake resync in processing_mode.js, lock-free DVR/writer/BEV/device snapshots, AUD-31 static hygiene fixes, and seam probe/tests (OBS-174/175/176/178, AUD-29, AUD-31).
- **Files** (23):
  - `.TODO/session9_credentials_recovery_discovery_and_video_promotion_master_roadmap.md`
  - `.TODO/step_1_session9_credentials_suspend_recovery_and_sync.md`
  - `dashboard/routers/videos.py`
  - `dashboard/services/admin_config_service.py`
  - `dashboard/services/admin_wipe_service.py`
  - `dashboard/services/app_lifecycle_helpers.py`
  - `dashboard/services/stream_media.py`
  - `dashboard/services/stream_subscribers.py`
  - ... (+15 more)
- **Verification**: python -m sphinx -W --keep-going documentation/ documentation/_build/html/

## [2026-12-20] fix: Session 7 Step 3: Fluid 1025-1600px header compaction, enrollment contrast, universal :disabled CSS & CDP probe
- **Type**: fix
- **Summary**: Compacted .header-right at 1025-1600px (keeping flex:0 0 auto and connection-status-pill cap so #nav-tabs-container stays 47.7-97.0% wide without clipping #connection-status-text), fixed #btn-open-enrollment white contrast, added global :disabled and :not(:disabled):hover rules, guarded video_jobs_ui.js and scrubber_library_bridge.js (exact 347L), added test_step3_session7_header_and_disabled_ux.py and single-session 13-viewport header_and_disabled_ux_cdp_probe (raised from 9 viewports in 6cfe89a), and added macOS avc1 fallback to spa_nine_tab_cdp_probe._write_synth_mp4.
- **Files** (15):
  - `dashboard/static/css/responsive.css`
  - `dashboard/static/css/responsive_patterns.css`
  - `dashboard/static/css/vms_grid.css`
  - `dashboard/static/css/components.css`
  - `dashboard/static/css/review.css`
  - `dashboard/static/css/scrubber.css`
  - `dashboard/static/css/camera_ai_config.css`
  - `dashboard/static/css/layout.css`
  - ... (+7 more)
- **Verification**: header_and_disabled_ux_cdp_probe OK (13 viewports after 6cfe89a; initial 9-viewport run 28.1s), spa_nine_tab_cdp_probe OK, surface --strict 0 mismatches, scan 0 defects, targeted tests 21/21 OK, sphinx -W OK

## [2026-12-08] feat: Session 6 Step 4: Active/Inactive zones & tripwires (OBS-162), Studio HUB drag-reposition & styling (OBS-140), SQLite video_metadata with sparse live_capture HUD timeline, #videos HUD overlay/search/reposition (OBS-148, OBS-150), and isolated video-scoped #studio editing via /api/video-scenarios/* (OBS-161)
- **Type**: feat
- **Files** (25):
  - `.diagnostics/probes/video_studio_contract_probe.py`
  - `configs/scenarios.yaml`
  - `dashboard/routers/videos.py`
  - `dashboard/services/live_recording_metadata.py`
  - `dashboard/services/stream_recording.py`
  - `dashboard/services/video_library_metadata.py`
  - `dashboard/static/css/hud_hubs.css`
  - `dashboard/static/js/scrubber_overlay.js`
  - ... (+17 more)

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
