# Session 6 Perf Regress-Audit Follow-Ups Backlog

Audit target: `feature/debug-session-6-perf-improvements` (`c89aa37`) vs `feature/debug-session-6-applications` (`c64c17a`) and `main` (`95cf277`).
Verdict: **Regressed** (verified High-severity regressions introduced in `c89aa37`, plus additional High/Medium defects in surrounding code).

## P0 — High-Severity Regressions & Broken Features

- [x] **dashboard/services/multiview/thumbnail_cache.py**: Return explicit `bool` from `maybe_update_manager_thumbnail()` (whether any thumbnail slot was actually updated) so `dashboard/services/stream_worker_io.py` (`AsyncThumbnailDispatcher._run`, `if updated:`) does not fire duplicate `notify_frame_ready()` wakeups and duplicate MJPEG frames on every frame.
- [x] **intelligent_tracker/video/_dvr_ffmpeg_helpers.py**: Track cumulative `evicted_count` separately from active-disk `evicted` filenames (or stop intersecting `evicted_out &= present_names` on already-unlinked segments) so `RollingDvrWriter.dvr_manifest()["evicted_count"]` in `intelligent_tracker/video/dvr_ring.py` does not silently drop to `0` after eviction.
- [x] **intelligent_tracker/matching/gallery.py**: Synchronize `reload_gallery()` with `match_tracks()` (using an atomic snapshot swap of `(gallery_matrix, gallery_entity_ids, gallery_names, gallery_categories, negative_matrix, negative_entity_ids)` and a lock around `_cadence._state`) so concurrent HTTP gallery reloads cannot raise `ValueError`/`IndexError`/`RuntimeError` in `intelligent_tracker/matching/_gallery_matching.py`.
- [x] **intelligent_tracker/analytics/engine.py**: Add a cumulative `self._total_events_recorded: int = 0` counter incremented whenever events are appended so `export_summary()["total_events_recorded"]` does not silently cap at `500` when `self.events` (`deque(maxlen=500)`) wraps.
- [x] **dashboard/routers/videos.py**: Offload blocking disk writes/stat/H.264 pair checks, `cancel_active_job_for_file` (`thread.join`), `_release_pool_video_streams` (`StreamManager.stop`), `os.remove`, and `pool.add_camera` to `asyncio.to_thread` (and add `active_recording_conflict` guard to `delete_video` + chunked upload streaming).
- [x] **dashboard/static/js/scrubber_overlay.js**: Do not assign `lastRenderKey = renderKey` before the `videoWidth`/`videoHeight`/`vRect` readiness guard (and include `videoWidth x videoHeight` in `renderKey`) so frame-0 overlays are not permanently blank after `loadedmetadata`.
- [x] **dashboard/static/js/video_hud_overlay.js**: Pass DOMRect objects `(vRect, containerRect, video.videoWidth || vRect.width, video.videoHeight || vRect.height)` to `UnifiedCanvasOverlay.computeContainBox()` in `syncRepositionLayer()` instead of raw numbers (fixes `left: NaNpx; top: NaNpx`), and call `ScrubberOverlay.render(true)` on cached scenario hits in `loadScenario()`.
- [x] **dashboard/static/app.js**: Resume `GridTileOverlay.startAlertsPoll()` on `!document.hidden` and on returning to `#tab-live` in grid mode, and call `GridTileOverlay.stopAlertsPoll()` when leaving `#tab-live`.
- [x] **dashboard/static/js/camera_recording.js**: Preserve RBAC VIEW-mode lock on `#btn-record-start` in `renderActiveBar()` (and add `#btn-record-start`, `#btn-video-reposition-huds`, `#btn-studio-custom-hub-save`, `#btn-studio-custom-hub-delete`, `.hub-pill-edit`, `[data-action="toggle-zone"]`, `[data-action="toggle-tripwire"]` to `VIEW_LOCKED_SELECTORS` in `dashboard/static/js/auth_view_guards.js`).

## P1 — Medium-Severity Performance, Concurrency & UX Fixes

