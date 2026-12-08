# Step 4: Persistent Studio Config (`Active/Inactive` Zones, HUB Styling) & Video-Scoped Studio/Metadata

> **Parent Roadmap**: `session6_rbac_multiview_dvr_studio_and_perf_master_roadmap` (Milestone 4 of 4)
> **Target Observations**: `OBS-162`, `OBS-140`, `OBS-148`, `OBS-150`, `OBS-161`
> **Architecture Invariants**:
> - Preserve `OBS-110` live-camera isolation: `/api/scenarios/*`, `ScenarioManager`, and `configs/scenarios.yaml` remain strictly camera-only (video filenames continue returning `400` on writes and empty read-only stubs on `GET /api/scenarios/{video}`). Video-scoped scenarios live in `video_metadata` via `/api/video-scenarios/*`.
> - Strict modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/fn, routes `<= 25L`). **DO NOT EXPAND** near-cap/over-cap files: `video_library.js` (`471L`), `spatial_repo.py` (`349L`/`12m`), `dashboard/app.py` (`348L`), `stream_recording.py` (`347L`/`12m`), `scrubber_library_bridge.js` (`347L`), `studio.js` (`347L`), `video_library_filters.js` (`346L`), `overlay_layers.js` (`346L`), `scrubber_overlay.js` (`344L`), `hud_hub_manager.js` (`340L`), `video_scrubber.js` (`339L`), `live_player.js` (`339L`), `stream_worker.py` (`282L`/`12m`), `studio_shape_editor.js` (`300L` cap), `interactive_canvas.js` (`239L` cap).
> - Zero new overlapping UI components: extend existing `.studio-item-card` actions (`OBS-162`), `#studio-custom-hub-popover` (`OBS-140`), `OverlayControlBar` / `.live-hud-reposition-layer` (`OBS-148`), and `#video-filter-search` / `#video-group-by` (`OBS-150`).

---

## Milestone 1: Active / Inactive Zones & Tripwires (`OBS-162`)

### Goal
Add persistent `active` state (`INTEGER DEFAULT 1`) to zones and tripwires across SQLite, YAML/config storage, runtime `AnalyticsEngine` evaluation, FastAPI schemas/routers, `#studio` toggle/dimmed canvas UI, and `#live` view filtering so operators can deactivate zones/tripwires without deleting historical sightings, journeys, or alert references.

### Tasks
- [ ] **intelligent_tracker/repositories/schema_manager.py & intelligent_tracker/repositories/spatial_schema.py**: Extract idempotent v8 migration helper (`migrate_v8_spatial_active`) in new `spatial_schema.py` adding `active INTEGER DEFAULT 1` to `spatial_zones` and `spatial_tripwires`, bump `SCHEMA_VERSION = 8` in `schema_manager.py` (`<= 340L`), and update `tests/test_step4_alerts_promotion_and_export.py` exact `== 7` assertion to `>= 7`.
- [ ] **intelligent_tracker/repositories/spatial_edit_helpers.py & intelligent_tracker/repositories/spatial_repo.py**: Propagate `active: Optional[bool]` in `update_spatial_zone_sync` and `update_spatial_tripwire_sync` (preserving `conn.rollback()` in `except`), and persist/read `active` in `spatial_repo.py` `save_zone`/`save_tripwire`/`get_zones`/`get_tripwires` with net `<= 0` line growth (`<= 349L`, `12` methods).
- [ ] **intelligent_tracker/geometry/zone_roi.py & intelligent_tracker/geometry/tripwire.py & intelligent_tracker/world/nodes.py**: Add `active: bool = True` to `ZoneROI`, `Tripwire`, `ZoneNode`, and `TripwireNode`, plus `ZoneROI.reset_occupancy()` to clear `current_occupants` and `_threshold_breached` cleanly on deactivation without wiping historical `total_entries`/`total_exits`/`event_history`.
- [ ] **intelligent_tracker/scenario_edits.py & intelligent_tracker/scenario_storage.py & intelligent_tracker/scenarios.py**: Propagate `active` through `_build_zone`, `_build_tripwire`, `_parse_yaml_zones`, `_parse_yaml_tripwires`, `_serialize_camera_entry`, `save_zone`/`save_tripwire` (no new methods on `ScenarioManager`), and `update_zone_in_place`/`update_tripwire_in_place` (invoking `reset_occupancy()` when a live zone transitions `True -> False`).
- [ ] **intelligent_tracker/analytics/zone_stats.py & intelligent_tracker/analytics/engine.py & dashboard/services/frame_overlay.py & dashboard/services/stream_telemetry.py**: Gate `evaluate_zone_updates`, `evaluate_zone_capacity_limits`, and `evaluate_tripwire_crossings` on `getattr(item, "active", True)` (clearing stale occupancy on inactive zones), skip inactive zones/tripwires in burned-in `AnalyticsEngine.draw`/`frame_overlay.py`, and include `active` in `_build_zones_data`/`_build_tripwires_data`.
- [ ] **dashboard/schemas.py & dashboard/schemas_scenarios.py & dashboard/routers/scenarios.py**: Add `active: bool = True` to `ZoneCreateRequest`/`TripwireCreateRequest` (`schemas.py <= 345L`), `active: Optional[bool] = None` to `ZoneUpdateRequest`/`TripwireUpdateRequest`, and pass `active` in `_format_camera_scenario`, `POST`, and `PUT` endpoints (`scenarios.py <= 350L`).
- [ ] **dashboard/static/js/studio_overlays.js & dashboard/static/js/unified_canvas_overlay.js & dashboard/static/js/studio_canvas.js & dashboard/static/js/telemetry.js & dashboard/static/css/studio.css**: Add Active/Inactive toggle buttons (`data-action="toggle-zone"` / `"toggle-tripwire"`) and muted badge styling in `#studio` cards, render inactive items dimmed/dashed in `#studio` (`showInactive: true` in `studio_canvas.js`), and hide `active === false` items in `#live` canvas (`unified_canvas_overlay.js`) and `#live` telemetry panels (`telemetry.js`).
- [ ] **tests/test_step4_session6_active_zones_and_tripwires.py**: Add unit, FastAPI `TestClient`, and Node VM tests verifying idempotent v8 migration, `PUT` active toggle clearing stale occupancy while preserving history, inactive gating in `zone_stats.py`, and `#studio` dimmed vs. `#live` hidden rendering.

