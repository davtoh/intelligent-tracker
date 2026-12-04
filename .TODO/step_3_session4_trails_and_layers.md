# Step 3: BEV Minimap Trails & Decoupled Canvas-Layer Recording Metadata

> **Parent Master Roadmap**: `.TODO/session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap.md` (`--parent session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap --milestone 3`)
> **Architecture Blueprint**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 10, 15, 21, 24`), `docs/architecture/CURRENT_ARCHITECTURE.md` (§12)
> **Goal**: Implement bounded BEV minimap trails in `#live` matching `#studio`, add a `Trails` toggle across `OverlayControlBar`, `UnifiedCanvasOverlay`, and `#videos` `OverlayLayerToolbar` (`OBS-125`), and decouple burned-in MP4 frames (`annotated`) from interactive canvas-layer metadata capture (`record_layers`: `frame_detections`, `zones`, `tripwires`, `entities`, `zone_metrics`, `tripwire_counts`, `alerts`) so operators can record clean unburned video with full `#videos` Occurrence Indexing Reports & overlay layers (`OBS-126`).

---

## Public Surface, Modularity Budgets & Contracts

### 1. Modularity Budget Guardrails
- Enforce `<= 350L` soft (`< 500L` hard), `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`.
- **Split-Before-You-Grow & Near-Ceiling Caps**:
  - `dashboard/services/stream_recording.py` (currently `348L`, cap `<= 350L`): extract snapshot buffering and live report building into new `dashboard/services/live_recording_metadata.py` so `stream_recording.py` shrinks below `310L`.
  - `dashboard/schemas.py` (currently `350L`, soft ceiling `350L`): extract `CameraRecordStartRequest` and `CameraRecordStatusResponse` into new `dashboard/schemas_recording.py` and re-export them from `dashboard/schemas.py` so all existing imports stay intact and `schemas.py` stays well under `350L`.
  - `dashboard/services/stream_worker.py` (currently `273L`, cap `<= 285L`): minimal 2–4 line change to gate `_encode_annotated_frame` on `needs_annotated_frames` and forward `zones`/`tripwires`.
  - `dashboard/static/js/camera_recording.js` (currently `325L`, cap `< 350L`): minimal additions for `#rec-layers-toggle` (`record_layers`).
  - `dashboard/static/js/interactive_canvas.js` (currently `238L`, cap `< 240L`): add `'trails'` line-neutrally inside existing `readLiveOverlayVisibility()` key array.
  - Do NOT expand `studio.js` (`349L`), `world_minimap.js` (`345L`), `scrubber_overlay.js` (`344L`), `app.js` (`339L`), `video_scrubber.js` (`339L`), `studio_overlays.js` (`246L`).

### 2. API & Recording Matrix Contract
- `POST /api/cameras/{camera_id}/record/start` accepts `annotated: bool = True` (burned OpenCV overlays in MP4) and `record_layers: bool = True` (buffer & persist `live_capture` `video_runs` metadata + Occurrence Indexing Report).
- `CameraRecordStatusResponse` exposes `annotated: bool = True` and `record_layers: bool = True`.
- `GET/POST /api/cameras/{camera_id}/overlays` accepts `trails: Optional[bool] = None`; `StreamManager._default_overlays()` includes `"trails": False`.
- Telemetry `active_tracks[i]` includes optional `trail: [[x, y], ...]` (bounded `<= 30` pixel centroids from `Track.history`).

