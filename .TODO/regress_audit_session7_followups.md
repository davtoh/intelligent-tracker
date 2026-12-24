# Session 7 Regress-Audit Follow-Ups Backlog

Audit target: `feature/debug-session-6-perf-improvements` (`6cfe89a`) vs `feature/debug-session-6-applications` (`c64c17a`, 16 commits ahead, 0 behind).
Engine result: `diagnose.py regress-audit` exited `0` (`tests.delta: "fixed"`, base `1599 pass / 1 fail / 2 skip` -> HEAD `1667 pass / 0 fail / 2 skip`, `+67` added, `0` removed, `weakened: false`).
Overall profile verdict: **`Unverified`** (`generic` profile: `eval-parity` and `contract-diff` are `N/A`), with verified `high` and `medium` edge-case, security-boundary, and doc/rule-drift findings below.

## P0 — High-Severity Security, Rule & Doc-Parity Findings

## P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

## Low-Severity Hygiene

## Scenario Combinations Matrix

| Scenario | Precondition | Action | Expected Outcome |
| :--- | :--- | :--- | :--- |
| Diagnostics loopback behind proxy | `FORWARDED_ALLOW_IPS=*`, `IT_DEBUG_MODE=1`, `FRONTIER_DEBUG_OBSERVATIONS=1` | Remote client sends `GET /api/diagnostics/*` with spoofed `X-Forwarded-For: 127.0.0.1` | Blocked unless trusted-origin / client policy allows it |
| Same-origin check without `Host` | Request omits `Sec-Fetch-Site` and `Host` | Send `Origin: https://evil.example` to `POST /api/auth/resume-superuser` or diagnostics mutation | `is_same_origin_request()` returns `False` (`403`) |
| Replay `sample_rate` switch | Provider loads `sample_rate=1` at 30 FPS (`tolerance_s=0.08`) | `invalidate()` then load `sample_rate=10` run at 30 FPS | `tolerance_s` recomputes from `_base_tolerance_s` (~`0.38s`), not pinned at `0.08s` |
| Non-file empty-frame loop | RTSP/webcam stream reopens cleanly and returns empty frames | Run past `max_reconnect_attempts` | Worker stops with `_running=False` and `_eof=True` |
| VIEW-mode admin wipe & retry | Active `VIEW` session | Type `WIPE` + check scope in Admin modal; trigger camera retry banner | `#btn-admin-execute-wipe` and `#btn-banner-retry` stay disabled and locked |
| macOS synthetic MP4 probe | Host where `mp4v` fails to open | Run `pipeline_perf_and_replay_probe.py` and older probes | Helper falls back to `avc1`, checks `isOpened()` and `st_size > 0` |
| Breakpoint docs & rule parity | `responsive.css` compacts at `1600px` | Inspect `CURRENT_ARCHITECTURE.md`, `IDEAL_WORLD_ARCHITECTURE.md`, `CHANGELOG.md`, `responsive.css` | All cite `1025-1600px`, `13` viewports, and matching `.header-right` flex rule |

## Verification Command

```bash
MPLBACKEND=Agg python -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py
```

## Milestone 1: auth_middleware.py: Harden /api/diagnostics/* loopback gating (RA-01)…

Section: P0 — High-Severity Security, Rule & Doc-Parity Findings

- [x] **dashboard/services/auth_middleware.py**: Harden `/api/diagnostics/*` loopback gating (`RA-01`) against proxy-header spoofing (`dashboard/server.py` sets `proxy_headers=True` with optional `FORWARDED_ALLOW_IPS`): require `X-Diagnostics-Client: hud` / same-origin checks or explicit unproxied loopback validation where appropriate, and document the trusted-proxy constraint when `FORWARDED_ALLOW_IPS` is configured.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 2: pipeline_perf_and_replay_probe.py: Update _write_synthetic_mp4()…

Section: P0 — High-Severity Security, Rule & Doc-Parity Findings