### Verifier
- `diagnose.py audit --path intelligent_tracker/repositories/schema_manager.py intelligent_tracker/repositories/spatial_schema.py intelligent_tracker/repositories/spatial_repo.py intelligent_tracker/repositories/spatial_edit_helpers.py intelligent_tracker/geometry/zone_roi.py intelligent_tracker/geometry/tripwire.py intelligent_tracker/scenario_edits.py intelligent_tracker/scenario_storage.py intelligent_tracker/analytics/zone_stats.py dashboard/schemas.py dashboard/schemas_scenarios.py dashboard/routers/scenarios.py dashboard/static/js/studio_overlays.js dashboard/static/js/unified_canvas_overlay.js dashboard/static/js/studio_canvas.js dashboard/static/js/telemetry.js --max-lines 350 --max-fn-lines 40`
- `diagnose.py tests tests/test_step4_session6_active_zones_and_tripwires.py tests/test_step4_scenario_edits_and_reeval.py tests/test_step4_alerts_promotion_and_export.py tests/test_step4_session5_multi_hub.py`
- `diagnose.py surface --verify --strict`

---

## Milestone 2: Studio HUB Drag-Reposition & Styling (`OBS-140`) *(Active)*

### Goal
Enable direct canvas drag-repositioning and persistent visual styling (background color, background opacity/transparency, text color palette/custom picker) for both built-in (`canvas_hub`, `bev_hub`, `preview_hub`) and custom HUBs in `#studio`, persisted across restarts via `CameraConfigStore`.