### 3. Scenario Combinations Matrix
| Scenario | Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Clean Video + Canvas Layers (`OBS-126`)** | `annotated=False, record_layers=True` | MP4 written from raw frames (zero burned boxes; `_encode_annotated_frame` skipped if no annotated viewers); `live_capture` `video_runs` saved with `frame_detections` (tracks, zones, tripwires) and rich `report` (`entities`, `zones`, `tripwires`, `zone_metrics`, `tripwire_counts`, `alerts`, `recording_layers`); `#videos` renders interactive layers without double boxes. | `tests/test_step3_session4_trails_and_layers.py` |
| **Burned HUD Only (`OBS-126`)** | `annotated=True, record_layers=False` | MP4 written with burned OpenCV overlays; no `live_capture` `video_runs` row persisted on stop (zero double boxes in `#videos`). | `tests/test_step3_session4_trails_and_layers.py` |
| **Burned HUD + Canvas Layers (Backward-Compat Default)** | `annotated=True, record_layers=True` | Both burned MP4 and full `live_capture` report persisted. | `tests/test_step3_session4_trails_and_layers.py`, `tests/test_step4_live_recording_handoff.py` |
| **Raw Video Only** | `annotated=False, record_layers=False` | Raw MP4 written, no `_encode_annotated_frame` overhead when no annotated viewers, no `live_capture` run persisted. | `tests/test_step3_session4_trails_and_layers.py` |
| **`capture_only` Mode Override** | `processing_mode == "capture_only"` | Forces `annotated=False`, skips live metadata buffering, and defers offline `VideoIndexer` job as before. | `tests/test_step3_capture_only_deferred_queue.py` |
| **Live BEV Minimap Trails (`OBS-125`)** | Moving tracks on `#live` BEV PiP (`#live-bev-pip-canvas`) | `BEVMinimap` accumulates bounded per-camera/per-track ground trail history (capped at 60 points, TTL 15s, cleared on camera change) and strokes ground trajectory polylines matching `#studio`. | `tests/test_step3_session4_trails_and_layers_frontend.py` |
| **`#live` & `#videos` Layered Trails Toggle (`OBS-125`)** | Toggle `Trails` checkbox/pill in `OverlayControlBar` / `OverlayLayerToolbar` | `UnifiedCanvasOverlay.renderScene()` draws pixel-space track motion trails (`track.trail` on `#live`, rolling prior-frame trail synthesis in `scrubber_overlay_renderer.js` on `#videos`). | `tests/test_step3_session4_trails_and_layers_frontend.py`, `tests/test_step4_overlay_bar_hud_and_multiview_ai.py` |

---

## Milestone 1: Backend Telemetry Trails & Decoupled Canvas-Layer Recording Contracts

- [x] **dashboard/schemas_recording.py** & **dashboard/schemas.py**: Extract `CameraRecordStartRequest` and `CameraRecordStatusResponse` into `dashboard/schemas_recording.py` with `record_layers: bool = True`, re-export them from `dashboard/schemas.py`, and add `trails: Optional[bool] = None` to `OverlayUpdateRequest` while keeping `schemas.py < 350L`.
- [x] **dashboard/services/live_recording_metadata.py**: Create focused helper module (`create_live_stats`, `capture_step_snapshot`, `build_live_capture_report`) that buffers CFR-aligned tracks (with `trail`), zones, tripwires, entity occurrences (`first_seen`, `last_seen`, `sighting_count`, `max_confidence`, `name`, `category`), `zone_metrics`, `tripwire_counts`, `alerts`, and `recording_layers` flags.
- [x] **dashboard/services/stream_recording.py**: Delegate `_capture_step_snapshot` and `_persist_live_capture_run` to `live_recording_metadata.py` (shrinking file `< 310L`), add `record_layers: bool = True` to `start()`, add `needs_annotated_frames` property, and gate metadata buffering & `live_capture` persistence on `record_layers`.
- [x] **dashboard/services/stream_worker.py**: Gate `_encode_annotated_frame()` on `rec_needs_ann = bool(is_rec and getattr(recorder, "needs_annotated_frames", True))` instead of unconditional `is_rec`, and pass active scenario `zones`/`tripwires` into `recorder.write_frame(..., zones=..., tripwires=...)` (keeping `<= 285L`).
- [x] **dashboard/stream_manager.py** & **dashboard/routers/camera_recording.py**: Add `"trails": False` to `StreamManager._default_overlays()` and forward `record_layers` through `start_recording()` and `POST /api/cameras/{camera_id}/record/start`.
- [x] **dashboard/services/stream_telemetry.py**: Emit bounded pixel-space `trail` (last `<= 30` `[round(cx, 1), round(cy, 1)]` points from `trk.history`) in `_extract_track_telemetry()`.
- [x] **tests/test_step3_session4_trails_and_layers.py**: Add isolated backend unit & API tests covering all 4 `annotated` x `record_layers` combinations, rich `live_capture` report fields (`entities`, `zones`, `tripwires`, `alerts`, `recording_layers`), `StreamWorker` skipping annotated encode on raw-only recording, `/overlays` `trails` persistence, and telemetry `trail` serialization.
- [x] **Verifier (Milestone 1)**:
  - [x] `diagnose.py tests tests/test_step3_session4_trails_and_layers.py tests/test_step4_live_recording_handoff.py tests/test_step3_capture_only_deferred_queue.py tests/test_step2_session4_timestamps.py tests/test_modernization.py`
  - [x] `diagnose.py audit --path dashboard/schemas.py dashboard/schemas_recording.py dashboard/services/live_recording_metadata.py dashboard/services/stream_recording.py dashboard/services/stream_worker.py dashboard/services/stream_telemetry.py dashboard/routers/camera_recording.py --max-lines 350 --max-fn-lines 40`

