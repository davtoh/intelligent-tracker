# Intelligent Tracker — Current Architecture & Alignment Audit

> **Snapshot Basis**: Branch `feature/debug-session-6-perf-improvements-regress-audit` (`HEAD` `a23b280`; post-Session 7 Steps 1–3, Session 8 M1–M3, and regress-audit follow-ups M1–M14; `ADR-27`).
> **Measured Static & Test Baseline**:
> - `diagnose.py arch-map` = `532` files (`102,596` lines), `0` upward imports from `intelligent_tracker/` to `dashboard/` or `scripts/`; `1` legacy hard ceiling (`intelligent_tracker/high_objects.py` `523L`).
> - `diagnose.py surface --verify` = `0` mismatches (`182` API routes, `22` HTML / `603` IDs, `110` JS / `1,328` globals, `34` CSS / `0` `!important`, `0` dead buttons/labels).
> - `diagnose.py scan --path intelligent_tracker dashboard scripts` = `0` active defects (`0` tactical, `0` architectural; `135` resolved, `67` dismissed).
> - Probes & traces: not re-run in this documentation sync (`RA-10`).
> **Reference Target**: [Ideal World Architecture & Target Blueprint](IDEAL_WORLD_ARCHITECTURE.md) (`ADRs 01–27`, Layers 1–5).

### Pre-Run Verification One-Liners

```bash
MPLBACKEND=Agg python -m unittest discover tests
python -m sphinx -W --keep-going documentation/ documentation/_build/html/
python skills/system-diagnostics/scripts/diagnose.py arch-map --path .
```

---

## 1. Executive Alignment Verdict vs. `IDEAL_WORLD_ARCHITECTURE.md`

- **Structural Convergence (~93% across ADRs 01–12 / Layers 1–5)** vs. **Operational End-to-End Parity (~65%)**: Static diagnostics report `0` surface mismatches and `0` active `scan` defects, yet real-world usage and cross-layer verification uncovered **21 active integration-seam bugs (`BUG-10`..`BUG-30`, including 7 P0s)**. The previous roadmap built individual features that break where layers meet: YAML vs. Python defaults (`BUG-10`, `BUG-11`), stale replay caches (`BUG-12`), `EventBus` shadowing SQLite alerts (`BUG-13`), missing cross-page navigation/source state (`BUG-14`), Studio drag-to-`PUT` geometry rollbacks (`BUG-15`), and missing video-enrollment sightings (`BUG-16`). *Note: Prior audit IDs `BUG-01`..`BUG-09` are resolved or superseded by `BUG-10`..`BUG-30` below.*

| ADR / Layer | Target Blueprint | Current Branch Status | What Is Genuinely Achieved | Remaining Drift / Gaps |
| :--- | :--- | :--- | :--- | :--- |
| **ADR-01: Unified Core Engine** | Single `PipelineEngine` + `FrameProcessor` for CLI & Dashboard | **Achieved (Legacy Forms Kept)** | CLI (`pipeline_builder.py`, `runner.py`), Dashboard (`pipeline_factory.py`), and `VideoIndexer` share `PipelineEngine`; `pyproject.toml` defines all 3 `console_scripts`. | `cli/runner.py:27` & `interactive.py:274` retain legacy `--gui forms` (`high_objects.py`, `523L`). |
| **ADR-02: Scoped `WorldGraph`** | Scoped `WorldGraph`, reactive rules, `CARRIES`/`OWNED_BY` | **Achieved (`WorldPolicy` & Classes Gap)** | `CameraPool` shares `EventBus` into `WorldGraph`; opt-in `alert_demo.yaml` isolated; `OwnershipAssociationEngine` (`world/ownership.py`) wired. | `WorldPolicy` (`world/nodes.py:182-198`) lacks CRUD/readers; wiped detector `classes` omit bag labels so ownership rarely fires (`BUG-23`). |
| **ADR-03 & ADR-10/13/16/19: `DualModel` Re-ID, Provenance & Review** | Single `ReidProfile` SSOT, cropped sightings, reversible review | **Broken (`BUG-10`, `BUG-16`, `BUG-24`)** | `EventFTSIndex`, `ConfidenceEngine`, `WorldQueryEngine`, auto-sighting crops in `replay_pipeline_probe`, and `VideoRunRelabelService` exist. | `configs/default.yaml:26-28` & `demo.yaml:26-28` force `reid.model: "color"` while `signature_repo.py:180-181` silently skips dim mismatches (`BUG-10`); `stream_telemetry.py:61-77` drops `entity_id`; video enrollments/relabels write zero `sightings` (`BUG-16`); review lacks undo and unknown queueing (`BUG-24`). |
| **ADR-04 & ADR-20: `arch-map`, Modularity & Seam Gates** | `< 350L`/file (`< 500L` hard), `<= 12` methods/class, clean probes | **Partial (`mypy`, Budgets & `INFRA` Blind Spot)** | `0` upward imports, `0` CSS `!important`, `0` active `scan` defects, `Depends(get_db)`, all 14 `*_repo.py` call `rollback()`. | `high_objects.py` (`523L`), 6 WARN files (`roi_recognition_service.py` `354L`, `routers/rsac.py` `360L`, etc.), `mypy` (`171+172+1`); `spa_nine_tab_cdp_probe` empty sweep (`cdp_exit_code: 1`) went undetected as `INFRA_UNAVAILABLE`. |
| **ADR-05 & ADR-11/15/18: Modals, Navigation & Tag UX** | `SourceRef` navigation, auto-fit modals, multi-box picker, `MediaEmptyState` | **Broken at Seams (`BUG-14`, `BUG-19`..`BUG-22`)** | `OverlayControlBar`, `UnifiedCanvasOverlay`, `MediaEmptyState`, `CategoryBadgeManager`, and Two-State `#modal-tag-entity` exist. | No `App.navigate(tab, SourceRef)` or full `switchCamera` sync (`BUG-14`); `.modal-lg` `@container` + `1fr 1fr` squeezes layout (`BUG-20`); enrollment grabs black frame on `loadedmetadata` (`BUG-19`); `STANDBY_POSTER_SVG` uses invalid `&bull;` (`BUG-21`); single hit-test (`BUG-22`). |
| **ADR-06, ADR-07 & ADR-17: Clocks, Detector Config, Replay & Tracking** | Deep-merged config, agnostic NMS, matching replay, SORT+hysteresis | **Partial (`BUG-11`, `BUG-12`, `BUG-18`, `BUG-23`, `BUG-29`)** | 3/4 `BUG-08` items fixed (`CameraConfigStore` I/O, pool locks, `create_video_indexer` singletons); `TRC-015`/`TRC-017` code-guarded. | Shallow config merge wipes `classes` + `None` cannot clear (`BUG-11`); `OnnxDetector` lacks cross-class NMS (`BUG-18`); live video feeds replay mismatched `video_runs` (`BUG-12`); default `centroid` + non-sticky `entity_id` (`BUG-23`); `async_inference_worker.py:151-155` wall-clock leak (`BUG-29`). |
| **ADR-09, ADR-12 & ADR-14/15: Traceability, SQLite Alerts & `#studio`** | SQLite alert SSOT, filtered `#timeline`, working drag-`PUT` `#studio` | **Partial (`BUG-13`, `BUG-15`, `BUG-17`, `BUG-25`..`BUG-28`, `BUG-30`)** | `#timeline` `count_sightings` total works; `PUT` scenario backend & interactive minimap exist; `events_admin` CSV/JSON export works. | `EventBus` shadows SQLite rows in `alerts_query_service.py:109-116` (`BUG-13`); dragged shapes snap back via `b[1][1]` typo + canvas-only `mouseup` + skipped YAML sync 404 (`BUG-15`); timeline drops `startTime`/`endTime` & races filters (`BUG-17`); minimap/BEV, `#analytics` camera select, connection pill, and provenance gaps (`BUG-25`..`BUG-30`). |

---

## 2. Current Layered Architecture & Actual Runtime Data Flow

Dependencies flow strictly downward (`dashboard/` and `intelligent_tracker/cli/` -> `intelligent_tracker/`): `arch-map` confirms **0** upward imports from `intelligent_tracker/` into `dashboard/` or `scripts/`.

```mermaid
flowchart TD
    subgraph L5["Layer 5: Thin Adapters (dashboard/ & intelligent_tracker/cli/)"]
        SPA["SPA Dashboard (index.html + 9 tabs, UnifiedCanvasOverlay, OverlayControlBar, GridTileOverlay, ScrubberTimelineSlider, WorldTacticalMinimap)"]
        Routers["17 Domain APIRouters + app.py (127 routes, /ws/multiview, /ws/{id}, /stream/{id})"]
        CLI["CLI Adapters (cli/runner.py, cli/ctl.py, cli/ask.py, cli/ctl_world.py, cli/ctl_record.py)"]
    end

    subgraph L4["Layer 4: Orchestration, Scheduling & Execution"]
        Pool["CameraPool -> CameraConfigStore + StreamPoolCoordinator + ProcessingModeService"]
        SW["StreamWorker -> AsyncInferenceWorker + StreamRecordingController + FrameOverlayRenderer"]
        Replay["CachedReplayProvider (run_reid=False) -> FileDetectionReplayProvider + evaluate_tracks_governance"]
        PE["PipelineEngine -> PipelineConfig + PipelineBundle + FrameProcessor.step()"]
        Bus["Pool-Shared EventBus + AlertRuleEngine + EventFTSIndex"]
    end

    subgraph L3["Layer 3: Scoped World Graph"]
        WG["Pool WorldGraph (Shared EventBus, CameraNode, ZoneNode, TripwireNode, WorldEntity, CARRIES/OWNED_BY)"]
        Bridge["WorldEntityBridge + GlobalCoordinateMapper + OwnershipAssociationEngine + WorldRuleEngine"]
    end

    subgraph L2["Layer 2: Identity, Learning & Semantic Memory"]
        ID["ReID (Color 384D default vs DualModel 2560D enroll), GalleryMatcher + TrackFeatureBuffer, NegativeExemplars, RSACManager"]
        Mem["Pool-Shared ConfidenceEngine + EventFTSIndex (FTS5) + WorldQueryEngine (Local / Gemini)"]
    end

    subgraph L1["Layer 1: Persistence & Hardware"]
        DB["TrackerDB (14 Repository Mixins w/ rollback + SQLiteConnectionCoordinator WAL/RLock)"]
        CV["VideoSource (CaptureLifecycleMixin + CaptureWorkerMixin + CaptureReadGuard), Detectors, SORT/Centroid (1.5s coast)"]
    end

    SPA -->|"HTTP / WS / MJPEG"| Routers
    Routers --> Pool
    Routers --> Mem
    Pool -->|"Lock-Free Mode Snapshot"| SW
    SW -->|"/ws/multiview ThumbnailCache + Telemetry JSON"| Routers
    SW -->|"Unix Epoch time.time() + Monotonic Pacing"| PE
    SW -->|"zero-GPU replay (stale detections cache)"| Replay
    CLI --> PE
    PE -->|"Isolated Rescale Copy (1280px)"| CV
    PE --> Bus
    PE --> Bridge
    Replay -->|"sync_world_bridge (0 Re-ID)"| Bridge
    Bridge --> WG
    WG --> Bus
    PE --> ID
    ID -->|"Shared Pool Confidence + Unix Epoch"| Mem
    ID --> DB
    Mem --> DB
```

---

## 3. Measured Package Footprint, Modularity Debt & CLI <-> Dashboard Parity

### Directory Footprint (`diagnose.py arch-map`)

| Directory | Files | Lines | Primary Ownership |
| :--- | ---: | ---: | :--- |
| `.` | 2 | 161 | `main.py`, `setup.py` (`pyproject.toml` also at root) |
| `dashboard` | 188 | 37,522 | FastAPI app (`app.py`, `dependencies.py`), 19 routers (`routers/`), orchestration/replay/multiview (`services/`), modular SPA (`static/js/`, `static/css/`, `static/partials/`) |
| `documentation` | 1 | 180 | Sphinx `.rst` docs & `conf.py` |
| `intelligent_tracker` | 195 | 33,476 | Core CV (`detectors/`, `tracker/`, `reid/`, `matching/`, `geometry/`), `pipeline/`, `world/`, `memory/`, `events/`, `analytics/`, `repositories/`, `video/`, `cli/` |
| `scripts` | 6 | 836 | `run_dashboard.py`, `stream_ctl.py`, `cdp_inspect.py`, `diagnostics.py`, `download_models.py`, `camera_manager.py` |
| **Total** | **392** | **72,175** | **138 API route decorators across 19 routers + `dashboard/app.py`** |

### Remaining Modularity Budget Overruns

- **Hard Ceiling (`>= 500L`) — 1 legacy file**: `intelligent_tracker/high_objects.py` (`523` lines; `Scene` `25` methods).
- **Soft Warning (`350–499L`) — 7 files**: `dashboard/static/js/video_library.js` (`471`), `intelligent_tracker/interactive.py` (`451`), `scripts/cdp_inspect.py` (`436`), `intelligent_tracker/rsac.py` (`402`), `dashboard/routers/rsac.py` (`353`), `dashboard/static/app.js` (`353`), `dashboard/dependencies.py` (`351`).
- **Near-Ceiling Targets (`<= 350L` / strict caps — DO NOT EXPAND)**: `dashboard/dependencies.py` (`348L`), `dashboard/static/studio.js` (`347L`), `dashboard/static/js/live_player.js` (`347L`), `dashboard/static/js/universal_enrollment.js` (`347L`), `dashboard/static/js/gallery_timeline.js` (`343L`), `intelligent_tracker/detectors/onnx_detector.py` (`342L`), `dashboard/static/js/camera_ai_config.js` (`279L` vs `< 280L`), `dashboard/static/partials/modals/camera_modals.html` (`238L` vs `< 240L`), `intelligent_tracker/scenario_storage.py` (`236L` vs `< 240L`), `dashboard/static/js/interactive_canvas.js` (`236L` vs `< 240L`), `dashboard/static/partials/modals/entity_modals.html` (`219L` vs `< 240L`), `dashboard/static/index.html` (`171L` vs `< 180L`).
- **Heavy Classes (`>= 11` methods or `> 300L`) — 8 flagged**: `Scene` (`25`m, `269L`, `high_objects.py`), `TailItem` (`20`m, `172L`, `core/tails.py`), `Group` (`19`m, `149L`, `core/groups.py`), `EventFigure` (`19`m, `164L`, `forms.py`), `GroupMutationMixin` (`15`m, `164L`, `core/group_mutations.py`), `RSACManager` (`14`m, `211L`, `rsac.py`), `SpatialMixin` (`12`m, `302L`, `repositories/spatial_repo.py`), `WorldEntityBridge` (`11`m, `322L`, `world/entity_bridge.py`). *(Also at 12-method ceiling: `VideoIndexer`, `RoiRecognitionService`, `StreamManager`.)*
- **Functions `> 40L` — 52 flagged**: Top offenders include `run_interactive_app` (`151L`, `interactive.py:274`), `apply_windows_iocp_patch` (`129L`, `dashboard/services/windows_resilience.py:31`), `main_async` (`111L`, `scripts/cdp_inspect.py:302`), `setup_event_pipeline` (`109L`, `intelligent_tracker/events/pipeline.py:12`), `build_generic_audit_js` (`100L`, `scripts/cdp_inspect.py:143`), `cnt_intersection` (`91L`, `intelligent_tracker/geometry/intersections.py:171`), `transcode_to_h264_async` (`84L`, `dashboard/services/video_transcoder.py:258`), `generate_poly_indexes` (`83L`, `intelligent_tracker/geometry/indexing.py:12`), `object_hook_DEVJSONDecoder` (`81L`, `intelligent_tracker/persistence.py:130`), and `evaluate` (`80L`, `intelligent_tracker/events/rules.py:142`), plus `42` more.
- **Unused Imports**: `dashboard/routers/rsac.py` (`dashboard.routers.categories.create_custom_category`) and `intelligent_tracker/video/_capture_guard_worker.py` (`typing.Tuple`).

