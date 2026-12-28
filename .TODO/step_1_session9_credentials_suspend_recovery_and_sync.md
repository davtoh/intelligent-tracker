# Step 1 (Session 9): Zero-Leak Camera Credentials, Suspend/Wake Recovery, Cross-Tab Sync & Lock Hardening

> **Master Roadmap**: `.TODO/session9_credentials_recovery_discovery_and_video_promotion_master_roadmap.md` (`Milestone 1 of 2`).
> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADR-28`) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§17).
> **Scope**: `OBS-175`, `TRC-036` (`17x`), `OBS-174`, `OBS-176`, `OBS-178`, `AUD-29`, and `AUD-31`.
> **Security Rule**: NEVER store, log, return, render, or commit real passwords or partial secret prefixes. Use `****` placeholders and `${ENV_VAR}` references everywhere in tests, logs, traces, JPEGs, API payloads, and UI controls.

---

## Pre-Flight Invariants
1. **Zero Near-Cap File Growth**: Extract helpers into new dedicated modules (`intelligent_tracker/video/uri_redaction.py`, `dashboard/services/camera_secret_store.py`, `dashboard/services/rtsp_recovery_watcher.py`) and existing under-cap helpers (`camera_form_helpers.js`, `studio_media.js`, `capture_helpers.py`). Do NOT push past soft caps: `studio.js` (`348L`), `camera_diagnostics.py` (`347L`), `capture_worker.py` (`343L`), `camera_manager.js` (`330L`), `camera_diagnostics_ui.js` (`319L`), `dvr_ring.py` (`303L`), `camera_modals.html` (`180L` vs `< 240L`).
2. **Edit Round-Trip Password Preservation**: Never emit raw passwords in API responses. When `PUT /api/cameras/{id}` receives an unchanged masked URI (`****`) or empty `password`, preserve the stored secret in `configs/.camera_secrets.json` so unrelated edits never clobber credentials.
3. **Dual-Clock Purity**: Use `time.monotonic()` strictly for `StreamSubscriberRegistry` lease expiry, backoff intervals, stall detection, and sleep-jump checks; keep Unix epoch `time.time()` strictly for domain/DB timestamps.
4. **Lock-Free I/O**: Never hold `_lock` across `exists()`/`stat()`, `render_bev_minimap`/`cv2.imencode`, FFmpeg spawn/remux, atomic secret file writes, or uninterruptible `time.sleep()`.
5. **Strict Test Isolation**: All tests and probes MUST use `tempfile.TemporaryDirectory()` and never touch live `configs/cameras.json`, `configs/.camera_secrets.json`, `data/*.db`, or `.diagnostics/`.

---

## Milestone 1: URI Redaction SSOT, Local Secret Store & Backend API/Log/Trace Sanitization (`OBS-175`, `TRC-036`)
- [x] **.gitignore**: Add `configs/.camera_secrets.json` alongside `configs/cameras.json`.
- [x] **intelligent_tracker/video/uri_redaction.py**: Create compact SSOT module (`< 180L`) providing `redact_source_uri(source)` (masks embedded credentials as `****`, preserves scheme/user/host/port/path, handles non-URLs & `${ENV}` tokens), `redact_text_credentials(text)` (regex scrubbing embedded `scheme://user:pass@` inside error messages, tracebacks, and log lines), `has_embedded_password(source)`, `extract_uri_credentials(source)`, and `inject_uri_credentials(masked_or_plain, username, password)`.
- [x] **dashboard/services/camera_secret_store.py**: Create local secret store (`< 220L`) managing gitignored `configs/.camera_secrets.json` with restrictive file permissions where supported, `${ENV_VAR}` expansion, atomic writes outside pool locks, `store_camera_secret`, `resolve_camera_source`, `delete_camera_secret`, masked-sentinel (`****`) edit preservation, and idempotent one-way migration of any inline password found in `configs/cameras.json`.
- [x] **dashboard/services/camera_config_store.py**: Persist redacted `source` in `cameras.json`, delegate secret storage/resolution to `CameraSecretStore`, expose `has_password` and `source_username` metadata, and preserve stored passwords on `update_entry()` when `password` is omitted or masked sentinel is sent.
- [x] **dashboard/services/camera_pool_queries.py**: Return redacted `source`, `error_message`, `has_password`, and `source_username` in `build_camera_status_row()`.
- [x] **dashboard/routers/cameras.py**: Return redacted camera payloads on `GET /api/cameras/{camera_id}`, accept optional `password` on create/update/test requests (via `dashboard/schemas.py` / `camera_route_helpers.py`), and resolve secrets strictly internally for probe/stream startup.
- [x] **dashboard/services/camera_route_helpers.py**: Redact `source` in create/update response builders and pass optional `password` into `CameraSecretStore` / `test_camera_connection()`.
- [x] **dashboard/routers/camera_diagnostics.py**: Redact `source`, `original_source`, `resolved_source`, `last_error`, `traceback`, and `network_probe["source"]` across `/diagnostics`, `/probe`, and `/release` responses and warning logs.
- [x] **dashboard/services/camera_diagnostics.py**: Scrub `last_error` via `redact_text_credentials()` in `set_error()` logging, `create_error_placeholder_jpeg()` rendering, and `probe_camera_test_request()` responses (keeping module `<= 347L`).
- [x] **intelligent_tracker/discovery/connection.py**: Return redacted `source` and `resolved_source` from `test_camera_connection()` including all error branches.
- [x] **intelligent_tracker/world/nodes.py**: Redact `source` in `CameraNode.to_dict()`.
- [x] **intelligent_tracker/video/source.py**: Redact `source` in `VideoSource.get_metrics()`.
- [x] **intelligent_tracker/video/capture_helpers.py**: Redact `worker.source` in `mark_reconnect_exhausted()` error logging (`TRC-036`).
- [x] **intelligent_tracker/video/lifecycle.py**: Redact `self.source` in raised `RuntimeError` message when opening fails.
- [x] **intelligent_tracker/video/hibernation.py**: Redact `self.source` in pause/resume debug logs.
- [x] **dashboard/services/stream_worker.py**: Redact `vs.source` in `_diagnose_source_error()` messages before storing/emitting them.
- [x] **dashboard/services/stream_worker_recovery.py**: Scrub `err_msg` and exception context via `redact_text_credentials()` before setting `_latest_telemetry["error_msg"]`, logging, or calling `capture_runtime_exception()`.
- [x] **dashboard/services/camera_source_bootstrap.py**: Redact `raw_source` in `_record_probe_error()` error text, `capture_runtime_exception()` context, warning logs, and `_construct_manager_safely()`.
- [x] **dashboard/services/stream_pool_coordinator.py**: Redact `raw_source` and `resolved` in stream-started info logs.
- [x] **intelligent_tracker/camera_resolver.py**: Redact `raw` in file-not-found warning logs.
- [x] **tests/test_step1_session9_credentials_backend.py**: Add isolated `TemporaryDirectory` unit & `TestClient` tests verifying zero plaintext passwords across `GET /api/cameras`, `GET /api/cameras/{id}`, `POST/PUT`, `/test`, `/probe`, `/release`, `/diagnostics`, `/api/world/snapshot`, error placeholder JPEGs, logs/traces, `${ENV}` refs, one-way `cameras.json` migration, and edit round-trip password preservation.

---

## Milestone 2: Frontend Masked Stream URI, Password Eye Toggle & Cross-Tab Camera Dropdown Sync (`OBS-175`, `OBS-174`, `OBS-176`)
- [x] **dashboard/static/js/camera_form_helpers.js**: Add `maskSourceUri(uri)`, `buildMaskedPreviewUri(...)`, `bindPasswordToggle(inputEl, btnEl)` (toggles `type` & `aria-pressed` for newly typed password only, resets to `password` on modal close/reset), and `emitCamerasUpdated(cameras)` dispatching `window.dispatchEvent(new CustomEvent('cameras-updated', { detail: { cameras } }))`.
- [x] **dashboard/static/partials/modals/camera_modals.html**: Wrap `#cam-pass-input` with `.password-input-wrap` + `<button type="button" id="btn-toggle-cam-pass" aria-label="Show password" aria-pressed="false">` (keeping file `< 240L`), and add a compact `has_password` hint slot next to `#cam-source-input` for edit mode.
- [x] **dashboard/static/css/camera_ai_config.css**: Style `.password-input-wrap` and `.btn-toggle-password` (reusing existing flex alignment and `:not(:disabled):hover` rules; zero `!important`).
- [x] **dashboard/static/js/camera_discovery.js**: Never write plaintext `#cam-pass-input` value into `#cam-source-input.value` in `updatePresetUrl()`; render masked `****` preview URI in `#cam-source-input` and pass credentials separately on Save/Test.
- [x] **dashboard/static/camera_manager.js**: Apply defensive `maskSourceUri()` in `renderActiveCamerasTable()` and `editCamera()` (never populating stored secret into `#cam-pass-input`, displaying `has_password` hint, sending explicit `password` field only when user typed a new value), and invoke `emitCamerasUpdated(activeCameras)` at the end of `refreshCameras()` (keeping file `<= 350L`).
- [x] **dashboard/static/js/camera_diagnostics_ui.js**: Apply defensive `maskSourceUri()` / credential scrubbing to `#active-camera-error-banner`, toast notifications on retry failure, `#diag-stat-source`, and `#diag-traceback-box` (keeping file `<= 350L`).
- [x] **dashboard/static/js/studio_media.js**: Listen for `'cameras-updated'` and reload `#studio-camera-select` on `#tab-studio` activation (preserving selected camera if still present, falling back cleanly if deleted) without expanding `studio.js` (`348L`).
- [x] **dashboard/static/js/alerts_admin.js**: Force-refresh `#alerts-filter-camera` facets (`loadFacets(true)`) on `'cameras-updated'`.
- [x] **dashboard/static/js/classes_badges_manager.js**: Refresh `#cb-coco-camera` on `'cameras-updated'` when the panel is open.
- [x] **tests/test_step1_session9_credentials_and_sync_ui.py**: Add Node VM tests verifying masked Resolved Stream URI preview, copy-safety, `#btn-toggle-cam-pass` toggle/reset/RBAC safety, banner/table/diagnostics redaction, and `#studio-camera-select` + `#alerts-filter-camera` + `#cb-coco-camera` updates on camera add/edit/delete.

---

## Milestone 3: PC Suspend/Wake RTSP Recovery, H.264 Decoder Recycle, Lock-Free Snapshots, Static Hygiene & Seam Probe (`OBS-178`, `AUD-29`, `AUD-31`)
- [ ] **dashboard/services/stream_subscribers.py**: Switch lease expiration from `time.time()` to `time.monotonic()` so OS sleep wall-clock jumps never mass-expire active viewers into hibernation (`OBS-178`).
- [ ] **intelligent_tracker/video/lifecycle.py**: Reset `self._eof = False` in `CaptureLifecycleMixin.start()` so previously exhausted streams can cleanly reopen on retry or recovery (`OBS-178`).
- [ ] **intelligent_tracker/video/capture_helpers.py**: Add pure helpers for safe RTSP FFmpeg option building (`stimeout`/`rw_timeout`, lock-guarded `os.environ` update without logging secrets) and corrupt/frozen/stale frame decode-stall detection so `capture_worker.py` stays `<= 343L`.
- [ ] **intelligent_tracker/video/capture_worker.py**: Wire FFmpeg `stimeout`/`rw_timeout` helper on open, trigger clean `cv2.VideoCapture` recycle on sustained corrupt/frozen frames or post-sleep monotonic jump (instead of resetting failure counters on every corrupted `ret=True` frame), and avoid unsafe cross-thread `cap.release()` during active reads.
- [ ] **dashboard/services/rtsp_recovery_watcher.py**: Create bounded exponential-backoff recovery watcher (`< 180L`, wired into `CameraPool` alongside `HardwareWatcher`) that probes network/RTSP cameras stuck in `RTSP_TIMEOUT` / `NO_FRAMES_DECODED` (or after detected sleep jump) outside `pool._lock` and calls `retry_camera_connection` on recovery.
- [ ] **dashboard/static/js/processing_mode.js**: Re-sync `active_tab` immediately on browser wake/online/`visibilitychange` so `active_tab="hidden"` does not linger after OS suspend/resume.
- [ ] **intelligent_tracker/video/dvr_ring.py**: Move `output_path.exists()`/`stat()` outside `self._lock` in `RollingDvrWriter.snapshot()` and attach `weakref.finalize` cleanup so discarded writers cannot leak FFmpeg subprocesses (`AUD-29`, keeping file `<= 350L`).
- [ ] **intelligent_tracker/video/writers.py**: Move `os.path.exists()`/`os.path.getsize()` outside `self._lock` in `PipelineVideoWriter.snapshot()` (`AUD-29`).
- [ ] **dashboard/services/stream_media.py**: Snapshot state under `self._lock` and execute `render_bev_minimap()` + `cv2.imencode()` outside `self._lock` in `get_bev_minimap_jpeg()` (`AUD-29`).
- [ ] **intelligent_tracker/camera_device.py**: Avoid holding `cls._device_lock` across uninterruptible `time.sleep()` settle waits (`AUD-29`).
- [ ] **intelligent_tracker/camera_device_enum.py**: Avoid holding caller device locks across warmup `time.sleep()` waits (`AUD-29`).
- [ ] **dashboard/services/admin_wipe_service.py**: Narrow `db._lock` hold window around `VACUUM` / `wal_checkpoint(TRUNCATE)` where safe (`AUD-29`).
- [ ] **dashboard/routers/videos.py**: Fix `mypy` `[func-returns-value]` at line 115 by replacing `lambda: os.path.exists(dest_path) and os.remove(dest_path)` with a proper helper returning `None` (`AUD-31`).
- [ ] **dashboard/services/admin_config_service.py**: Remove unused `WIPE_SCOPES` import (`AUD-31`).
- [ ] **intelligent_tracker/geometry/tripwire.py**: Remove unused `typing.List` import (`AUD-31`).
- [ ] **intelligent_tracker/memory/_event_formatters.py**: Remove unused `CANONICAL_SEVERITIES` import (`AUD-31`).
- [ ] **.diagnostics/probes/credential_redaction_and_recovery_probe.py**: Add workspace seam probe verifying (a) zero plaintext passwords across APIs, error JPEGs, `WorldGraph`, and logs/traces with intact masked-URI edit round-trip, (b) monotonic `StreamSubscriberRegistry` leases across simulated wall-clock jump, (c) `_eof` reset + RTSP backoff recovery after exhaustion, and (d) lock-free DVR/BEV snapshots.
- [ ] **tests/test_step1_session9_suspend_recovery_and_locks.py**: Add isolated unit tests covering monotonic leases, `_eof` reset, FFmpeg timeout options, corrupt/stale frame recycle trigger, `rtsp_recovery_watcher` backoff, `RollingDvrWriter`/`PipelineVideoWriter` lock-free snapshots + finalizer, and BEV encode outside lock.

---

## Scenario Combinations Matrix

| Scenario | Inputs / Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Save + Read + Diagnostics With Password** | Create RTSP cam with password; call `/api/cameras*`, `/test`, `/probe`, `/release`, `/diagnostics`, `/api/world/snapshot` | Zero raw password substrings in JSON, JPEG, logs, or trace context; `has_password=true`, `source` shows `****` | `test_step1_session9_credentials_backend.py` & `credential_redaction_and_recovery_probe` |
| **Edit Unrelated Field on Masked Cam** | `PUT /api/cameras/{id}` changing `name` with masked `source` (`****`) and empty `password` | Stream continues resolving real password from `configs/.camera_secrets.json`; password NOT overwritten with `****` | `test_step1_session9_credentials_backend.py` |
| **Inline Password Migration & `${ENV}` Ref** | Boot with legacy inline password in temp `cameras.json` and `${TEST_CAM_PASS}` camera | Inline secret migrated out of `cameras.json` into `.camera_secrets.json`; `${ENV}` resolves dynamically and stays masked in APIs | `test_step1_session9_credentials_backend.py` |
| **Eye Toggle & Reset Safety** | Type password, click `#btn-toggle-cam-pass`, close/reopen modal | Input toggles `text`/`password` with `aria-pressed`; resets to `password` on close/reset; never exposes stored secret | `test_step1_session9_credentials_and_sync_ui.py` |
| **Add/Delete Camera in `#live` -> `#studio`/`#alerts`** | Mutate camera pool via `refreshCameras()` emitting `'cameras-updated'` | `#studio-camera-select`, `#alerts-filter-camera`, and open `#cb-coco-camera` reflect updated list immediately | `test_step1_session9_credentials_and_sync_ui.py` |
| **OS Sleep Wall-Clock Jump + RTSP Exhaustion** | Advance wall clock `+600s` (monotonic unchanged); exhaust reconnects (`_eof=True`); trigger recovery watcher | Subscriber lease stays valid; `start()` clears `_eof`; watcher reopens RTSP with bounded exponential backoff | `test_step1_session9_suspend_recovery_and_locks.py` |
| **Corrupt H.264 `ret=True` Stream** | Feed consecutive corrupt/frozen frames after wake | Capture worker triggers clean `VideoCapture` recycle instead of looping indefinitely | `test_step1_session9_suspend_recovery_and_locks.py` |
| **DVR/BEV Snapshot During Slow I/O** | Hold slow `stat()` / `render_bev_minimap()` and acquire `_lock` from peer thread | Peer lock acquisition succeeds without blocking on I/O or encoding | `test_step1_session9_suspend_recovery_and_locks.py` |

---

## Verification Commands (OS-Agnostic)
```text
diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40
diagnose.py tests tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py
diagnose.py probe run credential_redaction_and_recovery_probe
diagnose.py probe run dvr_concurrency_and_rbac_probe
diagnose.py probe run spa_nine_tab_cdp_probe
diagnose.py scan --path intelligent_tracker dashboard scripts
diagnose.py surface --verify --strict
MPLBACKEND=Agg .venv/bin/python -m unittest discover tests  # Windows: .venv\Scripts\python.exe
.venv/bin/python -m sphinx -W --keep-going documentation/ documentation/_build/html/
```

## Review Gate
Before advancing to Step 2, a fresh reviewer separate from the author must inspect the git diff, verify modularity budgets (no near-cap file expansion), confirm zero plaintext credentials in any API/log/trace/JPEG/DOM output, confirm all tests/probes/scan/surface/Sphinx pass, and resolve `OBS-175`, `OBS-174`, `OBS-176`, and `OBS-178` with commit provenance.
