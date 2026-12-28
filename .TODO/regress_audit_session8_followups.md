# Session 8 Regress-Audit Follow-Ups Backlog

Audit target: `feature/debug-session-6-perf-improvements-regress-audit` (`789b1e7`) vs `merge-base:main` (`01a1e57`, 80 commits ahead, 0 behind).
Engine result: `diagnose.py regress-audit` exited `1` (`tests.delta: "still failing"`, base `1390 pass / 4 fail / 2 skip` -> HEAD `1692 pass / 1 fail / 2 skip`, `+299` added, `3` fixed, `0` removed, `weakened: false`).
Overall profile verdict: **`Regressed`** (3 verified `high`-severity defects/contract regressions in Session 8 code; `generic` profile: `eval-parity` and `contract-diff` are `N/A`).

## P0 — High-Severity Contract, Concurrency & Overlay Recovery Findings

## P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

## Low-Severity Hygiene

## Docs & Rule Parity

## Scenario Combinations Matrix

| Scenario | Precondition | Action | Expected Outcome |
| :--- | :--- | :--- | :--- |
| Wipe while recording active | Active DVR session, camera recording, or `"analytics"` job | `POST /api/admin/wipe` with `["videos"]` or `["dvr"]` and `confirm_token="WIPE"` | Returns HTTP `409 Conflict` with clear active-task message; `pool.streams` read safely under lock |
| Camera offline -> online BEV recovery | Live BEV enabled (`bev_minimap: true`), camera drops offline then returns online | Wait for `showOfflinePoster()` then stream recovery `attachLiveStream()` | `#live-bev-pip-canvas` hides while offline and un-hides automatically on recovery |
| In-place DB wipe cache & path safety | `app.state.db` open alongside overridden `base_dir` / `TRACKER_DB_PATH` | Call `wipe_custom_data(["db"], "WIPE", ...)` | Never wipes mismatched DB path; reloads galleries and invalidates replay/world caches on matching DB wipe |
| Review queue reload in VIEW mode | Active `VIEW` session with pending review candidates (`total > 0`) | `loadReviewQueue()` triggers `updatePagination()` | `#btn-review-bulk-dismiss` stays disabled and locked |
| Studio offline camera authoring | Camera in `offline`/`error` state while opened in `#studio` | Open `#studio` overlays tab for that camera | Authoring HUD/HUB overlays remain usable in `#studio` while `#live` suppresses them over offline poster |
| Diagnostics health contract check | `FRONTIER_DEBUG_OBSERVATIONS=1` | `GET /api/diagnostics/health` | `test_diagnostics_contract.py` passes cleanly including `selective_transfer` & `extension_build` |

## Verification Command

```bash
MPLBACKEND=Agg python -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py
```

## Milestone 1: Return HTTP 409 Conflict instead of 400 when _assert_wipe_scopes_idle()…

Section: P0 — High-Severity Contract, Concurrency & Overlay Recovery Findings

- [x] **dashboard/routers/admin_config.py**: Return HTTP `409 Conflict` instead of `400` when `_assert_wipe_scopes_idle()` rejects an active DVR/camera recording or job conflict (`RA-S8-01`), introducing a dedicated conflict exception class in `dashboard/services/admin_wipe_service.py` so `AGENTS.md` active-recording `409` parity holds; add backend route assertion in `tests/test_session8_wipe_and_diagnostics_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 2: Snapshot pool.streams under pool._lock

Section: P0 — High-Severity Contract, Concurrency & Overlay Recovery Findings

- [x] **dashboard/services/admin_wipe_service.py**: Snapshot `pool.streams` under `pool._lock` (or `snapshot_pool_streams(pool)`) and guard active `"analytics"` jobs alongside `"transcode"` jobs inside `_assert_wipe_scopes_idle()` (`RA-S8-02`); add regression tests in `tests/test_session8_wipe_and_diagnostics_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 3: Remove the && !bevPip.hidden guard before invoking…

Section: P0 — High-Severity Contract, Concurrency & Overlay Recovery Findings

- [x] **dashboard/static/js/interactive_canvas.js**: Remove the `&& !bevPip.hidden` guard before invoking `StudioOverlays.syncLiveBevPip(true)` so `#live-bev-pip-canvas` recovers and un-hides automatically when a camera transitions offline -> online (`RA-S8-03`); add Node VM recovery test in `tests/test_session8_bev_and_offline_overlays.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 4: Update test_create_app_mounts_diagnostics_when_flag_enabled

Section: P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

- [x] **tests/test_diagnostics_contract.py**: Update `test_create_app_mounts_diagnostics_when_flag_enabled` (`RA-STILL-FAILING-6e4e7d`) to assert the current diagnostics health contract fields (including `selective_transfer` and `extension_build`) without failing at base/HEAD, or confirm contract keys with `diagnostic_bridge.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 5: Preserve AuthSession.isAdmin() / rbacViewLocked lock when updating…

Section: P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