### CLI <-> Dashboard Operator Parity Matrix (9 Domains)

| Operational Domain | Dashboard Router(s) | CLI Surface (`ctl.py` / `runner.py` / Tools) | Remaining Parity Gaps |
| :--- | :--- | :--- | :--- |
| **Live Pipeline & Benchmark** | `streaming.py` (2), `cameras.py` | `runner.py` (`--source`, `--detector`, `--tracker`, `--reid`, `--governance`, `--headless`, `--benchmark`) | Covered locally; `interactive.py` keeps legacy `--gui forms` loop. |
| **WorldGraph & Semantic Q&A** | `world.py` (5) | `ctl.py ask` / `ask.py`, `ctl.py world [summary\|entities\|snapshot]` | Missing CLI parity for `/api/world/confidence/{id}`, `/api/world/timeline`, and `WorldPolicy` CRUD. |
| **Models & Diagnostics** | `system.py` (11), `camera_diagnostics.py` (5) | `ctl.py models [status\|verify\|download]`, `ctl.py stats/list/evict/prune/history/metrics`, `camera_tool.py` | Missing remote `ctl` parity for `/api/cameras/{id}/diagnostics`, `/probe`, `/release`, and traces. |
| **Camera Recording** | `camera_recording.py` (3) | `ctl.py record [start\|stop\|status]` (`ctl_record.py`) | Full remote parity (`ctl_record.py` still defaults `--camera-id` to `"cam_01"`). |
| **Backup & Restore** | `system.py` (`/api/backup/*`) | `intelligent_tracker/backup.py` (`--export`, `--import`, `--info`) | Local parity; no remote `ctl backup` subcommand. |
| **Batch Video Indexing** | `videos.py` (6), `video_jobs.py` (13) | `intelligent_tracker/batch.py`, `batch_reporting.py` | No CLI parity for transcoding, async job queue, report delete, or `--scenario-camera-id`. |
| **Camera Pool CRUD & Modes** | `cameras.py` (17), `processing_mode.py` (2) | `ctl.py list` (read-only), `camera_tool.py` (local HW only) | Zero CLI parity for camera `add`/`update`/`delete`/`toggle`/`retry`/`discover`/`overlays` or `processing-mode`. |
| **Scenarios, Topology & Journeys** | `scenarios.py` (13), `topology.py` (10) | `interactive.py` (local draw without DB/YAML save) | Zero CLI parity for zones, tripwires, homography CRUD, topology links, `world-map`, or `/api/journey/*`. |
| **Entities, Tagging, RSAC & Review** | `analytics.py` (11), `tagging.py` (5), `rsac.py` (15), `review.py` (6), `categories.py` (5), `categories_and_collision.py` (2), `events_admin.py` (5) | `interactive.py` / `display.py` (local `db.enroll_entity` only) | Zero CLI parity for review queue, RSAC rules/categories, alerts ack/delete/export, or ROI tagging. |

---

## 4. Verified Remediations Genuinely Landed (`49e508b`)

The following items from `.TODO/reid_unification_traceability_and_studio_ux_master_roadmap.md` are verified working on `HEAD` (`BUG-01`..`BUG-09` from the prior audit are resolved or superseded by `BUG-10`..`BUG-30` below):

1. **Timeline `count_sightings` Total**: `GET /sightings?paginated=true` computes total counts via `db.count_sightings` (`analytics_query_service.py:184`, `gallery_timeline.js:233-244`) when `paginated=true`.
2. **Dynamic Category Registry SSOT & Opt-In Demo**: `custom_categories` and `/api/rsac/categories` (`dashboard/routers/categories.py`) unify category validation/presets cleanly, and `configs/alert_demo.yaml` (`restricted_vault`) loads strictly on `--demo` / `IT_LOAD_DEMO_SCENARIOS=1`.
3. **Scenario `PUT` Editing Backend**: `PUT /api/scenarios/zones/{camera_id}/{zone_id}` and `/tripwires/{camera_id}/{tripwire_id}` (`scenarios.py:315-339`) update existing DB-backed zones/tripwires in place.
4. **Auto-Sighting Crop Persistence**: `emit_periodic_sighting()` writes bounded crops in isolated pipeline execution (`replay_pipeline_probe` `auto_sighting_crop_persisted: True`).
5. **`create_video_indexer` Shared Singletons & Concurrency Hardening**: `video_analytics_service.py:150-194` wires shared `confidence_engine`/`world_graph`; `camera_config_store.py:88-123` & `camera_source_bootstrap.py:179-187` perform JSON I/O outside `pool._lock`; `camera_pool.py:174-179` & `camera_pool_queries.py:47-83` eliminate nested pool/health locks; `TRC-015` (`async_inference_worker.py:126-127,202`) & `TRC-017` (`camera_config_store.py:69-77`) are guarded in code.

---

## 5. Historical Integration Seam & UX Bug Catalog (`BUG-10`..`BUG-30` — Resolved)

> **Resolution Status**: All 21 integration-seam bugs (`BUG-10`..`BUG-30`, originally audited at `49e508b`) have been **resolved and verified** across Steps 1–4 of `.TODO/integration_seams_entity_persistence_master_roadmap.md` (`ADR-13`..`ADR-20`; see §7 below for completed contracts). Active post-Session 4 and Session 5 contracts are tracked in §13.

---

## 6. Why Bugs Slipped Past Existing Tooling — & Exact Enhancements

| Blind Spot Class | Bugs Missed | Why Existing Checks Missed It | Planned Tool / Probe Upgrade |
| :--- | :--- | :--- | :--- |
| **Real config files never loaded** | `BUG-10`, `BUG-11` | Tests pass inline config dicts bypassing `configs/default.yaml` & `cameras.json` merge. | Add workspace `effective_config_probe` booting from copies of real `configs/*.yaml` + `cameras.json`; assert Re-ID dim equals gallery dim and `classes != None`. |
| **Silent shape-skip `continue`** | `BUG-10` | `signature_repo.py:180-181` silently skips mismatched dims with zero logs or counters. | Add `scan` AST rule flagging shape/dim-guarded `continue` without logging/metric + `GET /api/system/gallery-health`. |
| **Mocked `window.App` / `fetch` in Node VM** | `BUG-14`, `BUG-15`, `BUG-17` | Node VM tests stub `window.App.switchCamera`, `fetch`, and canvas DOM. | Add `deep_link_navigation_probe` (CDP) clicking Live/Studio/Timeline jump buttons and asserting camera select, stream `src`, and URL hash sync. |
| **Editor methods called directly** | `BUG-15` | Shape-editor tests invoke `onMouseDown/Move/Up` directly with mocked `fetch({ok:true})`. | Add `studio_drag_put_probe` performing real canvas drag + `PUT` + re-fetch against a temp SQLite DB. |
| **Empty `EventBus` in tests** | `BUG-13` | `test_step3_alerts_backend.py` sets `stream_manager=None`, hiding bus-vs-DB shadowing. | Add `alerts_store_probe` seeding both `EventBus` and SQLite and asserting `ack`/`clear`/`delete` update `GET /events`. |
| **CDP infra failure counted as probe result** | `spa_nine_tab_cdp_probe` (`0` tabs, 16 false failures) | `probe_runner` & `spa_nine_tab_cdp_probe` treat `cdp_exit_code=1` + `sweep={}` like normal probe results. | Upgrade `probe_runner.py` to emit `INFRA_UNAVAILABLE` and reject empty sweeps; `plan_engine verify` rejects non-passing probes. |
| **Short data & default viewport** | `BUG-20` | `audit_layout.js` checks `scrollWidth` at one viewport with short text (`Cam1`). | Extend `audit_layout.js` + `cdp_inspect.py` with child-box-outside-parent overflow checks across `960`/`1280`/`1920` viewports and long `<option>` strings. |
| **No `data:image` decode or pixel luminance check** | `BUG-19`, `BUG-21` | `audit_layout.js` checks only initial `<img>` `naturalWidth > 0`. | Add `data:image/svg+xml` XML decode verification and first-frame enrollment canvas luminance check. |
| **No provenance or jump contract** | `BUG-16`, `BUG-17`, `BUG-30` | No schema or surface rule checks `SourceRef` carry-through on produced artifacts or jump buttons. | Add `sightings_provenance_probe` + `surface_contracts.py` fetch-method parity and `App.navigate` jump-button verification. |

---

## 7. Integration Seams & Entity Persistence Master Roadmap Completion (`BUG-10`..`BUG-30`)

All 4 steps of `.TODO/integration_seams_entity_persistence_master_roadmap.md` (`ADR-13`..`ADR-20`) are implemented, including Step 4 (`step_4_reversible_review_and_studio_ux.md`):

- **Reversible `review_decisions` Audit Trail (`PRAGMA user_version = 5`, `ADR-19`, `BUG-24`)**: `intelligent_tracker/repositories/review_schema.py`, `review_decision_repo.py` (`ReviewDecisionMixin`), `dashboard/services/reversible_review_service.py`, `dashboard/schemas_review.py`, and `dashboard/routers/review.py` / `tagging.py` (`/api/review/decisions`, `/undo`, `/report-wrong`, `/api/tag/correct`).
- **Recurring Unknowns & Timeline/Tag UX (`BUG-24`)**: `ActiveLearningTriage(unknown_min_dwell_sec=3.0)`, `_gallery_matching.py`, `video_scenario_reeval_service.py`, `tag_modal_state.js`, `tag_feedback_actions.js`, and `review_undo_and_flag.js`.
- **Studio Minimap Zoom/Fit/Pan, 4-Point BEV Quad & `< 260L` Split (`BUG-25`)**: `dashboard/static/js/studio_media.js` split from `studio_canvas.js` (`< 260L`), `world_minimap.js`, and `world_minimap_interactions.js`.
- **Journey, Analytics & Snapshot Overlay Isolation (`ADRs 09, 12`)**: `journey_search.js` empty-prefix suggestions, `analytics_flow_helpers.py` (`zone_id`, `event_type`, `page`, `page_size`, `video:<filename>`), and `dashboard/static/js/snapshot_modal_overlay.js` (`ResizeObserver` + `#timeline` reset).
- **Seam Probe**: `.diagnostics/probes/reversible_review_and_minimap_probe.py` alongside the 9 workspace seam probes.

---

## 8. Debug Observation Connector (Tier A Adapted)

The dashboard implements the app side of the `system-diagnostics` **Debug Observation Connector (Wire Contract v1)** using **Tier A (Adapted)**:

- **Flag & Loopback Gate**: Routes under `/api/diagnostics/*` are registered in `dashboard/app.py` (`register_observation_routes(application)`) via `dashboard/services/diagnostic_bridge.py` **only** when `FRONTIER_DEBUG_OBSERVATIONS=1` (off by default; all routes return `404` when disabled). Non-loopback clients (`host` not in `127.0.0.1` / `::1`) receive `403`, and every response carries `X-Diagnostics-Contract: 1`.
- **Contract Routes**: `GET /api/diagnostics/health`, `POST /api/diagnostics/observation` (with `?dry_run=1`, route-aware `64 KB` default cap / `8 MiB` cap for `POST /observations/{id}/screenshot` and `POST /observations/import`, server-side redaction of `value`/`password`/`authorization`/`cookie`, and SHA-256 fingerprint deduplication), `GET /api/diagnostics/observations`, `GET /api/diagnostics/observations/{id_or_fingerprint}`, and `GET /api/diagnostics/hud.js` (`Cache-Control: no-store`).
- **HUD Workflow & Trace Correlation**: When `FRONTIER_DEBUG_OBSERVATIONS=1`, `dashboard/static/index.html` injects the dev-only HUD overlay (`/api/diagnostics/hud.js`) without adding a new dashboard component. While recording, the HUD attaches `X-Debug-Recording-Id` to `fetch`/XHR calls; `DiagnosticTraceMiddleware` copies validated values into `capture_runtime_exception(..., context={"recording_id": ...})`.
- **Known Limits (Contract v1)**: Live WebSocket frames (`dashboard/routers/multiview.py`, `/ws/{camera_id}`) are not recorded by the HUD, and WebSocket-handler exceptions are not stamped with `recording_id` (Starlette `BaseHTTPMiddleware` intercepts HTTP only).
- **Local Isolation, Migration & Probe**: Observations live strictly on the local machine under `.diagnostics/` (gitignored via `.diagnostics/.gitignore`). Legacy observations in `data/debug_session/events.jsonl` migrate idempotently via `scripts/debug_inspect.py --migrate-observations`, and `.diagnostics/probes/debug_session.py` surfaces `open_observations_count` with `status: "warning"` whenever active `OBS-XXX` items await triage.
- **Triage & Audit Commands**:
  - `diagnose.py observations list` / `show <OBS-ID>` / `pull --url http://127.0.0.1:<port>`
  - `diagnose.py observations triage --id <OBS-ID> --root-cause "..." --missed-by ... --guard "..."`
  - `diagnose.py observations resolve --id <OBS-ID> --resolution "..." --commit <sha>`
  - `diagnose.py observations verify-connector --url http://127.0.0.1:<port>`
  - `diagnose.py brief --run-probes --pull http://127.0.0.1:<port>`


---

## 9. Observation-Driven Runtime & UX Audit (`OBS-001`–`OBS-022`)

> **Audit Basis**: `21` active Debug HUD observations triaged into `.TODO/runtime_ux_and_reid_parity_master_roadmap.md` (`ADR-21`, Steps 1–4) and standalone `.TODO/debug_hud_trace_chips_export_and_dirty_state_plan.md` (`system-diagnostics` HUD).

### Verified `P0`–`P2` Findings (`OBS-001`–`OBS-022`)
| Sev | ID(s) | Area & Verified Root Cause | Remediation Plan |
| :--- | :--- | :--- | :--- |
| **P0** | `OBS-014` | `dashboard/static/app.js:293` binds `.nav-tab` clicks to private `switchTab` bypassing `nav_tabs_manager.js:72-86` (`window.switchTab`), so `'tab-changed'` never fires and `studio_media.js:112-118` stays unattached on `#studio`. | Step 1 |
| **P0** | `OBS-002` | `dashboard/stream_manager.py:187-200` (`_resume_video_source`) never clears `_is_hibernating`; `camera_grid.js:63-86` reuses stale `activeCameras`; `frame_surface.js:95` & `grid_tile_overlay.js:122-142` never update `.tile-status-badge`. | Step 1 |
| **P0** | `OBS-001` | `scrubber_overlay.js:250-313` calls `syncCanvasDpr` without `{responsive: true}` in rAF; `scrubber_timeline_slider.js:90-93` writes `localStorage` synchronously every `timeupdate`; `BaseHTTPMiddleware` wraps range chunks with no stall recovery. | Step 1 |
| **P0** | `OBS-019` | `interactive_canvas.js:219` passes `naturalWidth/Height` instead of `sourceRes` to `RoiDrawTagger`; `tag_track_queue.js:106-115` lacks per-item frozen `cropBase64` & suppressed IDs and re-crops old `bbox` against advancing `_latest_raw_frame`. | Step 1 |
| **P0** | `OBS-005`–`007` | `MockDetector` (`mock_detector.py:36-61`) ignores `SyntheticFrameGenerator` `P1`/`P2` (`synthetic.py:44-59`); `yolov8` detects `0` COCO objects on solid rectangles; `video_analytics_service.py:309-313` omits `tracked_categories` from `config_meta`. | Step 2 |
| **P1** | `OBS-004`, `010`, `018` | `universal_enrollment.js:274` lacks `GalleryTimeline` fallback/`await`/filter reset; ROI `mouseup` skips `/api/enroll/check-collision`; `camera_pool_queries.py:60-83` omits `tracked_categories`/`agnostic_nms` from `GET /api/cameras`. | Step 2 |
| **P1** | `OBS-008`, `009`, `016`, `017` | `UnifiedCanvasOverlay.drawTripwires` & `StudioShapeEditor` lack `IN`/`OUT` labels and `pt1<->pt2` flip handle; batch runs without a scenario write `camera_id="offline_video"` (`video_analytics_service.py:140`); Windows device-index / `hikvision` exclusion & `/api/cameras/test` source short-circuit drift (`camera_diagnostics.py:187-214`). | Step 3 |
| **P1** | `OBS-011`–`013`, `015` | `app.js:240-243` & `telemetry.js:179-193` leave stale `.truncate-trigger` / `data-full-text` on `#connection-status-text`; flex/select overflow regressions on `.upload-status-hint`, `#analytics-source-select`, and `.review-card` (`.review-meta` missing `min-width: 0`). | Step 4 |
| **P2** | `OBS-020`–`022` | `system-diagnostics` Debug HUD: `LIST_FIELDS` omits trace fields (`observation_routes.py:36-51`), `openInComposer` clears `H.finished`, no drawer export/import, and collapsed cards omit unsaved `dirty` badge. | HUD Plan |
| **P2** | Arch Hygiene | `async_inference_worker.py:264-265` residual monotonic->`wall_ts` fallback when `wall_now is None`; `WorldPolicy` (`world/nodes.py:181-198`) unwired; `app.js` (`353L`), `routers/rsac.py` (`353L`), `dependencies.py` (`351L`). | Steps 1 & 3 |