- [x] **dashboard/stream_manager.py**: Initialize `self._overlays_version = 0` in `_init_manager_runtime()` and expose `get_overlays_version()` on `dashboard/services/stream_media.py` so `dashboard/services/video_hud_timeline.py` O(1) version-skip works even before the first `set_overlays()` call.
- [x] **dashboard/services/multiview/telemetry_sender.py**: Guard `session._last_sent_seq[cam_id] = seq` with `if cam_id in session._active:` after `await` in `_send_frame_without_cancel()`, and in `dashboard/services/multiview/session.py` track queued/in-flight `seq` so `_flush_camera()` does not re-pack unchanged frames on sibling camera wakeups.
- [x] **dashboard/routers/dvr.py**: Reject `"default"`/`"primary"` aliasing in `_resolve_camera_stream` (resolve against explicit `camera_configs` / `snapshot_pool_streams`) and offload `reset_bundle_loop_state()` to `asyncio.to_thread`.
- [x] **dashboard/services/stream_subscribers.py**: Allow `heartbeat_subscriber(sub_id)` to re-register an expired active viewer lease (or refresh without silent permanent drop) so a transient >3s capture stall cannot permanently hibernate an actively viewed stream.
- [x] **dashboard/services/recording_dvr_bridge.py**: Fix `is_stream_dvr_owner()` to read `_active_meta` (not nonexistent `_recording_meta`) and return `False` when `dvr_id` is `None` so non-DVR recordings are never misclassified as owning an orphaned DVR session.
- [x] **dashboard/services/stream_recording.py**: Coordinate `start()` (`self._starting`) with `finalize_if_active()` (e.g., set a `_stop_requested` flag checked when `start()` re-acquires `self._lock`, immediately releasing the writer if stop raced with spawn) so `StreamManager.stop()` cannot leak an FFmpeg DVR writer.
- [x] **dashboard/routers/video_jobs.py**: Offload `cancel_job(..., wait_timeout=2.0)` and synchronous `video_report_store` SQLite/JSON/`ffprobe` calls in `/reports`, `/detections`, and `/export` to `asyncio.to_thread`.
- [x] **intelligent_tracker/video/dvr_ring.py**: Refresh `_manifest_cache` in fallback mode (`using_fallback=True`) and include `self._manifest_cache.get("active") != self._is_open` in `dvr_manifest()` staleness checks; collapse redundant `glob("seg_*.m4s")` + `stat()` passes in `intelligent_tracker/video/_dvr_ffmpeg_helpers.py`.
- [x] **intelligent_tracker/reid/onnx_extractor.py**: Support dynamic-batch ONNX models (`None`/symbolic dim `0`) in `extract_crops()` and wire batched extraction into `GalleryMatcher.match_tracks()` in `intelligent_tracker/matching/gallery.py` (plus deduplicate `db.get_signatures()` reads in `reload_gallery()` and precompute category masks in `intelligent_tracker/matching/_gallery_matching.py`).
- [x] **intelligent_tracker/matching/session_gallery.py**: Avoid evicting active tracks (or clear `track.session_id` on eviction) when `len(session_entities) >= max_entities` to prevent per-frame identity thrashing, and precompute active `session_id`s + cached normalized centroids in `_find_best_dormant_candidate()`.
- [x] **dashboard/static/js/multiview/grid_tile_overlay.js**: Skip redundant DOM writes in `applyArmedButtonUi()` when state is unchanged (preserving VIEW `LOCK_TITLE`) and use cached ResizeObserver dimensions in `renderTileTracks()` instead of per-telemetry `getBoundingClientRect()` forced reflows.

## Scenario Combinations Matrix