- [x] **.diagnostics/probes/pipeline_perf_and_replay_probe.py**: Update `_write_synthetic_mp4()` (`RA-02`) to iterate `("mp4v", "avc1")` and validate `writer.isOpened()` and `st_size > 0` per `.agents/rules/pipeline_and_db_invariants.md`, and bring the 4 older probes (`cold_boot_world_probe.py`, `multiview_grid_wake_probe.py`, `replay_pipeline_probe.py`, `video_studio_contract_probe.py`) into parity.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 3: CURRENT_ARCHITECTURE.md: Sync header compaction breakpoint (1025-1440px…

Section: P0 — High-Severity Security, Rule & Doc-Parity Findings

- [x] **docs/architecture/CURRENT_ARCHITECTURE.md**: Sync header compaction breakpoint (`1025-1440px` -> `1025-1600px`) and CDP viewport count (`9` -> `13`) (`RA-03`) across `docs/architecture/CURRENT_ARCHITECTURE.md`, `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md`, and `CHANGELOG.md` after `6cfe89a` (OBS-135).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 4: auth_middleware.py: In is_same_origin_request() (RA-04), change if host…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **dashboard/services/auth_middleware.py**: In `is_same_origin_request()` (`RA-04`), change `if host and parsed.netloc.lower() != host:` to `if not host or parsed.netloc.lower() != host:` so requests with an `Origin` header and missing/empty `Host` (and no `Sec-Fetch-Site`) are rejected for both `/api/diagnostics/*` and `POST /api/auth/resume-superuser`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 5: file_detection_replay.py: Store self._base_tolerance_s separately from…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **dashboard/services/file_detection_replay.py**: Store `self._base_tolerance_s` separately from the per-stream computed `self.tolerance_s` (`RA-05`) and reset it in `invalidate()` so loading a `sample_rate=1` run does not permanently ratchet `tolerance_s` down to `0.08s` for subsequent strided runs (e.g. `sample_rate=10`).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 6: capture_worker.py: Enforce self.max_reconnect_attempts and set…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **intelligent_tracker/video/capture_worker.py**: Enforce `self.max_reconnect_attempts` and set `self._running = False; self._eof = True` on exhaustion inside `_handle_empty_frame()` (`RA-06`) to match `_handle_reconnection()`, preventing unbounded reconnect loops on non-file streams that reopen cleanly and immediately return empty frames.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 7: auth_view_guards.js: Close VIEW-mode unlock leaks (RA-07): preserve…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **dashboard/static/js/auth_view_guards.js**: Close `VIEW`-mode unlock leaks (`RA-07`): preserve `rbacViewLocked` / `AuthSession.isAdmin()` inside `updateWipeButtonState()` (`dashboard/static/js/admin_config_modal.js`) and `retryCameraConnection()` `finally` (`dashboard/static/js/camera_diagnostics_ui.js`); add `#btn-banner-retry` and mutating Security Alerts controls (`dashboard/static/partials/tabs/alerts.html`, `alerts_admin.js`, `alert_rules.js`) to `VIEW_LOCKED_SELECTORS`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 8: responsive.css: Align .header-right flex rule (RA-08) with…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **dashboard/static/css/responsive.css**: Align `.header-right` flex rule (`RA-08`) with `.agents/rules/frontend_and_multiview_invariants.md` (`@media (max-width: 1080px)` currently overrides `flex: 0 0 auto;` with `flex: 0 1 auto;` in column-wrap mode — either clarify the rule for `1081-1600px` or align the CSS rule).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 9: deployment.rst: Fix the cookie name (view_stepdown -> it_view_stepdown…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [x] **documentation/deployment.rst**: Fix the cookie name (`view_stepdown` -> `it_view_stepdown` per `dashboard/services/auth_service.py`) and move `POST /api/auth/resume-superuser` documentation (`RA-09`) out of the `intelligent-tracker-ctl` bullet into the dashboard RBAC/auth section.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 10: dashboard.rst: Document missing Session 7 features and sync stale…

Section: P1 — Medium-Severity Edge Cases, RBAC UI Guards & Docs Parity

- [ ] **documentation/dashboard.rst**: Document missing Session 7 features and sync stale snapshots (`RA-10`): add `StageProfiler`, `ProcessMonitorPerf`, `GET /api/processes` / `POST /api/processes/jobs/{job_id}/cancel`, `LiveRenderScheduler`, and `X-Diagnostics-Client: hud` mutation gating; refresh `docs/architecture/CURRENT_ARCHITECTURE.md` top snapshot (`f655011` -> current HEAD) and fix stale paths/line counts in `AGENTS.md` and `.agents/rules/frontend_and_multiview_invariants.md` (keeping `studio_canvas.js <= 245L` aligned).

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`

## Milestone 11: live_render_scheduler.js: Address minor hygiene items (RA-11): use {…

Section: Low-Severity Hygiene

- [ ] **dashboard/static/js/live_render_scheduler.js**: Address minor hygiene items (`RA-11`): use `{ passive: true, capture: true }` for scroll invalidation and support multiple pending callbacks if needed; pass/require `mono_s` consistently in `dashboard/services/multiview/thumbnail_cache.py`; guard `rbacViewLocked` inside `setActionButtonsDisabled()` in `dashboard/static/js/video_batch_reports.js`.

Verifier: `.venv/Scripts/python.exe -m unittest tests/test_step1_session7_perf_and_rtsp.py tests/test_step2_session7_diagnostics_and_rbac.py tests/test_step3_session7_header_and_disabled_ux.py tests/test_session6_regress_followups_ui.py tests/test_modernization.py`
