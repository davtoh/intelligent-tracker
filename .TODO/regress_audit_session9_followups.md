# Session 9 Regress-Audit & PR #24 CI Follow-Ups Backlog

Audit target: `feature/debug-session-9` (`7300fbf`) vs `merge-base:main` (`01a1e57`).
Engine result: `diagnose.py regress-audit` exited `1` (`tests.delta: "still failing"`, base `1375 pass / 3 fail / 18 skip` -> HEAD `1747 pass / 1 fail / 24 skip`, `+376` added, `0` removed, `weakened: false`).
PR #24 CI check (`run 52446018195`, `Test & Lint (Python 3.11)` & `(Python 3.12)`): both ran `1772` tests and failed **exclusively** on `test_camera_probe_guard.TestCameraProbeGuard.test_bootstrap_marks_timed_out_hardware_camera_offline_without_hanging` (`RA-STILL-FAILING-6e4e7d`; `Docker Build Validation` was skipped only because `Test & Lint` failed, and `ruff check ... || true` did not fail the job).
Overall profile verdict: **`Regressed`** (`generic` profile: `eval-parity` and `contract-diff` are `N/A`; 5 directly verified `high` Session 9 defects + 1 reproduced new CI-blocking test failure).

## P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

## P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

## Low-Severity Hygiene

## Docs & Rule Parity

## Scenario Combinations Matrix

| Scenario | Precondition | Action | Expected Outcome |
| :--- | :--- | :--- | :--- |
| Hardware camera timeout with mock coordinator | `coordinator = MagicMock()`, `source = "real"` | Call `bootstrap_camera_stream(...)` | `_resolve_connect_source` skips `secret_store` for non-network URI; `CameraProbeGuard` fires and marks camera `PROBE_TIMEOUT` |
| Non-default URI scheme fails open/resolve | `rtmp://user:secret@host/live` or `RTSP://user:secret@host/live` | Open capture / resolve file fallback | Logs and `report.attempted_paths` redact credentials to `****` |
| Open TCP port with failing RTSP auth | TCP 554 open, RTSP returns 401/timeout | Wait across `RtspRecoveryWatcher.tick()` | Backoff is retained until a frame actually decodes; watcher stops after `max_retries` |
| Dahua beacon omits `IPv4Address` | DHIP payload missing `IPv4Address` or set to `None`/`""` | `parse_dahua_beacon_packet(data, addr)` | Falls back to `addr[0]`, never `"{}"` |
| ONVIF endpoint redirects to metadata IP | Host returns HTTP `302` to metadata/loopback IP | `onvif_soap` transport call | Rejected by SSRF check before following redirect; response body size bounded |
| Switch RTSP camera to USB/file or new host | Existing secret in `.camera_secrets.json` | Update camera source to `0` or new RTSP host without password | Old secret deleted on USB/file/`${ENV}` switch; never re-injected onto a different host |
| RTSP reconnect after `>= 20s` backoff | `last_iter_mono` stale from pre-disconnect frame | Reconnect and decode first valid frame | `DecodeStallState` resets `last_iter_mono`; healthy stream is not recycled immediately |
| Partial JSON body with query params | `POST /api/videos/{file}/add_as_camera?confidence=0.8` with `{"copy_hubs": true}` | Invoke video promotion endpoint | Query param `confidence=0.8` is preserved instead of overwritten by schema default |

## Verification Command

```bash
MPLBACKEND=Agg python -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py
```

