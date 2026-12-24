# Session 8 Plan: Maintenance Wipe, Diagnostics 8 MiB Upload, Offline Overlay Suppression & BEV Parity

- **Slug**: `session8_wipe_bev_offline_and_hud_upload`
- **Status**: `IN_PROGRESS`
- **Scope**: `OBS-167`, `OBS-170`, `OBS-171`, `OBS-168`
- **Related plan**: `hud_picked_element_overlay_compositing` (for `OBS-169` in `system-diagnostics`)
- **Modularity Guardrails**:
  - Do not expand near-cap modules: `dashboard/services/admin_config_service.py` (340L), `dashboard/static/js/admin_config_modal.js` (340L, test cap 349L), `dashboard/static/css/admin_modal.css` (180L hard test cap), `dashboard/static/js/interactive_canvas.js` (239L hard test cap), `dashboard/static/js/live_player.js` (340L), `intelligent_tracker/world/minimap.py` (< 230L).
  - Extract new wipe logic into `dashboard/services/admin_wipe_service.py`, `dashboard/static/js/admin_wipe_ui.js`, and `dashboard/static/css/admin_wipe.css`.

---

## Scenario Combinations Matrix

| Scenario | Expected Behavior | Verifying Milestone / Test |
| :--- | :--- | :--- |
| `POST /api/diagnostics/observations/{id}/screenshot` with PNG JSON body `> 64 KB` and `<= 8 MiB` | Body is read up to route-aware 8 MiB cap (not truncated at 65,537 B) and returns `201` | M1 (`test_session8_wipe_and_diagnostics_backend.py`) |
| `POST /api/diagnostics/observations/{id}/screenshot` or `/observations/import` `> 8 MiB` | Truncated at `8 MiB + 1` and returns `413 payload_too_large` | M1 (`test_session8_wipe_and_diagnostics_backend.py`) |
| Regular `POST /api/diagnostics/observation` `> 64 KB` | Still capped at `65,537 B` and returns `413` | M1 (`test_diagnostics_contract.py`) |
| `POST /api/admin/wipe` while concurrent `GET /api/auth/status` arrives | Runs off asyncio event loop via `asyncio.to_thread`; concurrent GET returns immediately without waiting for wipe I/O | M1 (`test_session8_wipe_and_diagnostics_backend.py`) |
| Wipe `db` scope while server holds open SQLite connection (Windows/POSIX) | Clears domain tables in-place via open `TrackerDB` connection (with rollback on error) — zero `WinError 32` partial failure | M1 (`test_session8_wipe_and_diagnostics_backend.py`) |
| Wipe directory scope containing locked file | `shutil.rmtree(..., onexc=...)` continues deleting unlocked files and records structured per-scope `status`, `files_removed`, and `error` | M1 (`test_session8_wipe_and_diagnostics_backend.py`) |
| Operator clicks `#btn-admin-execute-wipe` while request is in-flight | Execute button, scope checkboxes, and confirm token stay disabled with progress state; controls restore in `finally`; single status panel renders per-scope results (no duplicate banner) | M2 (`test_session8_wipe_ui.py`) |
| Disabled zone or tripwire (`active: false`) on Camera BEV or World Map | Hidden on Live BEV, Studio Camera BEV (unless `showInactive: true`), World Map telemetry/render, and homography BEV image | M3 (`test_session8_bev_and_offline_overlays.py`) |
| Live overlay toggles (`zones`, `tripwires`, `trails`, `bboxes`, `track_ids`) toggled on `#live` | BEV Minimap mirrors active visibility flags immediately and redraws on toggle change | M3 (`test_session8_bev_and_offline_overlays.py`) |
| Camera enters `offline`/`error`/`disabled` (`OFFLINE_POSTER_SVG`) or `404` on `/overlays` | `CanvasHudOverlay` and `HudHubManager` custom labels are suppressed, `#live-bev-pip-canvas` is hidden (stale `bev_minimap=true` reset on 404); both restore cleanly on recovery | M3 (`test_session8_bev_and_offline_overlays.py`) |

---

## Milestone 1: Diagnostics Route-Aware 8 MiB Body Cap (`OBS-170`) & Non-Blocking In-Place Admin Wipe (`OBS-167` Backend)

**Goal**: Stop truncating full-page HUD screenshot/import bodies at 64 KB, offload maintenance wipe off the asyncio event loop, clear the SQLite `db` scope in-place without Windows file-lock errors, eliminate double recursive `rglob`, and return structured per-scope results.

- [x] **dashboard/services/diagnostic_bridge.py**: Add `MAX_SCREENSHOT_BODY_READ = 8 * 1024 * 1024 + 1`, `MAX_BUNDLE_BODY_READ = 8 * 1024 * 1024 + 1`, and `_max_body_read(method, rel_path)` matching `connector_templates_obs.py`; apply `limit = _max_body_read(request.method, rel)` and `body = body[:limit]` inside `_frontier_diagnostics`.
- [x] **dashboard/services/admin_wipe_service.py**: Extract selective wipe orchestration (keeping `admin_config_service.py <= 340L`); skip `rglob` pre-measurement on unselected scopes and avoid double `rglob` on selected scopes; clear SQLite `db` scope in-place via open `TrackerDB` connection (delete domain tables inside a transaction with `rollback()` on error + WAL checkpoint/vacuum, avoiding Windows `WinError 32`); use resilient per-file `onexc` handler for directory scopes; return structured `results[]` per scope alongside `status`, `scopes`, `removed`, and `errors`.
- [x] **dashboard/services/admin_config_service.py**: Delegate `wipe_custom_data()` to `admin_wipe_service.py` (net line reduction).
- [x] **dashboard/routers/admin_config.py**: Offload `wipe_custom_data()` via `await asyncio.to_thread(...)` so concurrent HTTP requests never stall on the event loop.
- [x] **tests/test_session8_wipe_and_diagnostics_backend.py**: Add isolated `TestClient` + temp-dir unit/integration tests covering `> 64 KB` screenshot upload returning `201`, `> 8 MiB` returning `413`, concurrent request responsiveness during wipe, in-place SQLite table wipe without `WinError 32`, and structured per-scope wipe results (including partial locked-file reporting).