### Tooling Blind-Spot Matrix
- **Tab-click lifecycle vs. hash-boot (`OBS-014`)**: Upgrade `deep_link_navigation_probe` to reload `#live`, click `.nav-tab` for `#studio`, and assert attached media; add JS AST check flagging local `switchTab(` calls when `window.switchTab` is wrapped.
- **Multiview grid wake (`OBS-002`)**: Add `multiview_grid_wake_probe` booting `focus_only` -> subscribing `2x2` -> asserting `_is_hibernating is False` and `source_status == "online"`.
- **Synthetic Re-ID & batch provenance (`OBS-005`–`007`, `016`)**: Extend `replay_pipeline_probe` (enrolled `P1` matches synthetic live track) and `video_studio_contract_probe` (`video:<filename>` review provenance, `config_meta.tracked_categories`).
- **Stateful UI & long-fixture CDP (`OBS-001`, `004`, `010`–`015`, `019`)**: Add Node VM tests for `TagTrackQueue` Next/Prev retention and `TextTruncationManager.clear()`, JS AST rules for `syncCanvasDpr` in rAF and `localStorage` in `timeupdate`, and `60+` char filename fixtures in `spa_nine_tab_cdp_probe`.

---

## 10. Post-`251471c` Runtime, Studio, Alerts & Recording Audit (`OBS-023`–`OBS-048`, `DBG-01`–`DBG-04`)

> **Audit Basis**: All 4 milestones of `.TODO/runtime_ux_and_reid_parity_master_roadmap.md` (`2622156`–`251471c`) completed (`OBS-001`–`OBS-019` resolved; `12/13` probes passing). Live testing logged `26` new observations (`OBS-023`–`OBS-048`, triaged in `.diagnostics/observation_catalog.json`) plus `4` backend runtime defects (`DBG-01`–`DBG-04`), scheduled into `.TODO/tracking_studio_alerts_and_recording_parity_master_roadmap.md` (`ADRs 22–23`, Steps 1–4) and standalone `.TODO/debug_hud_picker_filter_sort_and_drag_plan.md` (`system-diagnostics` HUD).

### Verified `P0`–`P2` Catalog (`OBS-023`–`OBS-048` + `DBG-01`–`DBG-04`)
| Sev | ID(s) | Area & Verified Root Cause | Target Step |
| :--- | :--- | :--- | :--- |
| **P0** | `DBG-01`, `OBS-036` | `post_detection_governance.py:69` passes `track_id=tid` to `MultiCameraHandoffCoordinator.record_zone_exit()` (`handoff.py:66-71`) causing `1,939` `TypeError` crashes; `camera_ai_config.js:120-124,197-198` matches `.btn-cat-chip`/`.btn-gallery-ent-chip` via `.btn-tag-preset:not([data-target])`. | Step 1 |
| **P0** | `DBG-02` | `intelligent_tracker/reid/profile.py:10,39` hardcodes `CANONICAL_REID_DIM = 608` while `DualModelFeatureExtractor` (`dual.py:39-62`) outputs `2560` dims (`512+2048`), causing `gallery_reembed.py:42-61` to fail `4/4` valid signatures at boot. | Step 1 |
| **P0** | `OBS-047`, `OBS-036` | `SortTracker` (`sort.py:94-99,121-141,202`) uses IoU-only `0.30` matching (`confirmed_only=False` at `frame_processor.py:234`) and serializes `1.5s` coasting boxes (`stream_telemetry.py:56-85`), spawning trailing boxes at `8 FPS` and resetting `track_id` before `K=3` Re-ID. | Step 1 |
| **P0** | `OBS-040` | `GalleryMatcher.match_tracks()` (`gallery.py:266-270`) and `IdentityHysteresisTracker` (`identity_hysteresis.py:37`) match greedily without per-frame 1-to-1 entity exclusion, letting two concurrent tracks bind `"Samir"`. | Step 1 |
| **P0** | `OBS-028`, `OBS-029` | `studio_media.js:117-125` omits `?annotated=false` on `/stream/{id}` (burning legacy boxes); `studio.js:56-63` lacks a live telemetry redraw loop and calls undefined `ScrubberOverlay.getCurrentTracks()`. | Step 1 |
| **P0** | `OBS-035` | `analytics_drilldown.js:127-132` sends float epochs compared as strings against UTC `YYYY-MM-DD HH:MM:SS` in `sightings_query_helpers.py:37-42`; `gallery_timeline.js:13-15` retains hidden `start`/`end` bounds with no Clear/Reset UI. | Step 1 |
| **P1** | `OBS-030`–`034`, `DBG-04` | `EventFTSIndex` (`fts_index.py:23,61`) indexes `0.5s` `world_entity_state_changed` ticks; `_event_formatters.py:23-165` omits `severity` and mixes scoped/unscoped `zone_id`; `alerts_view.js:72` hides `zone_dwell` duration; `EventBus.set_write_through_handler` & `WorldPolicy` unwired. | Step 2 |
| **P1** | `OBS-038`, `039`, `041`, `DBG-03` | `writers.py:11` prefers `mp4v` over `avc1`; `stream_recording.py:128-134,247-265` lacks auto-transcode on stop and alert/sighting clip provenance; `video_jobs.py:143-169` lacks active-recording transcode guard (`moov atom not found`); `videos.py:51-61` runs sync `ffprobe` in `async def`. | Step 3 |
| **P1** | `OBS-024`–`027` | `studio_shape_editor.js:212-240` uses `prompt()` rename only; `world_minimap.js` ignores `bevQuadMode` & `fov_corners_global`; uncalibrated `(0,0)` cones mix with raw-pixel entities; `save_homography` (`coordinates.py:204-225`) never updates `CameraWorldPose`. | Step 3 |
| **P1** | `OBS-023`, `043`, `048` | *(Resolved in Step 4)* `/api/review/queue` pagination/filters/bulk-dismiss & `total_pending`; `/analytics/heatmap` `mode=filtered` historical DB heatmap. | Step 4 (Done) |
| **P2** | `OBS-037`, `042`, `044`–`046` | `system-diagnostics` Debug HUD: long selector clips `x` in `.fh-chip` (`hud_core.js:246,271`), filter omits `resolved` (`hud_drawer.js:254`), static card, `last_seen` re-sort on edit (`observation_store.py:274,299`), and no `rel-input` dropdown. | HUD Plan |

### Step 4 Completed Contracts (`step_4_review_triage_and_filtered_heatmaps`)
- **Review Queue Pagination, Filtering, Bulk-Dismiss & Toast Deep-Link (`OBS-043`, `OBS-048`)**:
  - `intelligent_tracker/repositories/learning_repo.py` (`count_review_items`, `list_review_items`, `bulk_dismiss_review_items`) and `dashboard/routers/review.py` (`GET /api/review/queue`, `POST /api/review/bulk-dismiss`) expose real DB `total` & `total_pending` counts, `status`/`limit`/`offset`/`matched`/`reason`/`sort` filtering, and bulk-dismissal of filtered pending items.
  - `dashboard/static/js/review_queue_controls.js`, `dashboard/static/review_and_rsac.js`, `dashboard/static/js/app_navigation.js`, `dashboard/static/app.js`, and `dashboard/static/partials/tabs/review.html` render `#header-review-badge` and `#review-inbox-counter` from DB `total_pending`, paginate/filter/bulk-dismiss in `#review`, and deep-link `Review Candidate` toast actions directly to `#review?review_id=<id>` with target highlighting.
- **Filtered Historical DB Heatmaps (`OBS-023`)**:
  - `dashboard/services/heatmap_history_service.py` and `dashboard/routers/analytics.py` (`GET /analytics/heatmap`) support `mode=all|filtered` alongside `camera_id`, `entity_id`, `zone_id`, `event_type`, `range_sec`, and `end_time` filters, rendering historical DB sighting/event footpoint densities when `filtered` mode is selected.
  - `dashboard/static/js/analytics_view.js`, `dashboard/static/js/live_player.js`, and `dashboard/static/partials/tabs/analytics.html` provide the `All (Live)` vs. `Filtered (History)` heatmap mode selector synchronized with `#analytics` traffic-flow filters.
- **`system-diagnostics` AST Guard (`DBG-01` Prevention)**:
  - `signature_drift_rules.py` (`check_method_kwarg_mismatch`, wired into `cross_module_rules.py`) adds the `METHOD_KWARG_MISMATCH` cross-module AST rule inspecting method calls across all scopes (not only inside `try/except`) to catch unknown keyword arguments while avoiding false positives on dynamic, stdlib, and mock receivers; fixed latent kwarg bugs in `dashboard/services/entity_tagger.py` and `dashboard/services/video_scenario_reeval_service.py`.

---

## 11. Session 3 Observation Audit Snapshot & Verified Windows Hardware Finding (`OBS-034`, `OBS-049`–`096`, `TRC-015`/`017`/`018`)

> **Audit Basis**: `tracking_studio_alerts_and_recording_parity_master_roadmap` reached `100%` completion (`4/4` milestones). Subsequent manual Session 3 testing on Windows logged `49` open HUD observations (`45` product + `4` DevTools HUD) alongside `3` active backend traces (`TRC-015` `async_inference_worker.py:101`, `TRC-017` `stream_pool_coordinator.py:93`, `TRC-018` Windows SQLite `WinError 32` temp teardown lock). All `45` product items and `3` traces are scheduled across Steps 1–5 in `.TODO/session3_regressions_overlays_hardware_and_dvr_master_roadmap.md` (with `.TODO/step_1_p0_regressions_studio_leaks_and_seek.md` active for macOS handoff), and `OBS-051`–`054` are separated into `<skills_root>/.TODO/debug_hud_ux_refinements_backlog.md`.

### Milestone Grouping & Embedded SPIKEs
- **Step 1 (Active — P0 Regressions, Studio<->Live Isolation & Seek)**: `#review`/`#gallery`/`#timeline` preview & ROI regressions (`OBS-071` post-`2d12060c`, `OBS-095`, `OBS-058`); `#studio` <-> `#live` overlay/channel isolation & dropdown sanity (`OBS-061`, `OBS-066`, `OBS-092`, `OBS-093`); Clip/hop `media_offset_sec` seeking, `#timeline` filter retention, Processing Analytics toast target routing, and stopped recording reload (`OBS-059`, `OBS-060`, `OBS-064`, `OBS-067`, `OBS-072`, `OBS-096`).
- **Step 2 (Deferred — Overlays, Pause Feed, BEV/Box Alignment & Polish)**: `OBS-050`, `OBS-055`–`057`, `OBS-083`, `OBS-085`–`091`, `OBS-094` (includes **SPIKE-1** for recorded burned-vs-canvas box alignment and live non-synthetic BEV projection).
- **Step 3 (Deferred — Windows Camera Identity, Contention & Traces)**: `OBS-049`, `OBS-079`–`082`, `TRC-015`, `TRC-017`, `TRC-018` (includes **SPIKE-2** for cross-platform DirectShow/AVFoundation enumeration and **SPIKE-3** for `--debug-observations` CPU/terminal lag profiling).
- **Step 4 (Deferred — Alert Promotion Rules, Review<->Gallery & `.srt`/`.vtt` Exports)**: `OBS-034`, `OBS-068`–`070`, `OBS-073`–`078`.
- **Step 5 (Completed — Rolling DVR Timeshift & Admin RBAC)**: `OBS-062`–`063`, `OBS-065`, `OBS-084` (**SPIKE-4** fMP4/CMAF rolling ring playback + `ADR-24` centralized YAML config & `VIEW`/`ADMIN` RBAC aligned with `documentation/enterprise_hub_integration.rst`).

### Verified Windows DirectShow Hardware Discovery Root Cause (`OBS-079`–`OBS-082`)
- **Live Host Capture (`USB2.0 UVC PC Camera` connected)**: `Win32_PnPEntity` reported `1` physical camera (`USB2.0 UVC PC Camera`), while `ffmpeg -list_devices true -f dshow -i dummy` showed DirectShow order: index `0` = `"USB2.0 UVC PC Camera"` (`@device_pnp_...`), index `1` = `"OBS Virtual Camera"` (`@device_sw_...`), index `2` = `"GoPro Webcam"` (`@device_sw_...`).
- **Root Cause**: `get_windows_device_names()` (`intelligent_tracker/camera_device_enum.py:14-37`) enumerates only `HKCR/CLSID/{860BB310-5D01-11D0-BD3B-00A0C911CE86}/Instance`, returning `["OBS Virtual Camera", "GoPro Webcam"]` and omitting `@device_pnp_` UVC devices. `CameraDeviceHandler.get_friendly_name(index)` (`intelligent_tracker/camera_device.py:180-185`) indexes that `2`-item list by OpenCV index `0..2`, shifting every label by `1` (`0` -> `"OBS Virtual Camera"` `is_virtual=True`, `1` -> `"GoPro Webcam"` `is_virtual=False`, `2` -> `"USB Camera 2"` `is_virtual=False`), while `is_virtual_device()` (`camera_device.py:188-192`) lacks `"gopro webcam"` and ignores `@device_sw_` vs `@device_pnp_` monikers.


### Step 3 Completed Contracts (`step_3_hardware_discovery_debug_perf_and_traces`)
- **Cross-Platform Hardware Camera Enumeration (`OBS-079`–`082`, `7dbb2eb`)**:
  - `intelligent_tracker/_win_dshow_enum.py` (`enumerate_directshow_devices`), `intelligent_tracker/camera_device_enum.py` (`enumerate_camera_devices()`), `intelligent_tracker/camera_device.py` (`CameraDeviceHandler.is_virtual_device` checking `@device_sw_` monikers and `"gopro webcam"`), `intelligent_tracker/camera_resolver.py`, `intelligent_tracker/discovery/usb.py`, `dashboard/services/camera_diagnostics.py`, and `dashboard/static/js/camera_discovery.js` align DirectShow/AVFoundation/V4L2 indices with OpenCV backends, exclude virtual drivers from `Real Cam` fallback, and report owned/busy USB indices cleanly.
- **Low-Overhead `--debug` Runtime & Scheduler-Aware AI Lag (`OBS-049`, `896d976`)**:
  - `dashboard/services/debug_watchdog.py` (`EventLoopStallWatchdog`, `StructuredJsonlHandler` with persistent handle + burst throttling), `dashboard/services/debug_session.py`, `dashboard/services/debug_triage.py`, and `dashboard/server.py` (`--asyncio-debug` opt-in instead of unconditional verbose asyncio debug mode) eliminate terminal/event-loop contention under `--local --debug --debug-observations`.
  - `dashboard/services/async_inference_worker.py`, `dashboard/services/file_detection_replay.py`, and `dashboard/routers/streaming.py` clamp scheduler-aware AI lag (`raw_age_ms - 1000 / target_fps`) and keep cached replay streams free of false AI lag warnings.