| Scenario | Precondition | Action | Expected Outcome |
| :--- | :--- | :--- | :--- |
| MJPEG + multiview FPS-gated lease | 1 `/ws/multiview` lease (`max_fps=1`) + 1 `/stream/{id}` viewer | Process frame at 15 FPS | `notify_frame_ready` fires once per frame; no duplicate MJPEG frame yields |
| DVR byte-cap eviction | Active `RollingDvrWriter` exceeding `max_storage_mb` | Evict oldest `seg_*.m4s` segments | `dvr_manifest()["evicted_count"]` increments cumulatively (`>= 1`) |
| Concurrent gallery reload during inference | `AsyncInferenceWorker` running `match_tracks()` | HTTP enrollment triggers `reload_all_galleries()` | Zero `ValueError`/`IndexError`/`RuntimeError`; atomic snapshot swap |
| Long-running analytics event wrap | `AnalyticsEngine` records >500 events | Call `export_summary()` | `total_events_recorded` matches cumulative count (`> 500`) |
| Video scrubber frame-0 overlay load | `setDetections()` arrives while `videoWidth === 0` | `<video>` fires `loadedmetadata` (`render()`) | Frame-0 bboxes/zones/HUDs draw immediately without seeking |
| Video HUD reposition layer sync | `#tab-videos` loaded with non-zero CSS viewport rect | Call `syncRepositionLayer()` | `#video-hud-reposition-layer` gets numeric pixel `left`/`top`/`width`/`height` (no `NaNpx`) |
| Multiview tab hide/show & tab switch | Active `2x2` grid on `#tab-live` | Hide/show tab or switch to `#tab-gallery` and back | Alerts poll stops when hidden/away and resumes on return |
| RBAC VIEW-mode recording & studio locks | Session in `VIEW` mode | Receive camera telemetry / open `#tab-studio` & `#tab-videos` | `#btn-record-start` and listed mutating controls remain locked/disabled |
| Live recording before `set_overlays()` | Fresh `StreamManager` with no prior `set_overlays()` | Start recording | `overlays_version_getter` is active (`0`); version-skip avoids per-frame deepcopy |
| Multiview unsubscribe during slow send | `ws.send_bytes` in flight for `cam_a` | Process `pause` / `unsubscribe_all` | `_last_sent_seq` does not retain `cam_a` after send completes |
| Explicit non-existent camera seek | Pool has active seekable camera | `POST /api/cameras/primary/seek` | Returns `404` (no `primary` aliasing) |
| Non-DVR recording vs orphan DVR | Stream recording with `dvr_id=None` | Call `is_stream_dvr_owner(stream, "orphan_dvr")` | Returns `False`; does not stop unrelated recording |
| Stop during recording startup | `StreamRecordingController.start()` in spawn window | Call `finalize_if_active()` | Spawned FFmpeg writer is immediately released; `is_recording` is `False` |

## Low-Severity Notes

- `dashboard/services/video_library_metadata.py` (`probe_video_cached`) caches failed `{"codec": "unknown", "width": 0, ...}` probes on transient `ffprobe` timeout.
- `dashboard/routers/videos.py` (`_list_video_filenames`) excludes `.part.mp4` but not `.{stem}.remux.tmp.mp4` written in `VIDEOS_DIR` during DVR finalization remux.
- `dashboard/services/stream_telemetry.py` shallow-copies `manager.overlays` without locking or deep-copying `hubs`, risking `RuntimeError` during concurrent `set_overlays()`.
- `intelligent_tracker/reid/onnx_extractor.py` (`_preprocess_to_chw`) lacks grayscale/BGRA channel normalization and `np.ascontiguousarray`.
- `intelligent_tracker/matching/session_gallery.py` (`_find_best_dormant_candidate`) lacks a dimension-mismatch guard before `np.dot`.
- `intelligent_tracker/matching/gallery.py` omits `_gallery_pre_normalized` reset when `db is None`, and `intelligent_tracker/reid/metrics.py` (`batch_cosine_similarity`) lacks a `None` guard.
- `intelligent_tracker/analytics/engine.py` and `intelligent_tracker/geometry/zone_roi.py` perform full-frame `frame.copy()` + `cv2.addWeighted()` per zone and for the HUD banner.
- `intelligent_tracker/onnx_session_pool.py` has a race between `get_shared_onnx_session()` and `clear_shared_onnx_sessions()` when `_REGISTRY_LOCK` is released during `_build_session()`.
- `intelligent_tracker/pipeline/analytics_scheduler.py` evaluates `MotionGate` on already-P0 armed/focused cameras.
- `intelligent_tracker/video/dvr_ring.py` (`_stop_ffmpeg_process`) closes `proc.stderr` before joining `stderr_thread`.
- `dashboard/static/js/camera_diagnostics_ui.js` polls diagnostics every 3s across non-live tabs and overwrites `#btn-banner-retry` during active retries.
- `dashboard/static/studio.js` double-calls `drawOverlay(pt)` on every `pointermove` during shape vertex/shape drag.
- `dashboard/static/js/live_hud_reposition.js` interleaves layout reads/writes in `renderHandles()` and misses programmatic camera focus changes.
- `dashboard/static/js/auth_view_guards.js` does not clear `pendingRoots` when transitioning to `ADMIN` before the scheduled `rAF` runs.
- `dashboard/static/js/telemetry.js` calls `data.fps.toFixed(1)` without checking `typeof data.fps === 'number'`; `dashboard/static/app.js` treats tracks missing both `track_id` and `id` as `null === null` and does not clear stale `state.hoveredTrack`.
- Pre-existing/environment note: `tests/test_step5_dvr_backend.py::TestVideoSourceSeek::test_file_source_duration_and_apply_pending_seek` fails on this macOS host (`OpenCV: Couldn't read video stream from file .../sample.mp4`), and `test_byte_cap_eviction_and_lossless_mp4_remux` skips because `ffmpeg` is not available in `PATH`.

