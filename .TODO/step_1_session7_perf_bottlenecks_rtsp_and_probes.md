# Step 1 (Session 7): P0 Performance Bottlenecks, RTSP Exhaustion, Stage Profiler, Concurrency & `#live` Render Coalescing

> **Master Roadmap**: `.TODO/session7_perf_profiler_rbac_and_ux_master_roadmap.md` (`Milestone 1 of 3`).
> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADR-27`) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§15).
> **Related Plan (`system-diagnostics`)**: `Related plan: debug_hud_perf_inspector_and_reopen_lifecycle_plan`.
> **Baseline Evidence (`f655011`, `181.57 MB` DB copy)**: 1-cam synthetic runs `30.00 FPS` solo, but adding armed `custom_test` (`CachedReplayProvider`) collapses `cam_01` to **`10.4 FPS`** (`worker_fps=5.0`, `lag=172–859 ms`) because `file_detection_replay.py:208-269` reloads & `json.loads()` `frame_detections_json` twice per frame on global `PRAGMA data_version` (`124.4%` stack time), compounded by unindexed `world_timeline_events.is_read` (`86.11 ms` / `184,696` rows) and `ConfidenceEngine._persist_state()` (`15.6%`).

---

## Pre-Flight Invariants
1. **Zero Near-Cap Growth**: Extract new helpers into dedicated modules (`intelligent_tracker/pipeline/stage_profiler.py`, `dashboard/static/js/process_monitor_perf.js`, `dashboard/static/js/live_render_scheduler.js`) rather than inflating `capture_worker.py`, `dvr_ring.py`, `app.js`, `studio.js`, `live_player.js`, or `video_library.js`.
2. **Dual-Clock Purity**: Keep all profiler intervals, TTLs, and `rAF` throttling on monotonic clocks (`time.monotonic()` / `performance.now()`); never leak monotonic timestamps into SQLite/domain events.
3. **Backward-Compatible Telemetry**: Preserve existing `telemetry.fps` contract while adding `ai_fps`, `worker_fps`, `drop_rate_pct`, and `stage_ms` fields.
4. **Strict Test Isolation**: Tests and probes MUST use `tempfile.TemporaryDirectory()` (never mutating live `configs/cameras.json` or `data/*.db`).
5. **Reused UI Surface**: Render the Pipeline Profiler inside existing `#modal-process-monitor` (no new competing modal or drawer).

---

## Milestone 1: P0 Replay Cache Thrash, SQLite Index, RTSP Exhaustion & Probe/Scan Fixes (`OBS-166`, `AUD-23`, `AUD-24`, `AUD-28`, `DEFECT-001/002`)
- [ ] **dashboard/services/file_detection_replay.py**: Replace global `(conn.total_changes, PRAGMA data_version)` invalidation in `_read_db_version_token()` / `ensure_loaded()` with a throttled (`>= 2.0s` TTL) `video_runs`-scoped revision check plus explicit `invalidate()` hook, and skip duplicate `ensure_loaded()` inside `build_step_result -> lookup_tracks` (counting `self._reload_count`).
- [ ] **intelligent_tracker/repositories/memory_schema.py**: Add idempotent `idx_world_timeline_events_is_read` helper (`CREATE INDEX IF NOT EXISTS idx_world_timeline_events_is_read ON world_timeline_events(is_read)`).
- [ ] **intelligent_tracker/repositories/schema_manager.py**: Bump `_migrate_user_version` to `SCHEMA_VERSION = 9` calling the `world_timeline_events(is_read)` index migration (preserving all existing v0–v8 rows).
- [ ] **intelligent_tracker/memory/confidence.py**: Raise default `persist_interval` to `5.0s` (keeping `force=(state.observation_count == 1)`) so routine confidence observations stop hammering SQLite with per-second `COMMIT`s.
- [ ] **intelligent_tracker/video/synthetic.py**: Cache the static `640x480` gradient/grid background buffer and `.copy()` it per frame instead of recomputing `np.linspace` and `28` `cv2.line` calls every `.read()`.
- [ ] **intelligent_tracker/video/capture_worker.py**: Bypass the `CaptureReadGuard` 2-thread handoff for pure in-memory `is_synthetic` sources, and set `self._eof = True` when `_handle_reconnection()` exhausts `max_reconnect_attempts` so `VideoSource.read()` stays stopped (`AUD-23`, `TRC-032`/`034`).
- [ ] **intelligent_tracker/matching/session_gallery.py**: Log a warning and increment a mismatch counter before `continue` on shape mismatch (`DEFECT-001`).
- [ ] **intelligent_tracker/matching/_gallery_snapshot.py**: Log a warning and increment a mismatch counter before `continue` on shape mismatch (`DEFECT-002`).
- [ ] **.diagnostics/probes/multiview_churn_and_recording_probe.py**: Add `_active={"cam_01": (None, 640)}` to the `_check_slow_client_skip` stub matching `telemetry_sender.py:171-173` (`AUD-24`).
- [ ] **dashboard/routers/video_scenarios.py**: Map `RuntimeError` from DB/storage unavailability to HTTP `503` (instead of uncaught `500`) (`AUD-28`).
- [ ] **intelligent_tracker/repositories/video_schema.py**: Reject `".."` / `"."` degenerate inputs in `compute_transcode_root()` (`AUD-28`).
- [ ] **dashboard/routers/processes.py**: Inject `_resolve_dvr_service` via `Depends(_resolve_dvr_service)` instead of calling it directly inside `get_processes_snapshot()` (`AUD-28`).
- [ ] **tests/test_step1_session7_perf_and_rtsp.py**: Add isolated unit/integration tests covering replay cache invariance under concurrent unrelated SQLite writes, `SCHEMA_VERSION = 9` `is_read` index plan (`USING INDEX`), throttled `ConfidenceEngine` persistence, cached synthetic background parity, RTSP `_eof = True` after exhaustion, `DEFECT-001/002` counters, and `AUD-28` router `503`/DI parity.

---

## Milestone 2: Built-In Pipeline Stage Profiler, Process Monitor Perf Panel, Concurrency Hardening & Perf Probe (`OBS-166`, `AUD-25`)
- [ ] **intelligent_tracker/pipeline/stage_profiler.py**: Create lightweight ring-buffered `StageProfiler` (`< 180L`) recording `capture_fps`, `worker_fps`, `ai_fps`, EWMA/p95 stage timings (`detect_ms`, `track_ms`, `reid_ms`, `analytics_ms`, `encode_ms`, `telemetry_ms`), `frames_dropped`, `drop_rate_pct`, and `replay_reloads` using `time.monotonic()`.
- [ ] **intelligent_tracker/pipeline/frame_processor.py**: Instrument `FrameProcessor.step()` sub-stages (`detect_ms`, `track_ms`, `reid_ms`, `analytics_ms`) via `StageProfiler` with negligible overhead when unqueried.
- [ ] **dashboard/services/stream_worker.py**: Track `worker_fps`, `encode_ms`, and `telemetry_ms` via `StageProfiler` without expanding `stream_worker.py` past soft cap.
- [ ] **dashboard/services/stream_telemetry.py**: Expose optional `ai_fps`, `worker_fps`, `drop_rate_pct`, and compact `stage_ms` in `build_stream_telemetry()` while preserving existing `fps` (`VideoSource.measured_fps`).
- [ ] **dashboard/services/process_monitor_service.py**: Surface per-camera `StageProfiler` snapshots (`capture_fps`, `worker_fps`, `ai_fps`, `drop_rate_pct`, `replay_reloads`, `stage_ms`, bottleneck label) in `GET /api/processes`.
- [ ] **dashboard/static/js/process_monitor_perf.js**: Create focused renderer (`< 200L`) displaying per-camera Pipeline Profiler / Bottlenecks rows (color-coded drop/lag/stage breakdown) inside `#modal-process-monitor`.
- [ ] **dashboard/static/js/process_monitor.js**: Wire `ProcessMonitorPerf.render()` cleanly into the existing modal refresh cycle (minimal hook).
- [ ] **dashboard/static/partials/modals/process_monitor_modal.html**: Add container slot for the Pipeline Profiler section inside `#modal-process-monitor` (reusing existing modal).
- [ ] **dashboard/services/stream_recording.py**: Cap `_recorded_frames` in-memory buffer to a bounded window (preventing unbounded RAM growth on long recordings), and move `stat()`/`proc.poll()` reads outside `StreamRecordingController._lock` (`AUD-25`).
- [ ] **intelligent_tracker/video/dvr_ring.py**: Avoid blocking `release()` on `_io_lock` when terminating a stalled FFmpeg process (`terminate()`/`kill()` before waiting on writer pipe cleanup) (`AUD-25`).
- [ ] **dashboard/stream_manager.py**: Align `StreamManager.stop()` worker join timeout (`>= 2.2s`) above `StreamWorker` sequential `_thumb_dispatcher` + `async_worker` teardown (`AUD-25`).
- [ ] **.diagnostics/probes/pipeline_perf_and_replay_probe.py**: Add workspace perf regression probe verifying (a) 1-cam synthetic `>= 25 FPS`, (b) synthetic `cam_01` + armed replay video under concurrent DB writes has `replay_reloads <= 1` and `cam_01 >= 22 FPS`, (c) indexed unread count `< 5 ms`, and (d) exhausted RTSP sets `_eof == True`.
- [ ] **tests/test_step1_session7_profiler_and_concurrency.py**: Add tests for `StageProfiler`, `GET /api/processes` perf payload, `_recorded_frames` cap, FFmpeg stalled-pipe `release()`, and `StreamManager.stop()` teardown ordering.

---

## Milestone 3: Frontend `#live` `rAF` Render Coalescing & Session 6 Contract Cleanups (`OBS-166`, `AUD-27`)
- [ ] **dashboard/static/js/live_render_scheduler.js**: Create compact scheduler (`< 150L`) coalescing WS telemetry redraws via `requestAnimationFrame` and caching `DOMRect` values via `ResizeObserver` so per-tick `getBoundingClientRect()` layout reads disappear.
- [ ] **dashboard/static/app.js**: Route WS telemetry `syncCanvas()` through `LiveRenderScheduler.schedule()`, and pass `forceReconnect = false` on healthy same-camera tab switches (`AUD-27`, minimal delta staying `< 350L`).
- [ ] **dashboard/static/js/interactive_canvas.js**: Consume cached rects from `LiveRenderScheduler` and cached overlay checkbox state rather than querying 10 DOM IDs every frame (`OBS-166`).
- [ ] **dashboard/static/js/telemetry.js**: Skip steady-state `isVisuallyClipped()` (`scrollWidth`/`clientWidth`) forced reflows when text is unchanged (`OBS-166`).
- [ ] **dashboard/static/studio.js**: Expose `getState()` on `window.Studio` and replace stale `"read-only"` video copy (`AUD-27`).
- [ ] **dashboard/static/js/hud_hub_manager.js**: Use `window.Studio.getState()` safely without dead-calling undefined API (`AUD-27`).
- [ ] **dashboard/static/js/video_hud_overlay.js**: Attach `ResizeObserver` on the video viewport in `syncRepositionLayer()` and toggle `.active` on `#btn-video-reposition-huds` (`AUD-27`).
- [ ] **dashboard/static/js/live_player.js**: Append `?annotated=false` in the `attachStudioStream()` fallback path (`AUD-27`).
- [ ] **dashboard/static/js/bev_minimap.js**: Add `trk.track_id` fallback alongside `trk.id` (`AUD-27`).
- [ ] **dashboard/static/js/process_monitor.js**: Deduplicate double `GET /api/processes` fetch on initial boot (`AUD-27`).
- [ ] **tests/test_step1_session7_frontend_perf_contracts.py**: Add Node VM tests asserting `rAF` coalescing, cached `DOMRect`, healthy-stream non-reconnect, `Studio.getState()`, `video_hud_overlay.js` `.active`/`ResizeObserver`, `live_player.js` `?annotated=false`, `bev_minimap.js` `track_id`, and single boot fetch.

---

## Scenario Combinations Matrix

| Scenario | Inputs / Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Synthetic + Armed Replay + DB Writes** | `cam_01` synthetic + `custom_test` replay + periodic `entity_confidence_state` / `world_timeline_events` writes | `replay_reloads <= 1`, `cam_01 >= 22 FPS`, zero duplicate `ensure_loaded()` | `pipeline_perf_and_replay_probe` |
| **Large Timeline Unread Count** | `100k+` rows in `world_timeline_events` with `is_read` | `EXPLAIN QUERY PLAN` uses `idx_world_timeline_events_is_read`, query `< 5 ms` | `test_step1_session7_perf_and_rtsp.py` |
| **RTSP `401` Exhaustion** | Source fails `max_reconnect_attempts` times | `_running == False`, `_eof == True`, subsequent `read()` does not restart | `test_step1_session7_perf_and_rtsp.py` |
| **Shape Mismatch in Gallery** | Mismatched embedding dim in `session_gallery.py` / `_gallery_snapshot.py` | Warning logged + mismatch counter incremented (`0` active `scan` defects) | `diagnose.py scan` |
| **Long Recording + Stalled FFmpeg** | Record past frame cap; trigger `release()` while pipe write blocks | `_recorded_frames` stays capped; `release()` terminates process cleanly | `test_step1_session7_profiler_and_concurrency.py` |
| **WS Telemetry Burst on `#live`** | 30 rapid WS telemetry messages within one frame | `LiveRenderScheduler` coalesces into 1 `rAF` draw; zero forced reflows on unchanged text | `test_step1_session7_frontend_perf_contracts.py` |

---

## Verification Commands (OS-Agnostic)
```text
diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40
diagnose.py tests tests/test_step1_session7_perf_and_rtsp.py tests/test_step1_session7_profiler_and_concurrency.py tests/test_step1_session7_frontend_perf_contracts.py
diagnose.py probe run pipeline_perf_and_replay_probe
diagnose.py probe run multiview_churn_and_recording_probe
diagnose.py probe run dvr_concurrency_and_rbac_probe
diagnose.py probe run spa_nine_tab_cdp_probe
diagnose.py scan --path intelligent_tracker dashboard scripts
diagnose.py surface --verify --strict
MPLBACKEND=Agg python -m unittest discover tests
python -m sphinx -W --keep-going documentation/ documentation/_build/html/
```

## Review Gate
Before advancing to Step 2, a fresh reviewer separate from the author must inspect the git diff, verify modularity budgets (no near-cap file expansion), confirm all tests/probes/scan/surface/Sphinx pass, and resolve `OBS-166` with commit provenance.