- **Active Runtime Trace Hardening (`TRC-015`, `TRC-017`, `TRC-018`)**:
  - `dashboard/services/async_inference_worker.py` guards `_execute_step()`, `_stamp_step_provenance()`, and `_merge_cached_step_result()` against `None`/partial `processor.step()` returns (`TRC-015`).
  - `dashboard/services/stream_pool_coordinator.py` (`_seed_initial_focused_camera`, `_start_enabled_streams`) and `dashboard/services/camera_pool_queries.py` (`list_cameras`, `get_active_usb_indices`) reject non-dict/list `camera_configs` entries (`TRC-017`).
  - `dashboard/camera_pool.py` wraps post-DB initialization in `try...except: self.stop_all()`, `dashboard/services/app_lifecycle_helpers.py` (`teardown_partial_runtime`, `teardown_pool_resources`, `wire_pool_scenarios`) guarantees SQLite/EventBus release on `_init_runtime_services()` errors without growing `dashboard/app.py` (`338L`), and `.diagnostics/probes/cold_boot_world_probe.py` passes `db_path=str(tmp / "restart.db")` to `ScenarioManager` with deterministic `close()` in `finally` (`TRC-018`).

### Step 4 Completed Contracts (`step_4_alerts_rules_review_coupling_and_journey_exports`)
- **Alert Promotion Rules Engine, Schema v7, Config Modal & Unified Export (`OBS-034`, `OBS-074`, `OBS-075`, `OBS-076`, `ea548ae`)**:
  - `intelligent_tracker/repositories/alert_rules_schema.py`, `alert_rules_repo.py`, `intelligent_tracker/events/promotion_engine.py`, `dashboard/services/alert_promotion_service.py`, `dashboard/routers/alert_rules.py`, and `dashboard/static/js/alert_rules_modal.js` + `export_dialog.js` persist entity/category/zone alert promotion rules (SQLite v7), gate alert noise, and provide unified export dialogs (`JSON`/`CSV`/`.srt`/`.vtt`).
- **Review Provenance Cleanup & Review<->Gallery Ground-Truth Coupling (`OBS-077`, `OBS-078`, `2712849`)**:
  - `dashboard/services/review_gallery_coupling.py` couples `#review` confirmations/rejections with `#gallery` ground-truth exemplar persistence and negative exemplars, and removes redundant provenance badges on review cards.
- **Journey Accuracy, UTC Filters/Pagination, Padded Source-Video Cuts & Transcripts (`OBS-068`, `OBS-069`, `OBS-070`, `OBS-073`)**:
  - `intelligent_tracker/repositories/sightings_query_helpers.py` (`_normalize_timestamp_bound`), `intelligent_tracker/journey_models.py`, `intelligent_tracker/journey_segmenter.py` (UTC parsing), and `intelligent_tracker/journey_events_merger.py` merge `sightings` + `world_timeline_events`, split hops on camera/gap/zone/security events, tag open-space hops as `is_free_space=True`, compute `[media_start_sec, media_end_sec]`, and paginate hops with UTC ISO date bounds and `zones_events_only`.
  - `intelligent_tracker/journey_clip_cutter.py`, `intelligent_tracker/journey_exporter.py`, and `intelligent_tracker/transcript_exporter.py` resolve source videos/`_h264` aliases/`video_runs` fallbacks, cut padded `[max(0, start - pad_sec), end + pad_sec]` frames via `ffmpeg` (with OpenCV and HUD fallbacks), and write synced `.vtt`/`.srt` sidecars.
  - `dashboard/schemas_journey.py`, `dashboard/services/journey_export_service.py`, `dashboard/routers/topology.py` (`GET /api/journey/search`, `GET /api/journey/export-transcript`, `POST /api/journey/export`), `dashboard/routers/videos.py` (`.vtt`/`.srt` MIME types), `dashboard/static/js/journey_controls.js`, `journey_search.js`, `app_navigation.js`, and `partials/tabs/journey.html` deliver date presets, pagination, `Zones & Events Only`, `Free Space (No Zone) • Seen: Xs`, multi-format `ExportDialog`, `<video><track kind="subtitles">` preview, and `#journey` deep-linking.

### Step 5 Completed Contracts (`step_5_dvr_timeshift_and_admin_rbac`, `ADR-24`)
- **Rolling CMAF/fMP4 DVR Ring & Live Video Seek (`OBS-062`, `OBS-063`, `OBS-084`, `4aa310b`)**:
  - `intelligent_tracker/video/dvr_ring.py` (`RollingDvrWriter` launching FFmpeg HLS fMP4 with `cwd=dvr_dir` and serving `index.m3u8` from memory with byte-capped segment eviction and final MP4 remux), `dashboard/services/dvr_service.py`, `dashboard/services/recording_dvr_bridge.py`, and `dashboard/routers/dvr.py` (`GET /api/dvr/sessions`, `GET /api/dvr/{dvr_id}/manifest`, `GET /api/dvr/{dvr_id}/hls/{asset}`, `POST /api/cameras/{camera_id}/seek`) provide instant rolling DVR playback and thread-safe video-backed `#live` seeking.
  - `dashboard/services/stream_telemetry.py` exposes `media_offset_sec`, `media_duration_s`, `is_seekable`, and active `dvr` manifest metadata on `/ws/{camera_id}`, while `GET /api/videos` prepends active rolling DVR recordings with `is_recording=true` and `dvr_playlist_url`.
- **Centralized YAML Admin Config, Least-Privilege `VIEW`/`ADMIN` RBAC & Hub Auth (`OBS-065`, `d0b3004`)**:
  - `dashboard/services/auth_service.py` (PBKDF2-SHA256 admin login, HMAC-signed `it_session` cookie + double-submit `it_csrf`/`X-CSRF-Token`, Enterprise Hub HMAC token exchange, and explicit `--superuser` / `IT_AUTH_MODE=superuser` dev override), `dashboard/services/auth_middleware.py` (`RbacAuthMiddleware` enforcing fail-closed `ADMIN` on mutating/admin routes), `dashboard/services/admin_config_service.py` (`configs/app_settings.yaml` CRUD, profile switching, live DVR storage propagation, and `WIPE`-token-guarded maintenance wipe), `dashboard/routers/auth.py`, and `dashboard/routers/admin_config.py`.
- **Frontend DVR MSE Player, Live Timeshift Scrubber, `#videos` Bridge & `#modal-admin-config`**:
  - `dashboard/static/js/dvr_mse_player.js` (`DvrMsePlayer` zero-CDN `MediaSource` + `SourceBuffer` HLS fMP4 player with native HLS fallback), `dashboard/static/js/live_dvr_scrubber.js` + `dashboard/static/css/live_dvr.css` (unified `#live-dvr-video` + `#live-dvr-scrubber-bar` in `partials/tabs/live.html` handling both `POST /api/cameras/{id}/seek` and rolling DVR timeshift with `"● LIVE"` edge return), and `dashboard/static/js/dvr_library_bridge.js` (`● REC / DVR` badges and 2-line delegation hook in `video_scrubber.js` with zero lines added to `video_library.js`).
  - `dashboard/static/js/auth_session.js` (`AuthSession` role badge on `#btn-admin-config`/`#drawer-btn-admin`, automatic `X-CSRF-Token` fetch injection, non-destructive `VIEW` read-only affordances) and `dashboard/static/partials/modals/admin_modals.html` + `dashboard/static/js/admin_config_modal.js` + `dashboard/static/css/admin_modal.css` (4-pane `#modal-admin-config` consolidated into `index.html < 180L` via `partials/modals/all_modals.html` and `partials/scripts_dvr_admin.html`).

---

## 12. Session 4 Audit Snapshot (`OBS-097`–`133`, `TRC-019`–`023`, `ADM-01`, `DVR-01`)

> **Audit Basis**: `37` open HUD observations (`15` Findings `OBS-097`–`099`, `105`–`107`, `110`–`114`, `117`, `120`, `123`–`124`; `22` Ideas: `14` product + `8` DevTools HUD), `5` new Session 4 trace issues (`TRC-019`–`023`), and `2` code-audit runtime/concurrency findings (`ADM-01`, `DVR-01`). Scheduled into `.TODO/session4_runtime_hardening_studio_dvr_and_timestamps_master_roadmap.md` (Step 1 active: `.TODO/step_1_session4_p0_runtime_hardware_and_ui_fixes.md`), with the `8` DevTools HUD items separated into `Related plan: debug_hud_session4_usability_backlog`.

### Verified `P0`–`P2` Symptom-to-Root-Cause Matrix

| ID(s) | Sev | Symptom / Trace | Verified Root Cause (`file:line`) | Target Step |
| :--- | :--- | :--- | :--- | :--- |
| **`TRC-021`** | **P0** | `HTTP 500` `ValueError` in FastAPI `jsonable_encoder` on `GET /api/entities/{id}/ground-truth` | `dashboard/services/review_gallery_coupling.py:250,260` returns raw `db.get_negative_exemplars()` dicts containing `np.ndarray` `"embedding"` payloads straight through the response serializer. | Step 1 (M1) |
| **`ADM-01`** | **P0** | `PUT /api/admin/config` or `POST /api/admin/profile` crashes with `FrozenInstanceError` during active DVR recording | `dashboard/services/admin_config_service.py:210-216` mutates `cfg.max_storage_mb` / `cfg.segment_seconds` on `@dataclass(frozen=True)` `DvrRingConfig` (`intelligent_tracker/video/dvr_ring.py:32-45`). | Step 1 (M1) |
| **`OBS-097`, `098`, `099`, `105`, `TRC-019`, `TRC-020`** | **P0** | Saving `"0"` -> `"real"` hangs while unplugged; `#live` stays stuck on `NO_PHYSICAL_CAMERA_AVAILABLE` after plugging in until server restart; `#btn-test-connection` shows `"Camera Initializing..."` while `#live` is active | `dashboard/routers/cameras.py:213-237` (`async def update_camera`) synchronously probes `6x3` Windows backends on the event loop; failed probe pops `StreamManager` and caches `CameraHealthManager` `"error"` (`camera_source_bootstrap.py:130-132`); `/probe` never restarts stream, `/release` skips `"real"`, UI lacks `/retry`, and re-saving unchanged `"real"` skips restart (`camera_config_store.py:161-164`). Meanwhile `#live` subscribes `?annotated=false`, leaving `_latest_jpeg` on `"Camera Initializing..."` while `_find_active_pool_snapshot()` reads `annotated=True` (`stream_worker.py:155,169-170`, `camera_diagnostics.py:222-229`). | Step 1 (M2) |
| **`DVR-01`** | **P1** | DVR lock stalls, FFmpeg stderr pipe deadlock risk, sync YAML I/O per HTTP request, `wipe` / token / unused-import hygiene | `RollingDvrWriter` (`dvr_ring.py:79-82,103-124,195-201`) holds `self._lock` across FFmpeg `stdin.write`, disk sync, and 30s `remux_hls_to_mp4()` with undrained `stderr=PIPE`; `StreamRecordingController._lock` (`stream_recording.py:145-154,278-281`) wraps `writer.write()`/`release()`; `RbacAuthMiddleware` (`auth_middleware.py:132`) runs sync YAML `read_text()` + `safe_load()` per request; `get_admin_config_service()` lacks a lock; `wipe_custom_data(["dvr"])` skips active-session checks; `AuthService.verify_session_token` (`auth_service.py:242`) parses `float(payload["exp"])` outside `try/except`; unused `Path` import in `dashboard/routers/dvr.py:3`. | Step 1 (M1) |
| **`OBS-106`** | **P1** | ROI re-tag for existing `#gallery` entity (`"Taxi"`) does not update its avatar, whereas new entity (`"Taxi2"`) does | `_resolve_entity_thumbnail_url()` (`dashboard/routers/analytics.py:111-123`) returns the first `is_anchor=1` row from `ORDER BY id ASC` (oldest first), ignoring newer ROI anchor signatures. | Step 1 (M1) |
| **`OBS-107`** | **P1** | `#studio` disabling Zones/Tripwires leaves vertices visible & editable; shapes sometimes lack handles until starting/canceling | `StudioShapeEditor.drawSelection` (`studio_shape_editor.js:277-287`) and `hitTest` (`:76-101`) ignore `overlayVisibility.zones`/`tripwires`; `studioState.mode` is not reset to `'idle'` on channel switch, HUD placement, or save (`studio.js:150,219-237,299-308`). | Step 1 (M3) |
| **`OBS-110`, `OBS-113`** | **P1** | `#studio-camera-select` saves zones/tripwires to `Loaded: ...mp4`; `#videos` / `SYNTHETIC` boxes leak onto `#studio-drawing-canvas` | `loadStudioChannels` (`studio.js:136-142`) mixes `.mp4` files into `#studio-camera-select` and saves scenarios under `.mp4` keys (`scenarios.py:138-142`); `resolveStudioTracks()` (`studio.js:59-69`) pulls `#videos` `ScrubberOverlay` & `#live` `latestTelemetry` while `STUDIO_FEATURE_TOGGLES` omits `bboxes` (`unified_canvas_overlay.js:16-20` defaults `bboxes: true`). | Step 1 (M3) |
| **`OBS-114`** | **P1** | `#videos` `#scrubber-timeline-slider` does not update while recording is active (works in `#live`) | `dvr_library_bridge.js:41-44` omits `onPlaylistUpdate`; `dvr_mse_player.js:185-240` never updates `mediaSource.duration`; `scrubber_playback_state.js:169-178` rejects `NaN`/`Infinity`; `scrubber_timeline_slider.js:87-105` never listens to `durationchange`/`progress`. | Step 1 (M3) |
| **`OBS-120`** | **P1** | `#studio` `#btn-studio-place-hud` leaves a stale top-left HUD that never moves in Studio | `studio_canvas.js:151-156` calls `overlay.renderScene()` without `hudPosition`/`cameraId`, so `CanvasHudOverlay` reads `'default'` top-left coordinates. | Step 1 (M3) |
| **`OBS-123`** | **P1** | `#studio` `#bev-metric-scale` vibrates between `"Calibrated"` and `"World Calibrated"` | `studio.js:320-326` 180ms loop writes `'World Calibrated'` while background `#live` telemetry invokes `StudioOverlays.syncLiveBevPip` -> `BEVMinimap.render()` without `{ skipBadge: true }` (`studio_overlays.js:53-57`). | Step 1 (M3) |
| **`OBS-117`** | **P2** | `#interactive-canvas` HUD shows redundant `"Live Canvas • LIVE"` | `app.js:234-241` & `interactive_canvas.js:45-51` omit `cameraId`/`cameraName`/`telemetry`, so `canvas_hud_overlay.js:113-115` falls back to `"Live Canvas • LIVE"`. | Step 1 (M3) |
| **`OBS-124`** | **P2** | `#scrubber-loaded-title` middle-truncates filenames despite plenty of horizontal space | `scrubber_library_bridge.js:28-44` unconditionally calls `TextTruncationManager.apply(..., { maxLength: 38 })` without checking `scrollWidth > clientWidth` (`text_truncation_manager.js:103-152`). | Step 1 (M3) |