### Tasks
- [ ] **dashboard/schemas_hubs.py & dashboard/services/stream_media.py**: Add validated `HubStyle` (`bg_color`, `bg_opacity`, `text_color` with safe hex regex & `0.0..1.0` clamp) to `HubOverlayItem`/`HubOverlayPatch` and `validate_hub_entry`, preserving style fields through `StreamMediaMixin.set_overlays`/`get_overlays` and `CameraConfigStore` persistence across restarts.
- [ ] **dashboard/static/js/hub_style_helper.js & dashboard/static/js/studio_hub_drag.js**: Create sibling modules for HUB style normalization, swatch palette presets, hex+alpha RGBA conversion, direct `#studio` canvas HUB hit-testing and drag-repositioning (with pointer capture & clamp inside canvas), and popover style bindings — keeping `hud_hub_manager.js <= 340L`, `studio.js <= 347L`, `studio_canvas.js < 260L`, and `studio_shape_editor.js <= 300L`.
- [ ] **dashboard/static/partials/tabs/studio.html & dashboard/static/partials/scripts_studio.html & dashboard/static/partials/scripts_dvr_admin.html & dashboard/static/css/hud_hubs.css**: Extend existing `#studio-custom-hub-popover` with background color, opacity slider, and text color palette/picker controls (hiding Delete for built-in HUBs), enable edit (`✎`) buttons on built-in and custom HUB pills, and load the new sibling scripts.
- [ ] **dashboard/static/js/canvas_hud_overlay.js & dashboard/static/js/hud_hub_manager.js & dashboard/static/js/studio_canvas.js**: Apply persisted `hub.style` (`bg_color`, `bg_opacity`, `text_color`) when drawing `canvas_hub`, custom HUBs, and Studio DOM HUB placeholders (`bev_hub`, `preview_hub`) and wire `StudioHubDrag` pointer hooks in `#studio` edit/idle mode.
- [ ] **tests/test_step4_session6_hub_styling_and_drag.py**: Add backend schema/persistence tests (`CameraConfigStore` round-trip across restart) and Node VM tests covering palette/custom style persistence, canvas style rendering, and Studio HUB drag-reposition.

### Verifier
- `diagnose.py audit --path dashboard/schemas_hubs.py dashboard/services/stream_media.py dashboard/static/js/hub_style_helper.js dashboard/static/js/studio_hub_drag.js dashboard/static/js/canvas_hud_overlay.js dashboard/static/js/hud_hub_manager.js dashboard/static/js/studio_canvas.js --max-lines 350 --max-fn-lines 40`
- `diagnose.py tests tests/test_step4_session6_hub_styling_and_drag.py tests/test_step4_session5_multi_hub.py tests/test_step2_session6_studio_hud_and_layout.py`
- `diagnose.py surface --verify --strict`

---

## Milestone 3: Video-Scoped Metadata, HUD Timeline, `#videos` Search/Reposition & `#studio` Video Edits (`OBS-148`, `OBS-150`, `OBS-161`) + Final Sign-Off *(Deferred to Next Turn / Milestone)*

### Goal
Persist video-scoped metadata (`video_metadata` keyed by `transcode_root`), snapshot `overlays.hubs` + sparse `hud_timeline` during `live_capture`, enrich `GET /api/videos` & `#videos` search/group by HUD titles/labels/tags (`OBS-150`), render and reposition HUDs in `#videos` (`OBS-148`), and author video-scoped zones/tripwires/HUBs from `#studio` via `/api/video-scenarios/*` while preserving `OBS-110` live-camera isolation (`OBS-161`).

### Tasks
- [ ] **intelligent_tracker/repositories/video_schema.py & intelligent_tracker/repositories/video_metadata_repo.py & intelligent_tracker/repositories/__init__.py & intelligent_tracker/database.py**: Add `video_metadata` table (`transcode_root TEXT PRIMARY KEY`, `hubs_json`, `hud_timeline_json`, `zones_json`, `tripwires_json`, `hud_tags_json`, `updated_at`) in `video_schema.py` (with shared `compute_transcode_root`), implement rollback-safe `VideoMetadataMixin` (`<= 12` methods) in `video_metadata_repo.py`, and compose into `TrackerDB`.
- [ ] **dashboard/services/video_hud_timeline.py & dashboard/services/live_recording_metadata.py & dashboard/stream_manager.py**: Record initial `overlays.hubs` + sparse `hud_timeline` (`{time, hubs}` appended only when HUB state changes mid-recording) during `live_capture` and seed `video_metadata` on finalize without expanding `stream_recording.py` (`347L`) or `stream_worker.py` (`282L`/`12m`).
- [ ] **dashboard/services/video_scenario_service.py & dashboard/routers/video_scenarios.py & dashboard/routers/videos.py & dashboard/services/video_library_metadata.py**: Implement `GET/PUT /api/video-scenarios/{filename}` (zones, tripwires, hubs, hud_timeline) and `PUT /api/videos/{filename}/metadata/hubs` (mounted via `videos.py`, zero expansion of `dashboard/app.py` `348L`, preserving `OBS-110` `400` isolation on `/api/scenarios/*`), and enrich `GET /api/videos` with `hud_titles`, `hud_labels`, `hud_tags`, and `has_video_metadata`.
- [ ] **dashboard/static/js/video_hud_overlay.js & dashboard/static/js/video_studio_bridge.js & dashboard/static/partials/tabs/videos.html & dashboard/static/js/scrubber_overlay_renderer.js & dashboard/static/js/studio_hud_tool.js & dashboard/static/js/studio_overlays.js**: Render video-scoped zones/tripwires and time-resolved `hud_timeline` HUBs on `#scrubber-overlay-canvas` with HUD reposition handles in `#videos` (`OBS-148`), enable search & `hud_tag` grouping in `#videos` (`OBS-150`, zero expansion of `video_library_filters.js` `346L`), and route `#studio` video channel edits through `VideoStudioBridge` (`OBS-161`, zero expansion of `studio.js` `347L`).
- [ ] **tests/test_step4_session6_zones_hub_styling_and_video_studio.py & .diagnostics/probes/video_studio_contract_probe.py**: Add end-to-end backend, `TestClient`, and Node VM tests covering `video_metadata` CRUD, sparse `hud_timeline` snapshotting, `GET /api/videos` HUD search/group enrichment, `#videos` HUD render/reposition, and `#studio` video-scoped edits with `OBS-110` isolation; extend `video_studio_contract_probe` via a compact sibling check module (`<= 345L`).
- [ ] **Final Sign-Off & Docs**: Run full `diagnose.py probe run video_studio_contract_probe`, `diagnose.py probe run spa_nine_tab_cdp_probe`, `diagnose.py surface --verify --strict`, `diagnose.py audit`, `diagnose.py scan --path intelligent_tracker dashboard scripts`, full `MPLBACKEND=Agg python -m unittest discover tests`, `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`, resolve `OBS-140`, `OBS-148`, `OBS-150`, `OBS-161`, `OBS-162`, update `docs/architecture/CURRENT_ARCHITECTURE.md`, and record via `diagnose.py changelog add`.