## Milestone 1: Only call secret_store.resolve_camera_source(camera_id, raw_source) in…

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **dashboard/services/camera_source_bootstrap.py**: Only call `secret_store.resolve_camera_source(camera_id, raw_source)` in `_resolve_connect_source` (`L189-191`) when `isinstance(raw_source, str) and is_network_uri(raw_source)` (`RA-STILL-FAILING-6e4e7d` / PR #24 CI blocker). Set `coordinator.secret_store = None` in `tests/test_camera_probe_guard.py` (`L90`) and add a regression test ensuring non-network `"real"` is never mangled by `secret_store`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 2: Redact self.source via redact_source_uri() / redact_text_credentials()…

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **intelligent_tracker/video/capture_worker.py**: Redact `self.source` via `redact_source_uri()` / `redact_text_credentials()` in capture open, reconnect, and file-not-found logs (`L150`, `L190`, and reconnect log calls) and use case-insensitive `is_network_uri(s)` classification covering `rtsp://`, `rtsps://`, `http://`, `https://`, `rtmp://`, `rtmps://`, `ws://`, and `wss://` (`RA-S9-CAP-LOG`); add tests in `tests/test_step1_session9_credentials_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 3: Return safe_attempted instead of raw attempted from…

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **intelligent_tracker/camera_resolver.py**: Return `safe_attempted` instead of raw `attempted` from `CameraPathResolver.resolve_file_source` (`L130-137`), recognize all network URI schemes case-insensitively in `resolve_camera_source`, and defensively redact `attempted_paths` in `CameraHealthManager.set_error` (`dashboard/services/camera_diagnostics.py:92`) (`RA-S9-RESOLVER-ATTEMPTED`); add tests in `tests/test_step1_session9_credentials_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 4: Stop clearing backoff prematurely when bootstrap_camera_stream

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **dashboard/services/rtsp_recovery_watcher.py**: Stop clearing backoff prematurely when `bootstrap_camera_stream` (`dashboard/services/camera_source_bootstrap.py:234-235`) sets health `"online"` before any frame decodes — track pending recovery until a frame is decoded or health stays clear past a grace window so open-TCP / failing-RTSP cameras honor `max_retries` and exponential backoff (`RA-S9-RTSP-LOOP`); add tests in `tests/test_step1_session9_suspend_recovery_and_locks.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 5: Fix parse_dahua_beacon_packet (L114-117) so missing, None

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **intelligent_tracker/discovery/vendor_beacons.py**: Fix `parse_dahua_beacon_packet` (`L114-117`) so missing, `None`, or empty `IPv4Address` falls back cleanly to `addr[0]` instead of producing `"{}"` (`RA-S9-DAHUA-IP`); add regression test in `tests/test_step2_session9_onvif_and_beacons.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 6: Harden validate_onvif_url

Section: P0 — High-Severity CI Blocker, Secret Leaks, RTSP Recovery Loop & ONVIF/Beacon Safety

- [x] **intelligent_tracker/discovery/onvif_soap.py**: Harden `validate_onvif_url` (`L61-64`) by resolving hostnames via `socket.getaddrinfo` and rejecting loopback, link-local, multicast, unspecified, metadata, and non-canonical decimal/hex IPs; disable or re-validate HTTP `3xx` `Location` redirects in `_default_transport` (`L156-164`); bound `resp.read(max_bytes)` (`RA-S9-ONVIF-SSRF`); add tests in `tests/test_step2_session9_onvif_and_beacons.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 7: Fix secret lifecycle edge cases in prepare_entry_source

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/services/camera_secret_store.py**: Fix secret lifecycle edge cases in `prepare_entry_source` (`L145-166`) — delete stored secret when switching a camera to USB/file/`${ENV}`, avoid re-injecting the old secret when the RTSP host changes without credentials, allow clearing username explicitly, and stop returning `has_password: True` when `is_update=True` submits `****` with no stored secret (`RA-S9-SECRET-LIFECYCLE`); add tests in `tests/test_step1_session9_credentials_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 8: Avoid holding pool._lock

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/camera_pool.py**: Avoid holding `pool._lock` (shared with `CameraConfigStore._lock` at `L105`) across synchronous `delete_camera_secret()` JSON I/O in `CameraPool.remove_camera` (`L199-200`) and `dashboard/services/camera_config_store.py` (`L165-170`) (`RA-S9-LOCK-IO`); add concurrency test in `tests/test_step1_session9_suspend_recovery_and_locks.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 9: Reset DecodeStallState.last_iter_mono = None in reset()

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **intelligent_tracker/video/capture_stall.py**: Reset `DecodeStallState.last_iter_mono = None` in `reset()` (`L24-28`) or on capture open/reconnect in `intelligent_tracker/video/capture_worker.py` so `>= 20s` RTSP reconnect backoff does not immediately trigger a false sleep-jump recycle (`L92-95`) (`RA-S9-STALL-RECONNECT`); add test in `tests/test_step1_session9_suspend_recovery_and_locks.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 10: Pass camera_id when testing an existing camera with a stored password

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/static/js/camera_discovery.js**: Pass `camera_id` when testing an existing camera with a stored password (resolving via `secret_store` in `dashboard/services/camera_diagnostics.py:273-276` instead of sending literal `****`), and avoid letting `req.preset`/`req.ip` silently overwrite a manually edited `req.source` (`L129-138`) (`RA-S9-TEST-CONN`); add tests in `tests/test_step1_session9_credentials_and_sync_ui.py` and `tests/test_step1_session9_credentials_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 11: Reset cam-user-input, cam-ip-input

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/static/camera_manager.js**: Reset `cam-user-input`, `cam-ip-input`, and `cam-port-input` across consecutive `editCamera` calls (`L194-200`), and update `dashboard/static/js/studio_media.js` (`L112-113`) so `cameras-updated` re-attaches or clears `#studio-live-img` when the active Studio camera changes or is removed (`RA-S9-FORM-STUDIO-SYNC`); add tests in `tests/test_step1_session9_credentials_and_sync_ui.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 12: .gitignore: Add configs/.camera_secrets_*.tmp alongside…

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **.gitignore**: Add `configs/.camera_secrets_*.tmp` alongside `configs/.camera_secrets.json` (`L74-76`) so crash/lock-interrupted atomic temp files from `dashboard/services/camera_secret_store.py:66-68` are never staged or committed (`RA-S9-GITIGNORE-TMP`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 13: Require <ProbeMatch> or <XAddrs> in _parse_onvif_packet

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **intelligent_tracker/discovery/onvif.py**: Require `<ProbeMatch>` or `<XAddrs>` in `_parse_onvif_packet` (`L155-177`) before emitting a `DiscoveredCamera` so unrelated UDP 3702 XML traffic never creates phantom entries (`RA-S9-ONVIF-PHANTOM`); add test in `tests/test_step2_session9_onvif_and_beacons.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 14: Add compensating rollback if promote_video_scenarios_to_camera fails…

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/services/video_promotion_service.py**: Add compensating rollback if `promote_video_scenarios_to_camera` fails mid-way (`L216-224`), guard `camera_id` collisions, and default `VideoAddAsCameraRequest` override fields in `dashboard/schemas.py` to `None` so partial JSON bodies do not clobber query params in `dashboard/routers/videos.py` (`L251-253`) (`RA-S9-PROMOTE-ROLLBACK`); add tests in `tests/test_step2_session9_video_promotion.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 15: Add flex-wrap: wrap to .dev-sub (L249-256), min-width: 0 to .dev-info

Section: P1 — Medium-Severity Secret Lifecycle, Lock Hygiene, Recovery, Promotion & UI

- [x] **dashboard/static/css/modals.css**: Add `flex-wrap: wrap` to `.dev-sub` (`L249-256`), `min-width: 0` to `.dev-info`, and `escapeHtml` around `dev.fps` in `dashboard/static/js/camera_discovery.js` (`L184-188`) (`RA-S9-DISCOVERY-CSS`); add UI contract test in `tests/test_step2_session9_discovery_matching.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 16: Address low-severity discovery, lock, and modularity hygiene

Section: Low-Severity Hygiene

- [x] **dashboard/services/camera_discovery_match.py**: Address low-severity discovery, lock, and modularity hygiene (`RA-S9-USB-MATCH`, `RA-S9-DEV-LOCK`, `RA-S9-SWEEP-LOW`): guard shifted USB index matching (`L132-139`) against conflicting `device_name` and skip `docker_notice` synthetic fallback; close socket on `setsockopt` failure in `intelligent_tracker/discovery/onvif.py:83-89`; support IPv6 in `intelligent_tracker/discovery/connection.py:44-49` pre-check; release `_device_lock` before `safe_release(settle_delay=0.25)` in `intelligent_tracker/camera_device.py:212,248-251`; replace `is_hibernating` property pair in `dashboard/services/stream_subscribers.py:30-169` with a plain attribute to stay within the 12-method budget.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`

## Milestone 17: Sync stale line counts, branch/HEAD metadata, arch-map file/route counts

Section: Docs & Rule Parity

- [x] Sync stale line counts, branch/HEAD metadata, `arch-map` file/route counts, and resolved `videos.py:115` mypy note (`RA-S9-SWEEP-LOW`):
  - [x] `AGENTS.md`: refresh near-limit line counts (`cameras.py`, `video/dvr_ring.py`, `camera_diagnostics.py`, `capture_worker.py`, `memory/_event_formatters.py`).
  - [x] `docs/architecture/CURRENT_ARCHITECTURE.md`: update branch/HEAD metadata, `arch-map` file/route totals, `WorldPolicy` line range, §3 table, and remove resolved `videos.py:115` mypy error.
  - [x] `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md`: refresh historical baseline notes where contradicted by current module sizes.
  - [x] `CHANGELOG.md`: fix Step 2 file count summary to match committed diff.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_camera_probe_guard.py tests/test_step1_session9_credentials_backend.py tests/test_step1_session9_credentials_and_sync_ui.py tests/test_step1_session9_suspend_recovery_and_locks.py tests/test_step2_session9_discovery_matching.py tests/test_step2_session9_onvif_and_beacons.py tests/test_step2_session9_video_promotion.py tests/test_modernization.py`