### Scheduled Product Ideas, Deferred Backlog & DevTools HUD Separation
- **Step 2 (`OBS-127`, Completed)**: Real-time wall-clock timestamps as ground truth (`started_at`/`base_epoch`/`epoch_source` on `video_runs` and `live_capture`, local clock display across `#live` HUD, DVR slider, `#videos` scrubber/library/reports, and `#timeline` UTC-to-local parity).
- **Step 3 (`OBS-125`, `OBS-126`, Completed)**: `#live` BEV PiP trails + `OverlayControlBar`/`OverlayLayerToolbar` trails toggle, plus decoupled Burned HUD vs Canvas-Layer Metadata recording toggles with `zones`/`tripwires`/`entities`/`alerts` persisted on `live_capture` runs for `#videos`.
- **Deferred Product Backlog**: `OBS-100`, `OBS-104`, `OBS-108`, `OBS-115`–`116`, `OBS-118`–`119`, `OBS-121`–`122`, `OBS-128`–`130`, `OBS-133`.
- **DevTools HUD (`system-diagnostics`)**: `OBS-101`–`103`, `OBS-109`, `OBS-111`–`112`, `OBS-131`–`132` tracked separately in `Related plan: debug_hud_session4_usability_backlog`.

### Step 2 Completed Contracts (`step_2_session4_wall_clock_timestamps`, `OBS-127`)
- **`video_runs` Wall-Clock Schema & Provenance (`261ce7a`)**:
  - `intelligent_tracker/repositories/video_schema.py` (`apply_video_schema_migrations`, `UPSERT_VIDEO_RUN_SQL`), `intelligent_tracker/repositories/video_run_helpers.py`, and `intelligent_tracker/repositories/video_run_repo.py` persist `started_at` (`REAL`), `base_epoch` (`REAL`), and `epoch_source` (`TEXT DEFAULT ''`) on `video_runs` with `COALESCE` upsert preservation across re-runs.
  - **Epoch Resolution Order (`intelligent_tracker/video/recording_epoch.py`)**: `resolve_recording_epoch(video_path, db)` resolves `(started_at_epoch, epoch_source)` strictly in priority order: (1) newest `live_capture` row in `video_runs` with non-null `started_at` (`epoch_source="live_capture"`), (2) local-time `<cam>_YYYYMMDD_HHMMSS_<hex>` filename timestamp via `parse_recording_filename_epoch()` (`epoch_source="filename"`), and (3) `(None, "processing")` when recording start time is unknown (never falling back to filesystem mtime).
  - **Live & Batch Wiring**: `dashboard/services/stream_recording.py`, `dashboard/services/recording_dvr_bridge.py`, `intelligent_tracker/batch.py`, `intelligent_tracker/batch_reporting.py`, `dashboard/services/video_analytics_service.py`, `dashboard/services/video_report_store.py`, and `dashboard/routers/videos.py` propagate `started_at`, `base_epoch`, and `epoch_source` into `live_capture` records, batch `VideoIndexer` timestamps, `GET /api/videos`, and analytics reports.
- **Browser-Local Wall-Clock Display (`2fb7cbd`)**:
  - `dashboard/static/js/wall_clock_format.js` (`window.WallClock`, loaded in `dashboard/static/partials/scripts_traceability.html`) normalizes Unix epochs (seconds/ms) and SQLite UTC strings into browser-local clock/datetime strings while rejecting relative media offsets (`<= 1e8`).
  - Wired across `#live` (`canvas_hud_overlay.js`, `live_player.js`, `live_dvr_scrubber.js`), `#videos` (`dvr_library_bridge.js`, `scrubber_library_bridge.js`, `scrubber_playback_state.js`, `scrubber_overlay.js`, `video_library.js`, `video_batch_reports.js`), and `#timeline` (`gallery_timeline.js`) for consistent local wall-clock parity with `#alerts` and `#journey`.

### Step 3 Completed Contracts (`step_3_session4_trails_and_layers`, `OBS-125`, `OBS-126`)
- **Backend Telemetry Trails & Decoupled Canvas-Layer Recording (`b7efe76`)**:
  - `dashboard/schemas_recording.py` (extracted & re-exported in `dashboard/schemas.py`) defines `CameraRecordStartRequest` and `CameraRecordStatusResponse` with `annotated: bool = True` and `record_layers: bool = True`; `OverlayUpdateRequest` adds `trails: Optional[bool] = None` with `StreamManager._default_overlays()` defaulting `"trails": False`.
  - `dashboard/services/live_recording_metadata.py` (`create_live_stats`, `capture_step_snapshot`, `build_live_capture_report`) captures CFR-aligned tracks (with bounded pixel `trail`), `zones`, `tripwires`, entity occurrences, `zone_metrics`, `tripwire_counts`, `alerts`, and `recording_layers` flags.
  - `dashboard/services/stream_recording.py` exposes `needs_annotated_frames` and gates metadata buffering and `live_capture` `video_runs` persistence on `record_layers`; `dashboard/services/stream_worker.py` skips `_encode_annotated_frame()` when neither live viewers nor `needs_annotated_frames` require burned overlays; `dashboard/services/stream_telemetry.py` emits `<= 30` `[cx, cy]` points per track from `Track.history`.
- **Frontend BEV Minimap Trails, Overlay Controls & Recording Bar (`ad5cc84`)**:
  - `dashboard/static/js/bev_minimap.js` maintains bounded per-camera/per-track ground trail history (max 60 points, 15s TTL, `clearTrails(cameraId)`) and strokes ground trajectory polylines before entity dots when `opts.showTrails !== false`.
  - `dashboard/static/js/overlay_control_bar.js`, `dashboard/static/js/overlay_layer_toolbar.js`, and `dashboard/static/js/interactive_canvas.js` expose the `trails` toggle (`LIVE_TOGGLES`, `SCRUBBER_FEATURE_TOGGLES`, `OverlayLayerToolbar`); `dashboard/static/js/unified_canvas_overlay.js` renders pixel-space `drawTrackTrail()` when `vis.trails` is enabled; `dashboard/static/js/scrubber_overlay_renderer.js` synthesizes rolling trail windows from preceding layer frames on `#videos`.
  - `dashboard/templates/partials/camera_recording_bar.html` and `dashboard/static/js/camera_recording.js` decouple `#rec-annotated-toggle` (`"Burned HUD in MP4"`) from `#rec-layers-toggle` (`"Record Canvas Layers"`), forwarding `record_layers` in `readRecordingOptions()`.

---

## 13. Post-Session 4 Audit Snapshot (`AUD-01`–`AUD-13`, `OBS-097`–`099`/`105`, `13` Open Ideas & Blind-Spot Matrix)

> **Audit Basis**: Cross-layer read-only audit of `b9df87c` after Session 4 Master Roadmap Steps 1–3 completed. Verified Session 4 Step 2/3 wall-clock, BEV trails, and decoupled layer contracts, uncovered `13` active runtime/RBAC/DI/frontend defects (`AUD-01`–`AUD-13`), confirmed residual gaps in `OBS-097`–`099`/`105`, and locked user architecture decisions for `13` open `idea` observations into `.TODO/session5_concurrency_rbac_dvr_layouts_and_hub_ux_master_roadmap.md` (`ADR-25`).

### Verified `P0`–`P2` Symptom-to-Root-Cause Matrix (`AUD-01`–`AUD-13`)

| ID | Sev | Area / Symptom | Verified Root Cause (`file:line`) | Target Step |
| :--- | :--- | :--- | :--- | :--- |
| **`AUD-01`** | **P0** | `GET /entities/{entity_id}` crashes HTTP 500 (`jsonable_encoder` `ValueError` on `np.ndarray`; sibling of `TRC-021`) | `dashboard/routers/analytics.py:191` returns raw `[dict(s) for s in db.get_signatures(entity_id)]` containing `np.ndarray` in `embedding` & `feature_vector` (`intelligent_tracker/repositories/signature_repo.py:165-166`). | Step 1 (M1) |
| **`AUD-02`** | **P1** | Recording auto-finalize blocks `StreamRecordingController._lock` up to ~45s; `start()` spawns FFmpeg under lock | `dashboard/services/stream_recording.py:153-165` holds `_lock` during `_writer.write()`, which calls `release()` -> 15s FFmpeg stop + 30s remux (`intelligent_tracker/video/dvr_ring.py:190-191`); `start()` (`:124-135`) runs `os.makedirs`, `subprocess.Popen`, and `DvrService.register_session` under `_lock`. | Step 1 (M1) |
| **`AUD-03`** | **P1** | `live_capture` recordings inflate `total_sightings`, `entity.sighting_count`, and `alerts` by 6x–30x | `dashboard/services/async_inference_worker.py:209-228` re-attaches cached `identifications`/`analytics` onto every frame; `dashboard/services/live_recording_metadata.py:107-117,156-165` counts them every `write_frame()` without `inference_frame_seq` deduplication. | Step 1 (M1) |
| **`AUD-04`** | **P1** | Live telemetry runs unthrottled disk `glob`/`stat`/atomic playlist writes under lock on every frame | `dashboard/services/stream_telemetry.py:172-189` -> `dashboard/services/dvr_service.py:76-95` -> `intelligent_tracker/video/dvr_ring.py:265-279` invokes `_enforce_cap_and_sync()` on every frame, bypassing the `0.25s` throttle. | Step 1 (M1) |
| **`AUD-05`** | **P1** | Failed DVR remux leaves orphaned `live_capture` `video_runs` row pointing to nonexistent MP4 | `dashboard/services/stream_recording.py:214-221` persists `live_capture` without checking whether `remux_hls_to_mp4()` (`intelligent_tracker/video/dvr_ring.py:255-258`) succeeded or the MP4 exists. | Step 1 (M1) |
| **`AUD-06`** | **P1** | RBAC bypass on WebSockets (`toggle_heatmap`) & non-`/api/` media/data routes under `require_login_for_view=True` | `dashboard/services/auth_middleware.py:112,124` skips WebSockets (`dashboard/routers/streaming.py:121-123` mutates `toggle_heatmap` without `ADMIN`) and scopes `require_login_for_view` only to `/api/*`, leaving `/stream/*`, `/videos/*`, `/cameras`, `/entities`, `/events`, `/sightings`, `/analytics/*`, `/zones`, `/status`, and `/crops/*` unauthenticated. | Step 1 (M2) |
| **`AUD-07`** | **P1** | DI / `app.state` bypass in `dvr.py` & `video_jobs.py` | `dashboard/routers/dvr.py:28-30` and `dashboard/routers/video_jobs.py:210-345` call bare `get_camera_pool()` / `get_db()` / `get_scenario_mgr()` instead of `Depends(...)`. | Step 1 (M2) |
| **`AUD-08`** | **P1** | Residual `OBS-097`/`098`/`099`/`105` & `TRC-019` recovery, blocking & UI feedback gaps | `CameraDiagnosticsUI.refreshRecoveredLiveCamera()` calls nonexistent `window.switchCamera` (`dashboard/static/js/camera_diagnostics_ui.js:103-110`) + `App.switchCamera` early-returns on same `camId` (`dashboard/static/app.js:159`); 6 camera routes remain sync (`dashboard/routers/cameras.py:85-145,240-267`, returning `"success"` even on failed restart); `_run_channel_probe` ignores `active_indices` (`dashboard/routers/camera_diagnostics.py:92-112`); `intelligent_tracker/camera_resolver.py:157` logs `ERROR` (`TRC-019`) and numeric `"0"` can reindex to OBS Virtual Camera (`:164-201`); `saveCamera()` lacks probing indicator/error toast (`dashboard/static/camera_manager.js:265-298`). | Step 1 (M2 & M3) |
| **`AUD-09`** | **P1** | DVR timeshift forces `#live-stream-img` & `#live-dvr-video` 50/50 side-by-side clipping + stale live overlay *(root cause of `OBS-115`)* | `dashboard/static/css/player.css:76-98` declares `#live-stream-img { display: block }` at ID specificity with no `#live-stream-img[hidden] { display: none; }` override (`dashboard/static/css/live_dvr.css:3-13`); `dashboard/static/js/interactive_canvas.js:25-54` continues drawing live telemetry tracks over DVR frames. | Step 1 (M3) |
| **`AUD-10`** | **P1** | `VideoLibrary.getPairedH264()` object treated as string -> `[object Object]` URLs/selectors | `dashboard/static/js/video_library.js:34-44` returns `{ convertedFilename, videoUrl }`, but `app_navigation.js:166`, `scrubber_library_bridge.js:219,269,296`, and `video_jobs_ui.js:179` use it directly as a filename string. | Step 1 (M3) |
| **`AUD-11`** | **P2** | Frontend DOM micro-bugs & `7` active `diagnose.py scan` defects | `SILENT_BARE_EXCEPT` (`dvr_library_bridge.js:59`, `dvr_mse_player.js:189,192`); `JS_IMG_ONERROR_HIDE` (`gallery_ground_truth.js:36`, `rsac_versions.js:35`); nonexistent `#btn-play-pause` (`scrubber_library_bridge.js:239-240`); `setStreamStatus()` strips `.stream-status-badge` (`live_player.js:110-114`); missing `width`/`height` keys (`camera_diagnostics.py:218-220`); skipped `loadCameraOverlays()` on boot/Studio (`studio_overlays.js:63-77,121-123`); `'danger'` toast (`camera_diagnostics_ui.js:51,133`). | Step 1 (M3) |
| **`AUD-12`** | **P2** | Teardown join race, DVR config/wipe gaps, `VIEW` debug leak & noisy `503` traces | `StreamManager.stop()` `0.6s` join < `1.0s` `async_worker.stop()` (`dashboard/stream_manager.py:290-303`); `dvr.enabled=False` & `segment_seconds` ignored (`recording_dvr_bridge.py:25-37`, `dvr_service.py:141-168`); `wipe(["videos"])` ignores active recordings/transcodes (`admin_config_service.py:287-302`); `_stop_ffmpeg_process` lacks `proc.kill()` (`dvr_ring.py:78-79`); `VIEW` can read `/api/system/debug/summary` & `/api/diagnostics/traces/recent`; `DiagnosticTraceMiddleware` records handled `503`s as `RuntimeError` (`diagnostic_bridge.py:240-243`). | Step 1 (M1 & M2) |
| **`AUD-13`** | **P2** | CLI auth/layer parity, unread `WorldPolicy`, `sys.modules` & modularity debt | `ctl.py`/`ctl_world.py`/`ctl_record.py`/`ask.py` lack auth cookies/CSRF/`--no-layers` under `IT_AUTH_MODE=enforce`; runtime evaluators omit `world_graph.get_policy()`; `sys.modules` in `categories.py:28` & `stream_worker_recovery.py:117`; `_event_formatters.py` (`351L`) & `video_jobs.py` (`350L`) trimmed in Step 1; `video_library.js` (`471L`) isolated via `video_library_filters.js` in Step 3; CLI auth/`--no-layers` scheduled in Step 4. | Steps 1 & 4 |

### Locked Session 5 Idea Roadmap & Tooling Blind-Spot Upgrades
- **Locked Idea Clusters (Q1–Q4 Decisions)**:
  - **Step 1**: `AUD-01`–`AUD-12`, residual `OBS-097`–`099`/`105`, `350L` trims (`_event_formatters.py`, `video_jobs.py`), plus non-blocking OS-moniker `hardware_watcher.py` (`OBS-133`).
  - **Step 2**: PiP-by-default DVR timeshift layout (`single | pip | split`, Fullscreen mode switcher, `Canvas • RECORDING` HUD, `#btn-live-dvr-pause` & `#btn-live-dvr-open-studio`: `OBS-115, 116, 118, 130`), Studio draw-tool toggle/`ESC` cancel (`OBS-108`), and `#video-stream-title` popover quick-edit pencil (`OBS-104`).
  - **Step 3**: `GET /api/videos` enrichment (`camera_id`, `source_type`, `transcode_root`) + `video_library_filters.js` (`OBS-128`), and `scrubber_timeline_markers.js` hover-bubble event markers filtered by active `OverlayLayers` (`OBS-129`).
  - **Step 4**: Generalized `hubs` registry (`canvas_hub`, `bev_hub`, `preview_hub`, `custom_*`, keeping `hud_position` alias) + per-HUB layer visibility + `#live` `"Reposition HUDs"` drag toggle (`OBS-119, 121, 122`), header-accessible Process Monitor Drawer/Modal (`ADMIN` all core + user; `VIEW` self-scoped `created_by == auth.subject` spawn/cancel/view: `OBS-100`), and CLI auth/`--no-layers` parity (`AUD-13`).