### Verifier
- `diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40`
- `diagnose.py tests tests/test_step4_session6_zones_hub_styling_and_video_studio.py tests/test_step1_session4_studio_and_scrubber.py`
- `diagnose.py probe run video_studio_contract_probe`
- `diagnose.py probe run spa_nine_tab_cdp_probe`
- `diagnose.py surface --verify --strict`
- `diagnose.py scan --path intelligent_tracker dashboard scripts`
- `MPLBACKEND=Agg python -m unittest discover tests`
- `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`

---

## Scenario Combinations Matrix

| Scenario | Trigger | Expected Outcome | Milestone |
| :--- | :--- | :--- | :--- |
| **Zone/Tripwire Deactivation (`OBS-162`)** | Toggle zone `active=false` in `#studio` while track occupies zone | SQLite `active=0` persists; live `current_occupants` cleared; `zone_stats.py` stops firing events; historical sightings/alerts remain intact; `#studio` renders dimmed/dashed; `#live` hides from canvas & panels | M1 |
| **Idempotent v8 Schema Upgrade (`OBS-162`)** | Open existing v7 DB (`spatial_zones` without `active` column) | `PRAGMA user_version` upgrades cleanly to `8`; existing rows default to `active=1`; re-opening DB is idempotent | M1 |
| **Studio HUB Drag & Style Persistence (`OBS-140`)** | Drag `canvas_hub` or custom HUB on `#studio` canvas; edit bg color, opacity, and text color in popover; restart pool | HUB coordinates and `style` persist in `cameras.json` via `CameraConfigStore`; canvas renders updated colors/opacity in `#studio` and `#live` | M2 |
| **Live Capture Sparse HUD Timeline (`OBS-148`)** | Record stream with "Burned HUD in MP4" unchecked and reposition a HUB mid-recording | `video_metadata` stores initial `hubs` + sparse `hud_timeline` entry at reposition timestamp; `#videos` renders HUBs at recorded timestamps and allows post-recording reposition | M3 |
| **Video Library HUD Search & Grouping (`OBS-150`)** | Search `#video-filter-search` for custom HUB title/tag or select Group By HUD Tag | `GET /api/videos` returns `hud_titles`/`hud_labels`/`hud_tags`; `#videos` filters and groups matching recordings accurately | M3 |
| **Video-Scoped `#studio` Edits with `OBS-110` Isolation (`OBS-161`)** | Select recorded video in `#studio`, author a zone/tripwire/HUB, then open `#videos` and check `/api/scenarios/*` | Edits save to `video_metadata` via `/api/video-scenarios/*` and render in `#videos`; `/api/scenarios/*` still rejects video filenames (`400`) with zero `scenarios.yaml` pollution | M3 |