**Verifier (OS-agnostic)**:
- [x] POSIX: `.venv/bin/python -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_diagnostics_contract.py tests/test_step5_admin_rbac_and_config.py`
- [x] Windows: `.venv\Scripts\python.exe -m unittest tests/test_session8_wipe_and_diagnostics_backend.py tests/test_diagnostics_contract.py tests/test_step5_admin_rbac_and_config.py`

---

## Milestone 2: Admin Wipe Modal In-Flight Locking & Per-Scope Result UX (`OBS-167` Frontend)

*Deferred to Next Turn / Milestone*

**Goal**: Lock wipe controls while a wipe is in-flight, remove the duplicate top/bottom banner, display clear progress state, and render per-scope removed/skipped/error feedback.

- [x] **dashboard/static/js/admin_wipe_ui.js**: Extract wipe execution & UI state (keeping `admin_config_modal.js < 349L`); disable `#btn-admin-execute-wipe`, scope checkboxes, and `#admin-wipe-confirm-token` while in-flight; show active progress text/indicator; render per-scope status badges and error messages in `#admin-wipe-result` only (do not duplicate into `#admin-modal-feedback`); restore controls in `finally`.
- [x] **dashboard/static/js/admin_config_modal.js**: Delegate `executeWipe` and wipe state helpers to `window.AdminWipeUI`.
- [x] **dashboard/static/css/admin_wipe.css**: Add per-scope wipe status row/badge styles (keeping `admin_modal.css` at its 180L test cap) and wire stylesheet + script in `dashboard/static/partials/scripts_dvr_admin.html` and `dashboard/static/index.html`.
- [x] **dashboard/static/partials/modals/admin_modals.html**: Ensure `#admin-wipe-result` container supports structured per-scope status rows.
- [x] **tests/test_session8_wipe_ui.py**: Add Node VM tests for in-flight lock, single status banner, and per-scope success/partial/error rendering; verify `tests/test_step5_dvr_timeshift_and_rbac.py` line budgets pass.

**Verifier (OS-agnostic)**:
- [x] POSIX: `.venv/bin/python -m unittest tests/test_session8_wipe_ui.py tests/test_step5_dvr_timeshift_and_rbac.py`
- [x] Windows: `.venv\Scripts\python.exe -m unittest tests/test_session8_wipe_ui.py tests/test_step5_dvr_timeshift_and_rbac.py`

---

## Milestone 3: BEV Minimap Active-Only + Overlay Toggle Mirroring (`OBS-168`) & Offline Overlay Suppression (`OBS-171`)

*Deferred to Next Turn / Milestone*

**Goal**: Filter inactive zones and tripwires consistently on BEV and World Map, mirror Live overlay toggles (`zones`, `tripwires`, `trails`, `bboxes`, `track_ids`) into `BEVMinimap`, and suppress custom HUB labels and `#live-bev-pip-canvas` when a camera is offline/unavailable.

- [x] **intelligent_tracker/world/_minimap_tripwires.py**: Filter inactive tripwires (`active is not False`) and include `"active"` flag in serialized telemetry.
- [x] **intelligent_tracker/world/minimap.py**: Filter inactive zones in `_build_zones_telemetry()` (keep file `< 230L`).
- [x] **intelligent_tracker/world/_minimap_render.py**: Skip inactive zones/tripwires in `draw_world_zones_and_transitions()`.
- [x] **intelligent_tracker/homography.py**: Skip inactive zones in `_draw_bev_zones()`.
- [x] **dashboard/static/js/bev_minimap.js**: Filter `active !== false` in `drawProjectedZones()` and `drawProjectedTripwires()` (unless `opts.showInactive === true`); respect `opts.visibility` (`zones`, `tripwires`, `trails`, `bboxes`, `track_ids`) mirrored from Live overlay toggles.
- [x] **dashboard/static/js/studio_overlays.js**: Hide `#live-bev-pip-canvas` when camera is offline/unavailable; reset stale `state.overlays.bev_minimap` on `404`; forward Live overlay visibility flags into `BEVMinimap.render()` and redraw BEV on toggle change.
- [x] **dashboard/static/js/unified_canvas_overlay.js**: Guard `renderScene()` against offline/unavailable poster state so `CanvasHudOverlay` and `HudHubManager` custom labels are cleared and suppressed while offline (keeping `interactive_canvas.js <= 239L` and `live_player.js <= 340L`).
- [x] **tests/test_session8_bev_and_offline_overlays.py**: Add backend + Node VM tests for inactive zone/tripwire suppression on BEV/World Map, Live overlay toggle mirroring to BEV, and offline poster suppression + recovery of custom HUB labels and BEV PiP.

**Verifier (OS-agnostic)**:
- [x] POSIX: `.venv/bin/python -m unittest tests/test_session8_bev_and_offline_overlays.py tests/test_step4_session6_active_zones_and_tripwires.py tests/test_step2_overlays_bev_and_alignment.py tests/test_step1_frontend_bugs.py`
- [x] Windows: `.venv\Scripts\python.exe -m unittest tests/test_session8_bev_and_offline_overlays.py tests/test_step4_session6_active_zones_and_tripwires.py tests/test_step2_overlays_bev_and_alignment.py tests/test_step1_frontend_bugs.py`