- **Tooling Blind-Spot Matrix**:
  - **Workspace (`dvr_concurrency_and_rbac_probe`)**: Test all entity/signature GET routes with real `np.ndarray` rows (`AUD-01`), `write_frame` auto-finalize & `start()` lock freedom (`AUD-02`), zero-glob `dvr_manifest()` in `build_stream_telemetry()` (`AUD-04`), failed-remux DB rollback (`AUD-05`), multi-frame `AsyncInferenceWorker` sighting/alert dedup (`AUD-03`), and full non-`/api/` + WS RBAC matrix (`AUD-06`).
  - **`system-diagnostics` (`Related plan: session5_static_di_css_and_contract_guards_plan`)**: AST rule flagging bare `get_db()`/`get_camera_pool()` inside `dashboard/routers/*.py`; `surface_contracts.py` checks for `#id` CSS `display: block|flex|grid` missing `[hidden]` overrides when JS sets `.hidden = true`, unreferenced `#id` literals in `getElementById`/`querySelector`, and `typeof window.<name>` checks against undefined globals.

### Step 1 Completed Contracts (`step_1_session5_p0_p1_bugs_rbac_and_hardware_watcher`, `AUD-01`–`AUD-13`, `OBS-097`–`099`/`105`/`133`)
- **Milestone 1 (`6316ab6`) — Entity Serializer, DVR Concurrency, Sighting Dedup & 350L Trims**:
  - `dashboard/routers/analytics.py` strips raw `np.ndarray` `embedding`/`feature_vector` payloads in `_fetch_entity_details()` (`AUD-01`); `intelligent_tracker/video/dvr_ring.py` caches `dvr_manifest()`, signals auto-finalize instead of releasing under caller locks, and adds `proc.kill()` fallback (`AUD-02`, `AUD-04`, `AUD-12`).
  - `dashboard/services/stream_recording.py` keeps `_lock` free across FFmpeg spawn/remux, validates filenames before setting `_starting`, snapshots `writer.snapshot()` inside `_finalize_locked()`, and skips orphan `live_capture` DB rows when remux fails (`AUD-02`, `AUD-05`); `dashboard/services/async_inference_worker.py` + `live_recording_metadata.py` deduplicate sightings/alerts by `inference_frame_seq` (`AUD-03`).
  - `dashboard/stream_manager.py` extends teardown join timeout (`>= 1.5s`), `dashboard/services/admin_config_service.py` guards `wipe(["videos"])` against active recordings/transcodes, and `_event_formatters.py` / `video_jobs.py` were trimmed under `350L` via `_event_format_helpers.py` and `video_job_route_helpers.py` (`AUD-12`, `AUD-13`).
- **Milestone 2 (`357f311`) — Full RBAC, Router DI Parity & Non-Blocking Hardware Watcher**:
  - `dashboard/services/auth_middleware.py` enforces `require_login_for_view=True` across non-`/api/` media/data routes and restricts `/api/system/debug/summary` & `/api/diagnostics/traces/recent` to `ADMIN`; `dashboard/routers/streaming.py` enforces WS auth and `ADMIN` for `toggle_heatmap` (`AUD-06`, `AUD-12`).
  - `dashboard/routers/dvr.py` & `video_jobs.py` use `Depends(...)` (`AUD-07`); `dashboard/routers/cameras.py` offloads blocking calls via `asyncio.to_thread` (`camera_route_helpers.py`) and returns explicit degraded status on failed restart; `camera_diagnostics.py` / `camera_resolver.py` / `diagnostic_bridge.py` close `OBS-098`/`105`/`TRC-019` (`AUD-08`, `AUD-12`).
  - `dashboard/services/hardware_watcher.py` polls OS physical device monikers with interruptible `stop_event.wait()` only while cameras are offline and triggers `retry_camera_connection` outside `pool._lock` (`OBS-133`).
- **Milestone 3 — Frontend DVR `[hidden]`, `getPairedH264()`, Retry UX, Zero Tactical Defects & Seam Probe**:
  - `dashboard/static/css/live_dvr.css` adds `#live-stream-img[hidden] { display: none; }` and `dashboard/static/js/interactive_canvas.js` gates live overlay drawing while `#live-dvr-video` is active (`AUD-09`).
  - `app_navigation.js`, `scrubber_library_bridge.js` (`<= 349L`, `#scrubber-btn-play`), and `video_jobs_ui.js` unwrap `paired.convertedFilename` (`AUD-10`, `AUD-11`); `camera_diagnostics_ui.js` forces stream reattach via `CameraManager.refreshCameras()` + `App.switchCamera()` + `LivePlayer.attachLiveStream(..., true)` with zero `'danger'` toasts (`AUD-08`, `AUD-11`).
  - `camera_manager.js` adds probing/busy state & degraded/warning toasts in `saveCamera()`, `live_player.js` preserves `.stream-status-badge`, `studio_overlays.js` hydrates `loadCameraOverlays()` on boot & Studio switches, and all tactical `diagnose.py scan` defects (`dvr_library_bridge.js`, `dvr_mse_player.js`, `gallery_ground_truth.js`, `rsac_versions.js`) are resolved (`0` tactical defects).
  - Verified via `tests/test_step1_session5_frontend_contracts.py`, `.diagnostics/probes/dvr_concurrency_and_rbac_probe.py`, `spa_nine_tab_cdp_probe`, strict surface check (`0` mismatches), full `unittest` suite, and Sphinx `-W` docs build.

### Step 2 Completed Contracts (`session5_concurrency_rbac_dvr_layouts_and_hub_ux_master_roadmap`, `46eb4c1`, `OBS-104`, `OBS-108`, `OBS-115`, `OBS-116`, `OBS-118`, `OBS-130`)
- **Live DVR PiP/Split/Single Layouts & Fullscreen Switcher (`OBS-115`, `OBS-116`, `OBS-118`, `OBS-130`)**:
  - `dashboard/static/js/live_dvr_layout.js`, `dashboard/static/css/live_dvr.css`, `dashboard/static/js/live_dvr_scrubber.js`, and `dashboard/static/partials/tabs/live.html` default DVR timeshift to **PiP** (`single | pip | split`), add a Fullscreen-compatible mode switcher, render the `#live-dvr-hud-badge` (`"Canvas • RECORDING"` in split/single mode), and wire `#btn-live-dvr-pause` and `#btn-live-dvr-open-studio` (`CameraRecording.openInVideoStudio()`).
- **Studio Draw-Tool Cancel & Live Title Quick-Edit (`OBS-104`, `OBS-108`)**:
  - `dashboard/static/js/studio_shape_editor.js` cancels active drawing modes on re-clicking the active draw button or pressing `ESC` outside modals; `dashboard/static/js/live_title_quick_edit.js` + `text_truncation_manager.js` add a quick-edit camera pencil action inside the `#video-stream-title` popover (`CameraManager.editCamera()`), verified via `tests/test_step2_session5_live_dvr_layouts.py`.

### Step 3 Completed Contracts (`session5_concurrency_rbac_dvr_layouts_and_hub_ux_master_roadmap`, `378b796`, `OBS-128`, `OBS-129`)
- **Video Library Metadata Enrichment & Compact Filters/Grouping/Sort (`OBS-128`)**:
  - `dashboard/services/video_library_metadata.py` and `dashboard/routers/videos.py` enrich `GET /api/videos` with `camera_id`, `source_type` (`live_capture` vs `uploaded`), `transcode_root`, and `has_analytics`; `dashboard/static/partials/tabs/videos.html` and `dashboard/static/js/video_library_filters.js` add compact filter/group/sort controls without expanding `video_library.js` (`471L`) or `scrubber_library_bridge.js` (`347L`).
- **Layer-Filtered Event Marker Timeline (`OBS-129`)**:
  - `dashboard/static/js/scrubber_timeline_markers.js` subscribes to `OverlayLayers` & `ScrubberOverlay.getFeatureVisibility()` to render layer-colored detection/crossing/alarm markers along `#scrubber-timeline-slider` with floating `.scrubber-marker-popover` hover bubbles (`WallClock` local time, entity/class, confidence) and 1-click seek, verified via `tests/test_step3_session5_library_and_markers.py`.

### Step 4 Completed Contracts (`step_4_session5_multi_hub_process_monitor_and_cli_auth`, `OBS-100`, `OBS-119`, `OBS-121`, `OBS-122`, `AUD-13`)
- **Milestone 1 (`7853b0d`) — Multi-HUB Registry, Per-HUB Layer Toggles & Draggable `#live` Overlays (`OBS-119`, `OBS-121`, `OBS-122`)**:
  - `dashboard/schemas_hubs.py` (`HubOverlayItem`, `DEFAULT_HUBS`), `dashboard/schemas.py`, `dashboard/services/stream_media.py`, and `dashboard/stream_manager.py` generalize overlay HUBs (`canvas_hub`, `bev_hub`, `preview_hub`, `custom_*`) with bidirectional `hud_position` <-> `hubs["canvas_hub"]` sync and deep-copied state.
  - `dashboard/static/js/hud_hub_manager.js`, `studio_hud_tool.js`, `unified_canvas_overlay.js`, `studio_overlays.js`, `live_hud_reposition.js`, `roi_draw_tagger.js`, `hud_hubs.css`, `partials/tabs/studio.html`, and `partials/tabs/live.html` deliver custom HUB CRUD (`title|label|tag`), dynamic per-HUB layer visibility pills in `#studio-overlay-control-bar`, and `#live` `"Reposition HUDs"` drag mode without colliding with `RoiDrawTagger`.
- **Milestone 2 (`70c12f2`) — Scoped Process Monitor Service, RBAC Job Ownership & Header Modal (`OBS-100`)**:
  - `dashboard/services/video_jobs_service.py` (`created_by`, `pid`, `last_progress_at` via `_wall_now()`), `video_transcoder.py` (`on_process_start`), `video_job_route_helpers.py`, `recording_transcode_helper.py`, `auth_middleware.py`, and `dashboard/routers/video_jobs.py` allow `Role.VIEW` to spawn, inspect, and cancel self-owned jobs (`created_by == auth.subject`) with full `401`/`403` CSRF protection while blocking cross-user access.
  - `dashboard/services/process_monitor_service.py`, `dashboard/routers/processes.py` (`GET /api/processes`, `POST /api/processes/jobs/{job_id}/cancel`), `partials/modals/process_monitor_modal.html`, `process_monitor.js`, and `process_monitor.css` expose live job/DVR/AI health, stall indicators (`>= 30s`), and role-scoped visibility (`ADMIN` sees all core + user processes; `VIEW` sees only own jobs).
- **Milestone 3 — CLI RBAC Auth & `--no-layers` Parity (`AUD-13`)**:
  - `intelligent_tracker/cli/http_client.py` (stdlib-only, zero `dashboard/` imports) provides `CliAuthConfig`, `add_auth_arguments` (`--token`/`IT_AUTH_TOKEN`, `--password`/`IT_AUTH_PASSWORD`, `--username`/`IT_AUTH_USERNAME`), and `CliHttpClient` calling `urllib.request.urlopen` directly with Bearer auth, lazy `POST /api/auth/login` cookie (`it_session`, `it_csrf`) + `X-CSRF-Token` double-submit support, and clear `401`/`403` hints.
  - Wired across `ctl.py`, `ctl_world.py`, `ask.py`, and `ctl_record.py` (including `record start --no-layers` sending `record_layers: False`), verified under `IT_AUTH_MODE=enforce` in `tests/test_step4_session5_cli_auth_and_layers.py`.

---

## 14. Session 6 Audit Snapshot (`OBS-134`–`162`, `AUD-14`–`22`, `TRC-024`–`031`)

> **Audit Basis**: Cross-layer read-only audit of `feature/debug-session-6-applications` (`HEAD` `eeecbbb`). Triaged `20` active bug findings (`18` product `OBS-134`–`159`, `OBS-146` + `2` DevTools HUD `OBS-153`–`154`), `9` additional runtime/concurrency/API defects (`AUD-14`–`22`) + `TRC-024`–`031`, and `9` open ideas (`7` product + `2` DevTools HUD). Scheduled into `.TODO/session6_rbac_multiview_dvr_studio_and_perf_master_roadmap.md` (`ADR-26`, Step 1 active: `.TODO/step_1_session6_rbac_multiview_dvr_and_concurrency.md`), with the `4` DevTools HUD items isolated in `Related plan: debug_hud_session6_backlog`.

### Verified `P0`–`P2` Symptom-to-Root-Cause Matrix (`OBS-134`–`159`, `OBS-146`, `AUD-14`–`22`, `TRC-024`–`031`)

