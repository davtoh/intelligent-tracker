# Session 7 Empirical Performance, Pipeline Profiler, Safe Loopback Diagnostics & Header/Disabled UX Master Roadmap

> **Architecture Reference**: `docs/architecture/IDEAL_WORLD_ARCHITECTURE.md` (`ADRs 01–27`, Layers 1–5) & `docs/architecture/CURRENT_ARCHITECTURE.md` (§15, branch `feature/debug-session-6-perf-improvements`, `HEAD` `f655011`).
> **Audit Scope**: `6` triaged observations (`5` findings: `OBS-166`, `OBS-163`, `OBS-135`, `OBS-165`, `OBS-111` + `1` idea: `OBS-164`), `6` cross-layer audit items (`AUD-23`–`AUD-28`), `2` active `scan` architectural defects (`DEFECT-001`, `DEFECT-002`), and `TRC-032`/`TRC-034`.
> **Execution Rule**: Execute one Step at a time via child plans registered with `plan_engine.py` (`--parent session7_perf_profiler_rbac_and_ux_master_roadmap --milestone <N>`). Only Step 1 is expanded into a child plan upfront; Steps 2–3 remain *Deferred to Next Turn / Milestone* until Step 1 passes its Review Gate. Every Step enforces modularity budgets (`<= 350L` soft / `< 500L` hard, `<= 12` methods/class, `<= 40L`/function, routes `<= 25L`).
> **Related Plan (`system-diagnostics`)**: `Related plan: debug_hud_perf_inspector_and_reopen_lifecycle_plan` (Strict 1-Repo-Per-Plan: `OBS-111`, HUD `X-Diagnostics-Client: hud`, HTTP error surfacing, `py.cmd`/`py.sh` `.venv` auto-resolution, `hud_perf.js`, and `diagnose.py perf` live in the skills repository).

---

## Step 1: P0 Replay Cache Thrash, RTSP Exhaustion, Stage Profiler, Concurrency & `#live` Render Coalescing
- [x] **Child Plan**: `.TODO/step_1_session7_perf_bottlenecks_rtsp_and_probes.md` (`--parent session7_perf_profiler_rbac_and_ux_master_roadmap --milestone 1`).
- [x] **Goal**: Eliminate `FileDetectionReplayProvider` global `PRAGMA data_version` cache thrash (`124.4%` stack time, dropping `cam_01` from `30.0 FPS` to `10.4 FPS`), index `world_timeline_events(is_read)` (`86.11 ms` -> `< 5 ms`), throttle `ConfidenceEngine._persist_state()` (`15.6%`), cache synthetic gradients & bypass `CaptureReadGuard` for in-memory synthetic sources, stop infinite RTSP `401` reconnect loops (`AUD-23`, `TRC-032`/`034`), fix `DEFECT-001`/`002`, `multiview_churn_and_recording_probe` (`AUD-24`), and router DI/`503` parity (`AUD-28`); add a lightweight `StageProfiler` + Process Monitor **Pipeline Profiler** panel, harden DVR/recording memory & lock bounds (`AUD-25`), and add `pipeline_perf_and_replay_probe`; coalesce `#live` WS telemetry redraws via `requestAnimationFrame` with cached `DOMRect` and fix `AUD-27` frontend contracts (`OBS-166`).
- [x] **Verifier**:
  - [x] `diagnose.py audit --path intelligent_tracker dashboard --max-lines 350 --max-fn-lines 40` (zero expansion of near-cap files: `capture_worker.py`, `dvr_ring.py`, `app.js`, `studio.js`, `live_player.js`, `video_library.js`)
  - [x] `diagnose.py tests tests/test_step1_session7_perf_and_rtsp.py tests/test_step1_session7_profiler_and_concurrency.py tests/test_step1_session7_frontend_perf_contracts.py`
  - [x] `diagnose.py probe run pipeline_perf_and_replay_probe`
  - [x] `diagnose.py probe run multiview_churn_and_recording_probe`
  - [x] `diagnose.py probe run dvr_concurrency_and_rbac_probe`
  - [x] `diagnose.py probe run spa_nine_tab_cdp_probe`
  - [x] `diagnose.py scan --path intelligent_tracker dashboard scripts` (`0` active defects)
  - [x] `diagnose.py surface --verify --strict`
  - [x] `MPLBACKEND=Agg python -m unittest discover tests` + `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`