## Verification Command

```bash
MPLBACKEND=Agg .venv/bin/python -m unittest tests/test_session6_regress_followups.py tests/test_session6_regress_followups_ui.py tests/test_session6_regress_audit_perf.py tests/test_step5_dvr_backend.py tests/test_step1_session6_rbac_recording_and_locks.py tests/test_step1_session6_multiview_and_dvr_ui.py tests/test_step3_session6_perf_and_process_controls.py tests/test_step4_session6_zones_hub_styling_and_video_studio.py tests/test_modernization.py
```

## Cross-Machine Verification Notes (macOS vs Windows/Linux)

- Verified locally on macOS (`.venv/bin/python`):
  - `diagnose.py audit` passed (`Audit Result: PASS`) on all 30 modified/new files.
  - 95/95 tests passed in `test_session6_regress_followups.py`, `test_session6_regress_followups_ui.py`, `test_session6_regress_audit_perf.py`, `test_step1_session6_rbac_recording_and_locks.py`, `test_step1_session6_multiview_and_dvr_ui.py`, `test_step3_session6_perf_and_process_controls.py`, `test_step4_session6_zones_hub_styling_and_video_studio.py`, `test_modernization.py`, `test_step3_architecture_budgets.py`, `test_multiview_session.py`, `test_hibernation.py`.
  - `tests.test_step4_review_gallery_coupling.TestReviewGalleryCouplingBackend.test_dismiss_creates_negative_suppresses_matcher_and_undo_reverts`: passed (1/1).
- Remaining checks to run on a machine with `ffmpeg`, `ruff`, `mypy`, and non-AVF OpenCV (Linux/Windows):
  - `tests/test_step5_dvr_backend.py::TestVideoSourceSeek::test_file_source_duration_and_apply_pending_seek` (AVF backend warning / unreadable temp `mp4v` on macOS).
  - `tests/test_step5_dvr_backend.py::TestRollingDvrWriter::test_byte_cap_eviction_and_lossless_mp4_remux` (skipped on macOS: `ffmpeg` not on `PATH`).
  - `ruff` / `mypy` via `diagnose.py audit` and `python scripts/mini_ci.py --fast` (`IT_DISABLE_EXTERNAL_SKILLS=1`).
- Low-severity notes (lines 52–66) deferred except `.remux.tmp.mp4` filtering in `videos.py` and `pendingRoots.clear()` in `auth_view_guards.js`, which were landed opportunistically.

## Milestone 1: Work through the backlog

- [x] **.TODO/regress_audit_session6_perf_followups.md**: Land every backlog item above and record evidence.

Verifier: `python -m unittest tests/test_session6_regress_followups.py tests/test_session6_regress_followups_ui.py tests/test_session6_regress_audit_perf.py tests/test_step5_dvr_backend.py tests/test_step1_session6_rbac_recording_and_locks.py tests/test_step1_session6_multiview_and_dvr_ui.py tests/test_step3_session6_perf_and_process_controls.py tests/test_step4_session6_zones_hub_styling_and_video_studio.py tests/test_modernization.py`