- [x] **dashboard/static/js/review_queue_controls.js**: Preserve `AuthSession.isAdmin()` / `rbacViewLocked` lock when updating `#btn-review-bulk-dismiss` inside `updatePagination()` (`RA-RBAC-01`); add VIEW-mode lock regression test in `tests/test_regress_audit_m7_view_guards.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 6: Verify _matches_db_path(explicit_db, target_path) in _resolve_open_db()…

Section: P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

- [x] **dashboard/services/admin_wipe_service.py**: Verify `_matches_db_path(explicit_db, target_path)` in `_resolve_open_db()` before reusing `explicit_db`, and invalidate runtime galleries/replay caches/world state after an in-place `"db"` wipe (`RA-S8-04`); add regression coverage in `tests/test_session8_wipe_and_diagnostics_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 7: Guard target.mkdir() against OSError

Section: P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

- [x] **dashboard/services/admin_wipe_service.py**: Guard `target.mkdir()` against `OSError`, include `"debug_session"` in `removed` when an empty `debug_session` tree is deleted (`deleted_root`), and avoid redundant `_rmtree_resilient()` inside bottom-up `os.walk` (plus handle directory symlinks cleanly) (`RA-S8-05`); add regression tests in `tests/test_session8_wipe_and_diagnostics_backend.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 8: Keep #studio HUD/HUB authoring visible when a camera is offline unless…

Section: P1 — Medium-Severity RBAC, DB/FS State, Overlay Isolation & Pre-Existing Test

- [x] **dashboard/static/js/unified_canvas_overlay.js**: Keep `#studio` HUD/HUB authoring visible when a camera is offline unless `scene.offline === true`, clear overlays on `hibernating` tiles in `dashboard/static/js/camera_grid.js`, pass `cameraId: msg.camera_id` in `dashboard/static/js/multiview/grid_tile_overlay.js`, and invalidate `_liveScenario` on edits plus re-check `resolveLiveTargetCamera() === cameraId` after `await fetch(...)` in `dashboard/static/js/studio_overlays.js` (`RA-S8-06`); add VM tests in `tests/test_session8_bev_and_offline_overlays.py`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 9: Avoid returning raw host filesystem paths in per-scope wipe errors JSON

Section: Low-Severity Hygiene

- [x] **dashboard/services/admin_wipe_service.py**: Avoid returning raw host filesystem paths in per-scope wipe `errors` JSON (return basename/relative scope path instead) and clear stale `#admin-wipe-result` on modal reopen / `VIEW` step-down plus reject empty scopes / missing `'WIPE'` token in programmatic `executeWipe()` in `dashboard/static/js/admin_wipe_ui.js` (`RA-LOW-01`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 10: Normalize client_host.strip().lower() in _readable()

Section: Low-Severity Hygiene

- [x] **dashboard/services/diagnostic_bridge.py**: Normalize `client_host.strip().lower()` in `_readable()`, cap buffered chunk before `extend()` to avoid single-chunk overshoot past `limit`, and check `Content-Type` / observation existence before buffering up to `8 MiB` (`RA-LOW-01`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 11: Guard typeof window !== 'undefined' before reading…

Section: Low-Severity Hygiene

- [x] **dashboard/static/js/bev_minimap.js**: Guard `typeof window !== 'undefined'` before reading `window.latestTelemetry` and align default `trails` visibility with `OverlayControlBar.LIVE_TOGGLES` (`false`) (`RA-LOW-01`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 12: Preserve RBAC VIEW lock (isAdmin() / rbacViewLocked) when restoring…

Section: Low-Severity Hygiene

- [x] **dashboard/static/js/world_minimap.js**: Preserve RBAC `VIEW` lock (`isAdmin()` / `rbacViewLocked`) when restoring `.disabled = false` across `#btn-save-world-pose`, `dashboard/static/js/camera_discovery.js`, `dashboard/static/js/universal_enrollment.js`, and `dashboard/static/js/video_library.js` (`RA-LOW-01`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 13: Split oversized test module

Section: Low-Severity Hygiene

- [x] **tests/test_step3_recording_provenance_and_studio_bev.py**: Split oversized test module (`450L`, over `350L` soft cap) into focused sibling test files (`RA-LOW-01`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`

## Milestone 14: Sync stale line counts, Session 8 status

Section: Docs & Rule Parity

- [x] Sync stale line counts, Session 8 status, and route-aware `8 MiB` diagnostics cap wording (`RA-DOCS-01`):
  - [x] **AGENTS.md**: Update `studio_overlays.js` line count from `219L` to `241L`.
  - [x] **docs/architecture/CURRENT_ARCHITECTURE.md**: Update snapshot header from `e19650c` to current `HEAD` and mark Session 8 `OBS-167`–`171` items resolved/follow-up accurately.
  - [x] **.agents/rules/debug-observations.md**: Replace blanket `64 KB` payload cap wording with route-aware `64 KB` default / `8 MiB` screenshot & import cap.
  - [x] **documentation/dashboard.rst**: Document the route-aware `8 MiB` screenshot/import body cap alongside the `64 KB` default diagnostics cap.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_session8_wipe_ui.py tests/test_session8_bev_and_offline_overlays.py tests/test_diagnostics_contract.py tests/test_regress_audit_m7_view_guards.py tests/test_modernization.py`