- [x] **Review Gate**: Fresh reviewer verifies diff, zero near-cap expansion, all tests/probes passing, empirical FPS parity (`cam_01 >= 22 FPS` under armed replay + DB writes), and resolves `OBS-166` before marking Step 1 complete.

---

## Step 2: Loopback Diagnostics Decoupling, Superuser Resume & RBAC UI Guard Parity
- [x] **Goal**:
  - [x] **Safe Loopback Dev Diagnostics in `VIEW` (`OBS-163`)**: Allow loopback (`127.0.0.1`, `::1`) mutating requests under `/api/diagnostics/*` while `FRONTIER_DEBUG_OBSERVATIONS=1` even in `VIEW` step-down, protected against cross-site browser requests by requiring same-origin (`Sec-Fetch-Site: same-origin` or matching `Origin`) **and** `X-Diagnostics-Client: hud` custom header (returning `404` when flag is unset and `403` on non-loopback or missing header).
  - [x] **Superuser Step-Down Recovery (`OBS-164`)**: Add `POST /api/auth/resume-superuser` (`dashboard/routers/auth.py`, exempted cleanly in `auth_middleware.py` with `resolve_auth_mode() == 'superuser'`, `ctx.auth_method == 'view_stepdown'`, and same-origin guard); render conditional `'Resume Superuser (ADMIN)'` button in `admin_modals.html` / `admin_config_modal.js` only when `auth_mode === 'superuser' && auth_method === 'view_stepdown'`.
  - [x] **`AuthSession` Reconnect Refresh, Logout Return Bug & `AUD-26` RBAC UI Guards**: Refresh `AuthSession` on WS reconnect/focus so UI never stays stuck displaying stale `VIEW` after server restart; fix `admin_config_modal.js` expecting a status object from boolean `AuthSession.logout()`; guard `studio_hub_drag.js` with `AuthSession.isAdmin()`; add missing `VIEW_LOCKED_SELECTORS` (`.overlay-feature-pill[data-hub-id]`, `#btn-live-title-edit-camera`, `#live-overlay-control-bar input[type="checkbox"]`, `#btn-resume-processing-mode`, `#btn-snapshot-save`, video action buttons).
- [x] **Verifier**: *(Deferred — expand in Step 2 child plan)* `diagnose.py tests` (loopback `/api/diagnostics/*` same-origin + header matrix, `resume-superuser` enforce-mode `403`, cross-site rejection, `AUD-26` Node VM guards) + `dvr_concurrency_and_rbac_probe` + resolve `OBS-163`, `OBS-164`.
> **Reconciliation Note (`2304d24` vs. `d4b82b2`)**: A local Step 2 commit (`2304d24`, preserved on branch `backup/local-step2-2304d24`) diverged from remote `d4b82b2` (which also proceeded through Step 3 `4cf6c4d`, rules `289b9fd`, and retro backlog `c8ad9f3`–`3c33544`). Remote `d4b82b2` was kept as the base because it fails closed when `Sec-Fetch-Site`/`Origin` are both absent, gates all `/api/diagnostics/*` routes to loopback + `observations_enabled()`, guards all 4 `studio_hub_drag.js` handlers, preserves `VIEW` locks in `video_jobs_ui.js`, and refreshes auth only on real WS reconnects (`wsReconnectAttempt > 0`). The remaining local gaps were cherry-picked on top of `3c33544`: `#btn-add-as-camera`, `#btn-delete-report-run`, `#btn-clear-report-runs`, `#btn-reeval-report-run` in `dashboard/static/js/auth_view_guards.js` and the `POST /api/auth/resume-superuser` note in `documentation/deployment.rst`.

---