| ID(s) | Sev | Area / Symptom | Verified Root Cause (`file:line`) | Target Step |
| :--- | :--- | :--- | :--- | :--- |
| **`OBS-152`** | **P0** | Logout in `superuser`/`--debug` stays `ADMIN`; `VIEW` UI & `/ws/multiview` leak mutations/access | `dashboard/server.py:120-128` sets `IT_AUTH_MODE="superuser"`; `dashboard/services/auth_service.py:276-278` short-circuits cookies; `dashboard/routers/auth.py:88-93` hardcodes `{"role": "VIEW"}` while `/api/auth/status` returns `ADMIN`; `dashboard/static/js/auth_session.js:12-20` locks only 7 buttons; `dashboard/routers/multiview.py:24-34` skips `authenticate_websocket_ctx`. | Step 1 (M1) |
| **`OBS-143`** | **P0** | `2x2`/`3x3`/`4x4` multiview streams crash/freeze while `1x1` works | `dashboard/services/multiview/telemetry_sender.py:125-136` awaits timed-out sends unconditionally under `_send_lock`; `dashboard/services/multiview/session.py:257-286` retains stale `_last_sent_seq` across tier switches (`4x4 -> 2x2`); `dashboard/static/js/camera_grid.js:79-91` hibernation race clears overlays. | Step 1 (M2) |
| **`OBS-144`** | **P0** | Rec button hangs across grids; `AI OFF` shows in `Full Realtime`; recorded cameras go `"OFFLINE removed"` on `AI OFF`->`ON` | `dashboard/static/js/camera_grid.js:304` overwrites `recordingByCamera` via stale `lastRenderArgs.activeCameras`; `dashboard/static/js/camera_recording.js:180-238` leaves `#btn-record-start` disabled; `dashboard/static/js/multiview/grid_tile_overlay.js:112-120` renders `AI ON/OFF` from `armed` not `ai_active`; `dashboard/camera_pool.py:193-201` calls `restart_stream` (`stream_pool_coordinator.py:161-170`), causing `session.py:319-327` to emit `offline/removed` and `_release_camera(cam_id)`. | Step 1 (M2) |
| **`OBS-146`** | **P1** | Live recordings play noticeably faster than real time at `1x` | `dashboard/services/stream_recording.py:304-307` prefers nominal `source_fps` (`30`/`20`) over `measured_fps`; `intelligent_tracker/video/_dvr_ffmpeg_helpers.py:36-46` feeds rawvideo with fixed `-r {fps}` while `StreamWorker` drops frames behind `maxsize=1`. | Step 1 (M1) |
| **`OBS-156`** | **P1** | Active recording in `#videos` does not update live even after switching away/back | `#videos` has no DVR manifest polling; `scrubber_library_bridge.js:194` & `video_scrubber.js:237-269` skip refreshing active DVR playback on tab return (`nav_tabs_manager.js:13-45` 2s dedup); `dvr_mse_player.js:209-213` calls `syncMediaDuration()` while `sb.updating===true`; `dvr_library_bridge.js:50-63` lacks `onError` retry. | Step 1 (M2) |
| **`OBS-155`**, **`AUD-21`** | **P1** | `#btn-live-dvr-open-studio` blocked by `#videos` filters; `/detections` `404`; `video-seek-request` filtered `404` | `camera_recording.js:124-134` hits 2s `/api/videos` dedup; `video_scrubber.js:136-142` & `scrubber_library_bridge.js:310-313` query filtered DOM `.video-file-card` and fall back to `/videos/<fn>` (`404`); `scrubber_overlay.js:165-173` fetches `/detections` without `is_recording` guard (`404`). | Step 1 (M2) |
| **`OBS-147`**, **`AUD-19`** | **P1** | `"Run Batch Analytics"` & `/transcode` on active DVR recording return `404` instead of `409` | `dashboard/routers/video_jobs.py:83-88,158-161` check `os.path.exists(path)` (`404`) without/before `find_active_recording_for_file` (`409`); `video_jobs_ui.js:152`, `scrubber_library_bridge.js:80`, and `video_library.js:448-452` keep Analyze/Add-Camera/Delete enabled on `is_recording`. | Step 1 (M2) |
| **`AUD-14`–`18`**, **`AUD-20`**, **`AUD-22`**, **`TRC-024`–`031`** | **P1** | Lock-held C++/FFmpeg/SQLite calls, stale `mono_ts`, RTSP read spin, duplicate probe traces, unpersisted `overlays` | `capture_worker.py:340-346` & `video/lifecycle.py:103-121` release `_cap` under `_lock` and exit on RTSP exhaustion without clearing `_running`/`None`; `intelligent_tracker/lifecycle.py:162-215` holds `_lock` across `pause()` & SQLite; `stream_recording.py:163-173` holds `_lock` across `dvr_ring.py:203-227` FFmpeg/disk sync; `async_inference_worker.py:94-140` passes submit `mono_ts`; `camera_source_bootstrap.py:143-150` + `hardware_watcher.py:23` spam duplicate `PROBE_TIMEOUT` traces; `stream_media.py:89-115` keeps `overlays` in memory only & `camera_diagnostics.py:222` reads `camera_configs` unlocked. | Step 1 (M1) |
| **`OBS-157`** | **P1** | DVR swap/Single/2x2 pushes pane outside `#video-wrapper` | After `13c4904`, `hud_hub_manager.js:216-239` still applies raw `left`/`top` without edge clamping (`<571px` or corner snap); `live_dvr.css:70-83` omits `grid-template-rows: minmax(0, 1fr)`; `camera_grid.js:247-250` leaves DVR timeshift active on `1x1 -> 2x2`. | Step 2 |
| **`OBS-158`**, **`OBS-159`** | **P1** | Repositioning HUDs breaks across layouts and shifts opposite/inward on letterboxed streams | `#live-hud-reposition-layer` (`live.html:54`, `hud_hubs.css:9-17`) mounts on `#video-wrapper` instead of `#live-stream-pane` `computeContainBox()` rect (`interactive_canvas.js:25-33`), `live_hud_reposition.js:141-148` lacks layout/resize listeners, and `canvas_hud_overlay.js:119-122` vs `studio_hud_tool.js:104-106` mix CSS-px vs source-px `cardW` clamping. | Step 2 |
| **`OBS-136`**, **`OBS-137`** | **P1/P2** | `#studio` Camera BEV & World Map freeze/omit live objects & Tripwires | `processing_mode_service.py:119-120` disables vision on `#studio` in `focus_only`; `bev_minimap.js:196-199` & `app.js:186-187` drop non-`#live` camera WS telemetry; `bev_minimap.js:230-268`, `world_minimap.js:265-298`, and `minimap.py:195-209` omit tripwires. | Step 2 |
| **`OBS-138`**, **`OBS-139`** | **P1** | Studio HUB preview flickers/disappears; Studio pills silently hide `#live` BEV/Preview | `studio.js:322-324` redraws with `cursorPt=undefined`; `studio_canvas.js:204-206` double-binds pointer+mouse; `unified_canvas_overlay.js:271-274` omits `bev_hub`/`preview_hub` in Studio; `studio_overlays.js:50-51,74` AND-gates Studio `visible` with `#live` checkboxes & overwrites pills using `#live` camera ID; `hud_hub_manager.js:228-231` never un-hides `bevPip`. | Step 2 |
| **`OBS-142`** | **P1** | Process Monitor `X` unstyled/misplaced; Host `CPU` stuck at `0.0%` | `intelligent_tracker/lifecycle.py:106-108,224-227` calls `cpu_percent(interval=None)` on a fresh `psutil.Process` every call; `process_monitor_modal.html:11` uses unstyled `.modal-close` inside a `div` inheriting `flex: 1` (`modals.css:66-69`). | Step 2 |
| **`OBS-134`**, **`OBS-135`**, **`OBS-149`** | **P1/P2** | `#journey-suggest-list` under `#journey-filters-bar`; `.header-right` crushes tabs/header; long `.video-meta-badge` overflows card | `.glass-panel` `backdrop-filter` stacking context (`tokens.css:57-65`) traps `#journey-suggest-list` (`topology.css:202-207`); `layout.css:210` `flex-shrink: 0` + `responsive.css:70-73` `60px`/`56px` height without `flex-direction: row`; `video_library_and_markers.css:67-82` lacks `min-width: 0` / ellipsis on `.video-meta-badge`. | Step 2 |

### Locked Session 6 Roadmap & Tooling Blind-Spot Upgrades
- **Master Roadmap (`.TODO/session6_rbac_multiview_dvr_studio_and_perf_master_roadmap.md`)**:
  - **Step 1 (Completed)**: `OBS-152`, `OBS-143`, `OBS-144`, `OBS-146`, `OBS-156`, `OBS-155`, `OBS-147`, `AUD-14`–`22`, `TRC-024`–`031`.
  - **Step 2 (Completed)**: Live/Studio HUDs, BEV & Layout Polish (`OBS-157`–`159`, `OBS-136`–`139`, `OBS-142`, `OBS-134`, `OBS-135`, `OBS-149`).
  - **Step 3 (Completed — `.TODO/step_3_session6_perf_and_process_controls.md`)**: `Full Realtime` Perf Scaling (`OBS-141`) & Process Monitor Active Controls (`OBS-145`).
  - **Step 4 (Completed — `.TODO/step_4_session6_zones_hub_styling_and_video_studio.md`)**: Persistent Studio Config & Video-Scoped Studio/Metadata (`OBS-162` active/inactive Zones & Tripwires, `OBS-140` Studio HUB drag/styling, `OBS-148`/`150`/`161` `transcode_root`-keyed HUB timeline, metadata search/group, and video-scoped `#studio` edits).
  - **Skills Repo (`Related plan: debug_hud_session6_backlog`)**: `OBS-151`, `OBS-153`, `OBS-154`, `OBS-160`.

### Step 3 Completed Contracts (`step_3_session6_perf_and_process_controls`, `OBS-141`, `OBS-145`)
- **Scaled `Full Realtime` Scheduler & Shared ONNX Session Pool (`OBS-141`, `39d9bba`)**:
  - `intelligent_tracker/onnx_session_pool.py` (`compute_onnx_thread_budget`, `get_shared_onnx_session`, `clear_shared_onnx_sessions`, `get_session_pool_stats`) shares cached `ort.InferenceSession` instances across `OnnxDetector` (`onnx_detector.py`) and `OnnxReIDExtractor` (`onnx_extractor.py`, with `DirectMLExecutionProvider` parity) using explicit `intra_op_num_threads` / `inter_op_num_threads` bounds; `YuNetFaceDetector` (`yunet.py`) serializes stateful `setInputSize`+`detect` under `self._lock`.
  - `intelligent_tracker/pipeline/analytics_scheduler.py` scales `max_concurrent_inferences` with CPU cores (`min(8, max(2, cores // 2))`) and `global_fps_budget >= max_concurrent * 15.0`, raises `full_realtime` `P2` `NORMAL` target FPS to `5.0`, and derives `ELEVATED` utilization from `rolling_fps / global_fps_budget` to eliminate false slot-saturation shedding.
- **Decoupled Per-Track Re-ID Cadence & `StreamWorker` I/O Offload (`OBS-141`, `72472ac`)**:
  - `intelligent_tracker/matching/_reid_cadence.py` (`ReidCadencePolicy`) is composed onto `GalleryMatcher` (`gallery.py`, bare defaults `0.0` for legacy tests; live pipeline defaults `locked_interval_s=1.0`, `unmatched_interval_s=0.35` via `bundle.py` `build_reid()`) to skip redundant `DualModel` extractions on locked tracks while preserving `LockedIdentity`, periodic `contradict_m` checks, and gallery-reload resets.
  - `dashboard/services/stream_worker_io.py` (`AsyncThumbnailDispatcher`, `resolve_raw_frame_ref`) offloads multiview thumbnail encoding and skips idle full-frame copies in `stream_worker.py`; `stream_recording.py` caches `get_status()` disk `stat()` calls for `0.5s` (invalidated on `start()`/`stop()`).
- **Process Monitor Active Controls, DVR Finalize & RBAC (`OBS-145`)**:
  - `dashboard/services/dvr_service.py` (`get_session_for_finalize`), `dashboard/services/recording_dvr_bridge.py` (`is_stream_dvr_owner`, `stop_or_finalize_dvr_session`), and `dashboard/routers/dvr.py` (`POST /api/dvr/{dvr_id}/finalize`, `ADMIN` + CSRF) delegate owned active recordings to `StreamManager.stop_recording()` and release orphan/detached writers outside locks; `process_monitor_service.py` enriches `dvr_rings` with `is_recording_owner`, `is_orphan`, and `can_stop`; `intelligent_tracker/lifecycle.py` `hibernate_all_idle()` skips actively recording streams (`skipped_recording`).
  - `dashboard/static/js/process_monitor_controls.js` (`window.ProcessMonitorControls`), `process_monitor.js`, `process_monitor_modal.html`, `process_monitor.css`, and `auth_view_guards.js` add consequence-explicit `ConfirmDialog` prompts (with `Escape` isolation) for Job Cancel, DVR Stop / Orphan Finalize, Live AI mode switching (`ProcessingModeUI.refresh()` sync), Hibernate Idle, and Per-Camera Evict, all gated behind `ADMIN` RBAC and locked in `VIEW` mode.
- **Tooling Blind-Spot Upgrades**: Extend `dvr_concurrency_and_rbac_probe` (superuser logout step-down, `/ws/multiview` auth, active-DVR `409` `/analyze` & `/transcode`), add `multiview_churn_and_recording_probe` (`3x3 -> 1x1 -> 4x4 -> 2x2` tier switch, slow-client skip, stream-restart grace, `1x` wall-clock recording duration ratio), add filtered `#videos` DVR/HUD Node VM tests, and add CDP `elementFromPoint`, multi-viewport (`580`/`768`/`1080`/`1280px`) header, and 4:3 letterbox HUD coordinate parity checks.

### Step 4 Completed Contracts (`step_4_session6_zones_hub_styling_and_video_studio`, `OBS-140`, `OBS-148`, `OBS-150`, `OBS-161`, `OBS-162`)
- **Active / Inactive Spatial Zones & Tripwires (`OBS-162`, `ca53b18`)**:
  - `intelligent_tracker/repositories/spatial_schema.py` (`migrate_v8_spatial_active`) bumps `SCHEMA_VERSION = 8` with idempotent `active INTEGER DEFAULT 1` on `spatial_zones` and `spatial_tripwires`; `ZoneROI.reset_occupancy()` clears live occupancy on deactivation without deleting historical sightings/alerts; `zone_stats.py` and `frame_overlay.py` skip inactive items; `#studio` (`studio_overlays.js`, `studio_canvas.js`) renders dimmed/dashed toggle cards (`showInactive: true`) while `#live` (`unified_canvas_overlay.js`, `telemetry.js`) hides inactive items.
- **Studio HUB Drag-Reposition & Styling (`OBS-140`, `b42be30`)**:
  - `dashboard/schemas_hubs.py` (`HubStyle`, `validate_hub_entry`) validates `bg_color`, `bg_opacity` (`0.0..1.0`), and `text_color` persisted through `CameraConfigStore`; `dashboard/static/js/hub_style_helper.js` (`window.HubStyleHelper`) and `dashboard/static/js/studio_hub_drag.js` (`window.StudioHubDrag`) add direct canvas drag-repositioning and popover styling for built-in and custom HUBs in `#studio`.
- **Video-Scoped Metadata, Sparse HUD Timeline & Isolated `#studio` Video Editing (`OBS-148`, `OBS-150`, `OBS-161`)**:
  - `intelligent_tracker/repositories/video_schema.py` (`compute_transcode_root`, `video_metadata` table) and `intelligent_tracker/repositories/video_metadata_repo.py` (`VideoMetadataMixin`, composed into `TrackerDB`) persist `hubs_json`, `hud_timeline_json`, `zones_json`, `tripwires_json`, and `hud_tags_json` keyed by canonical `transcode_root` with rollback-safe writes.
  - `dashboard/services/video_hud_timeline.py`, `dashboard/services/live_recording_metadata.py`, `dashboard/services/stream_recording.py`, and `dashboard/stream_manager.py` snapshot initial `overlays.hubs` + sparse `{time, hubs}` timeline entries on mid-recording HUB changes and persist `video_metadata` outside locks on finalize.
  - `dashboard/services/video_scenario_service.py`, `dashboard/routers/video_scenarios.py` (`GET/PUT /api/video-scenarios/{filename}`, `PUT /api/videos/{filename}/metadata/hubs`, mounted via `videos.py` with zero `app.py` growth), and `dashboard/services/video_library_metadata.py` (`build_video_metadata_index`, `enrich_video_entry`) enrich `GET /api/videos` with `hud_titles`, `hud_labels`, `hud_tags`, and `has_video_metadata` while preserving `OBS-110` `400` camera-only isolation on `/api/scenarios/*`.
  - `dashboard/static/js/video_hud_overlay.js` (`window.VideoHudOverlay`) and `dashboard/static/js/video_studio_bridge.js` (`window.VideoStudioBridge`) render video-scoped zones/tripwires and time-resolved `hud_timeline` HUBs on `#scrubber-overlay-canvas` with `#video-hud-reposition-layer` handles, add HUD search & `hud_tag` grouping in `#videos`, and route `#studio` video-channel edits to `/api/video-scenarios/*` and `/api/videos/*/metadata/hubs`.

---

## 15. Session 7 Empirical Performance & Cross-Layer Audit Snapshot (`OBS-166`, `OBS-165`, `OBS-164`, `OBS-163`, `OBS-135`, `OBS-111`, `AUD-23`–`28`)

> **Audit Basis**: Cross-layer read-only audit + empirical Windows `.venv` micro-benchmark of `feature/debug-session-6-perf-improvements` (`HEAD` `f655011`). Triaged `6` active observations (`5` findings `OBS-166`, `OBS-163`, `OBS-135`, `OBS-165`, `OBS-111` + `1` idea `OBS-164`), `6` additional audit findings (`AUD-23`–`28`), `2` active `scan` architectural defects (`DEFECT-001`, `DEFECT-002`), and `TRC-032`/`TRC-034` into `.TODO/session7_perf_profiler_rbac_and_ux_master_roadmap.md` (`ADR-27`, Step 1 active: `.TODO/step_1_session7_perf_bottlenecks_rtsp_and_probes.md`) and `Related plan: debug_hud_perf_inspector_and_reopen_lifecycle_plan` (`system-diagnostics`).

### Empirical `OBS-166` Benchmark Results (Isolated `.venv`, Copy of `data/debug_session/tracker.db` `181.57 MB`)