---

## Milestone 2: Frontend BEV Minimap Trails, Overlay Controls & Recording Bar Decoupling

- [ ] **dashboard/static/js/bev_minimap.js**: Maintain bounded per-camera/per-track ground trail history (max 60 points, 15s TTL, `clearTrails(cameraId)`), project/append points on render, and draw trajectory polylines before entity dots when `opts.showTrails !== false`.
- [ ] **dashboard/static/js/overlay_control_bar.js** & **dashboard/static/js/overlay_layer_toolbar.js**: Add `trails` toggle to `LIVE_TOGGLES`, `SCRUBBER_FEATURE_TOGGLES`, and `OverlayLayerToolbar` fallback `FEATURE_TOGGLES`.
- [ ] **dashboard/static/js/unified_canvas_overlay.js**: Add `trails: false` to `DEFAULT_VISIBILITY`, implement `drawTrackTrail(ctx, track, transform, palette)`, and invoke it in `renderScene()` when `vis.trails` is true.
- [ ] **dashboard/static/js/scrubber_overlay_renderer.js**: When `vis.trails` is enabled and a track lacks precomputed `trail` points, synthesize a bounded rolling trail window from preceding layer frames before calling `UnifiedCanvasOverlay.renderScene()`.
- [ ] **dashboard/static/js/interactive_canvas.js**: Include `'trails'` in `readLiveOverlayVisibility()` line-neutrally (staying `< 240L`).
- [ ] **dashboard/templates/partials/camera_recording_bar.html** & **dashboard/static/js/camera_recording.js**: Add `#rec-layers-toggle` (`"Record Canvas Layers"`, checked by default), clarify `#rec-annotated-toggle` label (`"Burned HUD in MP4"`), send `record_layers` in `readRecordingOptions()`, and keep `camera_recording.js < 350L`.
- [ ] **tests/test_step4_overlay_bar_hud_and_multiview_ai.py** & **tests/test_step3_session4_trails_and_layers_frontend.py**: Update `LIVE_TOGGLES` count assertion (`10 -> 11`) and add Node VM tests covering `BEVMinimap` trail accumulation/pruning/clearing, `OverlayControlBar`/`OverlayLayerToolbar` `trails` toggles, `UnifiedCanvasOverlay.drawTrackTrail`, `ScrubberOverlayRenderer` rolling trail synthesis, and `camera_recording.js` decoupled checkboxes.
- [ ] **Verifier (Milestone 2)**:
  - [ ] `diagnose.py tests tests/test_step3_session4_trails_and_layers.py tests/test_step3_session4_trails_and_layers_frontend.py tests/test_step4_overlay_bar_hud_and_multiview_ai.py tests/test_camera_recording_ui.py`
  - [ ] `diagnose.py audit --path dashboard/static/js/bev_minimap.js dashboard/static/js/overlay_control_bar.js dashboard/static/js/overlay_layer_toolbar.js dashboard/static/js/unified_canvas_overlay.js dashboard/static/js/scrubber_overlay_renderer.js dashboard/static/js/interactive_canvas.js dashboard/static/js/camera_recording.js dashboard/templates/partials/camera_recording_bar.html --max-lines 350 --max-fn-lines 40`

---

## Milestone 3: Sign-Off, Docs & Review Gate Handoff

- [ ] **docs/architecture/CURRENT_ARCHITECTURE.md** & **changelog**: Document BEV/overlay trails contract (`OBS-125`) and decoupled `annotated` vs `record_layers` live recording metadata contract (`OBS-126`), and record milestone via `diagnose.py changelog add`.
- [ ] **Verifier (Milestone 3)**:
  - [ ] `diagnose.py probe run reversible_review_and_minimap_probe`
  - [ ] `diagnose.py probe run video_studio_contract_probe`
  - [ ] `diagnose.py surface --verify --strict`
  - [ ] Full suite: `MPLBACKEND=Agg python -m unittest discover tests`
  - [ ] Fast Mini-CI: `python scripts/mini_ci.py --fast`