## Step 3: Fluid `1025–1440px` Header Compaction, Universal `:disabled` CSS & Multi-Viewport CDP Guards
- [x] **Goal**:
  - [x] **Desktop/Laptop Header Compaction & Contrast (`OBS-135`)**: Compact `.header-right` text labels / secondary pills across `1025–1440px` (not only `<= 1280px`), add `width: 100%` to `.nav-tabs-container` under `1025–1080px` column wrap, let `.header-right` wrap/shrink cleanly so `#nav-tabs-container` retains `>= 45–50%` width at `1080px`/`1081px`/`1280px`/`1281px`/`1360px`, and fix low-contrast `#btn-open-enrollment` text visible in `OBS-135-1.png`.
  - [x] **Universal `:disabled` & `:not(:disabled):hover` Button Styles (`OBS-165`)**: Add global `.btn:disabled`, `.btn-link:disabled`, and `button:disabled` rules (`cursor: not-allowed; opacity: 0.52; pointer-events: auto` so hover tooltips & `not-allowed` cursor show clearly), wrap `:hover` rules with `:not(:disabled)` across `components.css`, `vms_grid.css`, `review.css`, `scrubber.css`, and `camera_ai_config.css`, and fix `video_jobs_ui.js:155` / `scrubber_library_bridge.js:80` disabled-state races.
- [x] **Verifier**: *(Deferred — expand in Step 3 child plan)* Multi-viewport CDP sweep (`580`/`768`/`1080`/`1081`/`1280`/`1281`/`1360`/`1920px` asserting `#nav-tabs-container` ratio & zero collisions, plus disabled-button computed `cursor === 'not-allowed'`) + `surface --verify --strict` + resolve `OBS-135`, `OBS-165`.

---

## Scenario Combinations Matrix (Master Level)

| Scenario | Trigger | Expected Outcome | Target Step |
| :--- | :--- | :--- | :--- |
| **Replay Cache Thrash Under Writes (`OBS-166`)** | Run synthetic `cam_01` alongside armed `yolov8` MP4 `CachedReplayProvider` with concurrent SQLite writes | `replay_reloads <= 1`, `cam_01 >= 22 FPS`, unread count `< 5 ms`, Process Monitor displays live `capture/worker/ai` FPS & stage ms | Step 1 (M1–M2) |
| **RTSP `401` Exhaustion (`AUD-23`, `TRC-032`)** | Start RTSP source returning `401` until `max_reconnect_attempts` exhausted | `VideoSource._eof` becomes `True`; `read()` stays stopped instead of restarting infinite 10-attempt loops | Step 1 (M1) |
| **Stale Probe, Scan & DVR Concurrency (`AUD-24`, `AUD-25`, `DEFECT-001/002`)** | Run `multiview_churn_and_recording_probe`, `scan`, and long recording + stalled FFmpeg release | All probes pass; `0` active `scan` defects; `_recorded_frames` bounded; `release()` does not block on `_io_lock`; `stop()` join `>= 2.2s` | Step 1 (M1–M2) |
| **`#live` Render & Session 6 Contracts (`AUD-27`)** | Stream WS telemetry on `#live`, switch tabs, drag video HUD, call `Studio.getState()` | `rAF`-coalesced redraws, cached `DOMRect`, no forced MJPEG reconnect on healthy same-cam return, `?annotated=false` studio fallback | Step 1 (M3) |
| **Loopback Diagnostics in `VIEW` & Resume (`OBS-163`, `OBS-164`, `AUD-26`)** | Step down in `--debug`, click HUD Confirm, click Resume Superuser; repeat in `enforce` mode & cross-site | Loopback HUD Confirm succeeds with `X-Diagnostics-Client: hud` + same-origin (blocked cross-site & when flag off); `resume-superuser` returns `403` in `enforce`; `studio_hub_drag` locked in `VIEW` | Step 2 |
| **Laptop Header & Disabled Buttons (`OBS-135`, `OBS-165`)** | Resize across `1080/1081/1280/1281/1360px`; hover disabled `#btn-video-analyze` | `#nav-tabs-container` keeps `>= 45%` width with readable `#btn-open-enrollment`; disabled buttons show `cursor: not-allowed` and zero hover glow | Step 3 |