| Benchmark Scenario | Measured Result | Key Observation |
| :--- | :--- | :--- |
| `SyntheticFrameGenerator.read()` / `cv2.imencode` | `1.34 ms` mean / `0.78 ms` mean | Raw frame generation and JPEG encoding are fast. |
| 1-cam `VideoSource("synthetic", fps_limit=30.0)` | `30.00 FPS` (`frames_dropped=0`) | Capture pacing reaches target `30 FPS` solo. |
| 1-cam `CameraPool` synthetic + real `181.57 MB` DB copy | `tel.fps=29.1`, `worker_fps=30.00`, `drops=0/165` | DB size alone does not collapse synthetic FPS. |
| `cam_01` + armed `custom_test` (`yolov8` MP4 `CachedReplayProvider`, `focus_only`) | **`tel.fps=10.4`**, **`worker_fps=5.00`**, `lag=172.0–859.0 ms`, `drops=37/72` | **Exact reproduction of `OBS-166` (`10.4 FPS`)** under replay + concurrent DB writes. |
| `sys._current_frames()` sampling (`45` samples / `3.0s`) | **`124.4%` combined thread time** in `file_detection_replay.py:208-269` (`60.0%` `_read_db_version_token` + `42.2%` `build_step_result` + `22.2%` `lookup_tracks`) | Global `(conn.total_changes, PRAGMA data_version)` thrash reloads & `json.loads()` multi-MB `frame_detections_json` **twice per frame**. |
| `SELECT COUNT(*) FROM world_timeline_events WHERE is_read = 0` (`184,696` rows) | **`86.11 ms`** per `1.0s` TTL | Full table scan (missing `is_read` index). |
| `ConfidenceEngine._persist_state()` (`confidence.py:123`) | **`15.6%`** of `async-inference-worker` samples | Sync SQLite `COMMIT`s bump `PRAGMA data_version`, feeding the replay reload loop. |
| `FrameProcessor.step()` on synthetic | `med=4.66 ms`, **`p95=48.91 ms`** | CPU `DualModel` ONNX + YuNet spikes on synthetic targets. |

### Verified `P0`–`P2` Symptom-to-Root-Cause Matrix (`OBS-166`, `OBS-163`–`165`, `OBS-135`, `OBS-111`, `AUD-23`–`28`)

| ID(s) | Sev | Area / Symptom | Verified Root Cause (`file:line`) | Target Step |
| :--- | :--- | :--- | :--- | :--- |
| **`OBS-166`** | **P0** | Synthetic `cam_01` collapses from `30.0 FPS` to **`10.4 FPS`** (`worker_fps=5.0`, `lag=172–859 ms`); no built-in stage profiler | `dashboard/services/file_detection_replay.py:208-269` invalidates parsed `frame_detections_json` on global `(total_changes, PRAGMA data_version)` and reloads twice per frame (`124.4%` stack time). Compounded by unindexed `world_timeline_events.is_read` (`86.11 ms`), `ConfidenceEngine._persist_state()` (`15.6%`), `SyntheticFrameGenerator` gradient rebuild + `CaptureReadGuard` 2-thread hop, and uncoalesced `app.js:196-216` `syncCanvas()` reflows. | Step 1 (M1–M3) |
| **`AUD-23`**, **`TRC-032`**, **`TRC-034`** | **P0** | Infinite RTSP `401` / USB reconnect loops | `intelligent_tracker/video/capture_worker.py:202-209` sets `self._running = False` without `self._eof = True` after exhausting `max_reconnect_attempts`; `intelligent_tracker/video/source.py:94-97` immediately calls `self.start()` again. | Step 1 (M1) |
| **`OBS-163`** | **P0** | `superuser -> VIEW` logout breaks Observations HUD **Confirm**; restart shows `VIEW` yet allows Confirm; RTSP `401` spam | `dashboard/services/auth_middleware.py:130-137` rejects `PATCH /api/diagnostics/observations/{id}` with `403` in `VIEW`; `hud_drawer_actions.js:128-133` ignores HTTP errors and prints `"Confirmed"`; `_EPHEMERAL_SESSION_SECRET` rotates on restart (`auth_service.py:22,184-186`) invalidating `it_view_stepdown` while `auth_session.js:229-255` never refreshes on reconnect; RTSP spam comes from `AUD-23`. | Step 2 + HUD Plan |
| **`AUD-24`** | **P1** | `multiview_churn_and_recording_probe` fails post-`f073425` | `dashboard/services/multiview/telemetry_sender.py:171-173` guards `_last_sent_seq` on `isinstance(active, dict) and cam_id in active`, breaking `.diagnostics/probes/multiview_churn_and_recording_probe.py:161-168` (stub omits `_active`). | Step 1 (M1) |
| **`AUD-25`** | **P1** | Unbounded recording buffer, FFmpeg `_io_lock` block, teardown race, `stat()` under lock | Unbounded `_recorded_frames` (`stream_recording.py:108,186`); `_io_lock` held across blocking `stdin.write` (`_dvr_ffmpeg_helpers.py:56-63` vs `dvr_ring.py:66-70`); `stream_manager.py:294` joins `1.6s` < `StreamWorker` `2.0s` teardown; `status()` holds `_lock` across `stat()`/`proc.poll()`. | Step 1 (M2) |
| **`OBS-135`** | **P1** | Reopened: `.header-right` (`946px`) crushes `#nav-tabs-container` (`84px`) at `1080px` and `1281px` | `responsive.css:6-14` & `responsive_patterns.css:87-91` compact only at `<= 1280px` leaving `1281–1360px` full-text (`flex-shrink: 0`); `1025–1080px` column wrap omits `width: 100%` on `.nav-tabs-container`; `#btn-open-enrollment` text contrast issue visible in `OBS-135-1.png`. | Step 3 |
| **`OBS-165`** | **P1** | Disabled buttons (`#btn-video-analyze`, etc.) keep pointer cursor & hover glow | `dashboard/static/css/components.css:5-73` sets `cursor: pointer` with no `:disabled` rule and omits `:not(:disabled)` on `:hover` rules (`components.css`, `vms_grid.css`, `review.css`, `scrubber.css`, `camera_ai_config.css`); minor JS guard gaps in `video_jobs_ui.js:155` & `scrubber_library_bridge.js:80`. | Step 3 |
| **`AUD-26`** | **P1** | Residual RBAC UI guard gaps & logout bug | `studio_hub_drag.js:79-132` lacks `AuthSession.isAdmin()` guard; `VIEW_LOCKED_SELECTORS` (`auth_view_guards.js:9-94`) omits `.overlay-feature-pill[data-hub-id]`, `#btn-live-title-edit-camera`, `#live-overlay-control-bar input[type="checkbox"]`, `#btn-resume-processing-mode`, `#btn-snapshot-save`, and video action buttons; `admin_config_modal.js:285-288` treats boolean `AuthSession.logout()` return as status object. | Step 2 |
| **`OBS-164`** *(Idea)* | **P2** | No UI recovery from `superuser` step-down without clearing cookie | Add `POST /api/auth/resume-superuser` (strictly `resolve_auth_mode() == 'superuser'`, `ctx.auth_method == 'view_stepdown'`, same-origin check) and conditional button in `admin_modals.html` / `admin_config_modal.js`. | Step 2 |
| **`OBS-111`** | **P2** | HUD Reopen cannot Undo or re-confirm; unclear edit/follow-up semantics | `hud_drawer_actions.js:134-139` clears `lastUndo = null` on `reopen`; `observation_store.py:45,288-289` forbids `open -> confirmed`; no in-HUD Undo or immutable-original-wording follow-up flow. | HUD Plan |
| **`AUD-27`** | **P2** | Session 6 frontend contract & reconnect churn | `hud_hub_manager.js:326` calls missing `window.Studio.getState()`; `video_hud_overlay.js:147-162` lacks `ResizeObserver`/`.active`; `live_player.js:218-230` omits `?annotated=false`; stale `"read-only"` copy (`studio.js:304`); duplicate `/api/processes` boot fetch (`process_monitor.js:307`); `bev_minimap.js:247` misses `trk.track_id`; `app.js:106,292` forces MJPEG reconnect on tab switch. | Step 1 (M3) |
| **`AUD-28`**, **`DEFECT-001/002`** | **P2** | `SILENT_SHAPE_SKIP` defects, `503` mapping, router DI | `matching/session_gallery.py:106` & `_gallery_snapshot.py:82` skip mismatched shapes silently; `video_scenarios.py:68-90` misses `RuntimeError -> 503`; `compute_transcode_root("..")` edge case; `processes.py:48` calls `_resolve_dvr_service(request)` directly instead of `Depends(...)`. | Step 1 (M1) |

### Locked Session 7 Master Roadmap & Tooling Blind-Spot Upgrades
- **Product Repo (`.TODO/session7_perf_profiler_rbac_and_ux_master_roadmap.md`)**:
  - **Step 1 (Completed — `.TODO/step_1_session7_perf_bottlenecks_rtsp_and_probes.md`)**: M1 Replay cache/index/RTSP/probe/scan fixes (`OBS-166`, `AUD-23`, `AUD-24`, `AUD-28`, `DEFECT-001/002`); M2 `StageProfiler` + Process Monitor Perf Panel + concurrency hardening + `pipeline_perf_and_replay_probe` (`OBS-166`, `AUD-25`); M3 `#live` `rAF` render coalescing + `AUD-27` contract cleanups.
  - **Step 2 (Completed)**: Loopback `/api/diagnostics/*` decoupling w/ same-origin + `X-Diagnostics-Client: hud` guard (`OBS-163`), `POST /api/auth/resume-superuser` (`OBS-164`), `AuthSession` reconnect refresh & logout return fix, and `AUD-26` RBAC UI guard parity.
  - **Step 3 (Completed)**: `1025–1600px` fluid header compaction (`flex: 0 0 auto` + `.telemetry-pill` hidden + `.connection-status-pill` capped so `#nav-tabs-container` keeps `47.7%–97.0%` width and `connStatusPopoverCleared: True`), `#btn-open-enrollment` `#ffffff` contrast (`OBS-135`), universal `:disabled` / `:not(:disabled):hover` button CSS + `video_jobs_ui.js` / `scrubber_library_bridge.js` disabled-state guards (`OBS-165`), `tests/test_step3_session7_header_and_disabled_ux.py`, single-session multi-viewport `header_and_disabled_ux_cdp_probe` (`13` viewports; raised from `9` viewports / `28.1s` initial baseline in `6cfe89a`), and macOS OpenCV `avc1` fallback in `spa_nine_tab_cdp_probe._write_synth_mp4`.
- **Skills Repo (`Related plan: debug_hud_perf_inspector_and_reopen_lifecycle_plan`)**:
  - **M1**: `X-Diagnostics-Client: hud` header, HUD HTTP error surfacing, Undo on Reopen/Confirm, immutable original wording + follow-up entries (`OBS-111`, `OBS-163`), and `py.cmd`/`py.sh` workspace `.venv` auto-resolution.
  - **M2**: Opt-in `hud_perf.js` Performance Inspector (`rAF` FPS, Long Tasks, fetch p95, WS rate, host `/api/diagnostics/perf`) + `diagnose.py perf` (`sample-stacks`, `db-audit`, `observations attach-perf`).

---

## 16. Session 8 Audit Snapshot (`OBS-167`–`171`)

> **Audit Basis**: Offline `diagnose.py audit-brief --skip-audit` baseline, `5` HUD observations (`OBS-167`–`171`, `rec-922912`, screenshots `OBS-167-1.png` through `OBS-171-2.png`), and cross-layer code inspection. Product fixes landed across `.TODO/session8_wipe_bev_offline_and_hud_upload.md` (M1–M3: `adb63bf`, `9fa5640`, `789b1e7`) and `.TODO/regress_audit_session8_followups.md` (M1–M14). In `.diagnostics/observation_catalog.json`, `OBS-168` and `OBS-171` are marked `resolved`; `OBS-167` and `OBS-170` remain `triaged` pending live re-check; `OBS-169` remains `triaged` for the external `system-diagnostics` plan (`hud_picked_element_overlay_compositing`).

### Verified `P0`–`P2` Symptom-to-Root-Cause Matrix (`OBS-167`–`171`)

| ID(s) | Sev | Area / Symptom | Verified Root Cause (`file:line`) | Status / Target Plan |
| :--- | :--- | :--- | :--- | :--- |
| **`OBS-167`** | **P0** | Maintenance Wipe stalls HTTP server `30.5s`, returns `"Wipe partial: removed 2 target(s)."`, duplicates banner, leaves controls unlocked & drops errors | `dashboard/routers/admin_config.py:52-59` (`async def wipe_admin_data`) executes sync `wipe_custom_data()` directly on the asyncio event loop (`30,524 ms`, blocking concurrent `/api/auth/status` and `/api/cameras/cam_01/diagnostics`). `data_reset_service.py:104-121,238-259` performs double recursive `rglob("*")` across ~6,474 files, hits Windows `WinError 32` unlinking live `tracker.db`, and calls `shutil.rmtree()` without `onexc`. `admin_config_modal.js:219-243` lacks in-flight disabling, discards `data.errors`/`data.removed`, and writes the same summary to both `#admin-modal-feedback` and `#admin-wipe-result`. | **Fixed + hardened** (Session 8 M1–M2 + follow-ups M1–M2, M6–M7, M9; catalog: `triaged`) |
| **`OBS-170`** | **P1** | HUD `"Full page"` capture save fails with `"Capture failed (400): body is not valid JSON"` | `dashboard/services/diagnostic_bridge.py:102,293-309` enforces a single `MAX_BODY_READ = 65537` cap across all `/api/diagnostics/*` routes instead of the route-aware `8 MiB` screenshot/import cap from `system-diagnostics/scripts/connector_templates_obs.py:28-43`, truncating base64 PNG JSON mid-stream before `json.loads()` in `observation_screenshots.py:231-234`. | **Fixed + hardened** (Session 8 M1 + follow-up M10; catalog: `triaged`) |
| **`OBS-171`** | **P1** | Custom text labels (`"Ceiling is here"`, `"This is the main Camera"`) and BEV Minimap stay visible over `"Camera Offline / Unavailable"` | `LivePlayer.showOfflinePoster()` (`dashboard/static/js/live_player.js:118-123`) swaps `#live-stream-img` to a `640x480` `OFFLINE_POSTER_SVG` so `naturalWidth === 640 > 0`. `InteractiveCanvas`/`UnifiedCanvasOverlay.renderScene()` (`unified_canvas_overlay.js:273-276`) lack an offline guard and keep drawing `HudHubManager.drawCustomHubs()`. `StudioOverlays.syncLiveBevPip()` (`studio_overlays.js:45-60`) lacks an offline guard and retains stale `state.overlays.bev_minimap === true` on `404`. | **Resolved** (Session 8 M3 + follow-ups M3, M8; catalog: `resolved`) |
| **`OBS-168`** | **P1** | Disabled tripwire still renders on BEV Minimap; Live video overlay toggles do not affect BEV | `dashboard/static/js/bev_minimap.js:111-156` (`drawProjectedZones`, `drawProjectedTripwires`), `intelligent_tracker/world/_minimap_tripwires.py:6-24`, `intelligent_tracker/world/minimap.py:113-128`, `intelligent_tracker/world/_minimap_render.py:106-127`, and `intelligent_tracker/homography.py:244-267` omit `active !== false` filtering. `StudioOverlays.syncLiveBevPip()` never passes Live overlay visibility flags (`zones`, `tripwires`, `trails`, `bboxes`, `track_ids`) into `BEVMinimap.render()`. | **Resolved** (Session 8 M3 + follow-up M11; catalog: `resolved`) |
| **`OBS-169`** | **P2** | HUD `"Shot picked"` on `#live-stream-img` omits overlapping sibling overlays (BEV minimap, annotations) | `system-diagnostics/assets/hud_capture.js:6,108-112` takes the `CAP_MEDIA` fast-path for `<img>`/`<canvas>`/`<video>` (`drawImage` on `#live-stream-img` alone); `capSubtree` clones only the target element's subtree rather than compositing overlapping siblings within its bounding rect. | **Follow-up** (`system-diagnostics`: `hud_picked_element_overlay_compositing`; catalog: `triaged`) |
