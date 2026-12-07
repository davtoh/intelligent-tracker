# Regress-Audit Follow-Up Backlog (Session 5 Branch)

- **Status:** `not_started`
- **Audited Branch:** `feature/debug-session-5-applications` (`3fb32bb1dc49073a97c12885c06ca4e656495f91`)
- **Base Ref:** `merge-base:main` (`01a1e57d3cc6dbefa860d76e9f4ea29494c1cd78`)
- **Scope:** Follow-up backlog from `/frontier-architect regress-audit` covering `SWEEP-01` (verified PiP inline-style leak & `preview_hub` visibility desync), `RA-STILL-FAILING-6e4e7d` (2 pre-existing clean-worktree test failures), and `SWEEP-02`–`SWEEP-06` (documentation & architecture snapshot drifts).

---

## Phase 1: Fix Live DVR PiP Inline-Style Leak & `preview_hub` Visibility Sync (`SWEEP-01`)

- [ ] **dashboard/static/js/live_dvr_layout.js**: Clear residual inline positioning (`left`, `top`, `right`, `bottom`) on `#live-stream-pane` and `#live-dvr-pane` inside `applyLiveOnlyLayout()` and `applyTimeshift()` before applying layout attributes, and invoke `window.HudHubManager?.syncDomHubs?.()` so `preview_hub` visibility and PiP coordinates stay synchronized on mode switches and primary swaps.
- [ ] **dashboard/static/js/hud_hub_manager.js**: Guard `syncDomHubs()` so inline positioning is cleared from the primary pane (or both panes when `data-dvr-layout !== 'pip'`) and never shifts a `position: relative` primary viewport.
- [ ] **tests/test_step2_session5_live_dvr_layouts.py**: Add Node VM regression test verifying that after `HudHubManager.syncDomHubs()` positions a PiP pane (`left`/`top`), exiting timeshift (`applyLiveOnlyLayout()`), switching to `split`/`single`, or calling `swapPrimary()` clears residual inline `left`/`top`/`right`/`bottom` styles and preserves `preview_hub` visibility.

---

## Phase 2: Isolate Clean-Worktree Test Failures (`RA-STILL-FAILING-6e4e7d`) *(Deferred to Next Turn / Milestone)*

- [ ] **tests/**: Reproduce the 2 detached-worktree test failures (present at both `01a1e57d3c` and `3fb32bb1dc`, while main workspace passes `1536/1536 OK`) in a clean temporary worktree, identify the untracked/gitignored dependency, and isolate those 2 tests with `tempfile.TemporaryDirectory()` / mocked fixtures so clean clones and CI worktrees pass 100%.

---

## Phase 3: Sync Documentation & Architecture Contracts (`SWEEP-02`–`SWEEP-06`) *(Deferred to Next Turn / Milestone)*

- [ ] **documentation/enterprise_hub_integration.rst**: Replace nonexistent `configs/admin.yaml` on line 148 with `configs/app_settings.yaml` to match `dashboard/services/admin_config_service.py:15` (`SWEEP-02`).
- [ ] **docs/architecture/CURRENT_ARCHITECTURE.md**: Update snapshot header (`Branch`, `HEAD`, line counts for `_event_formatters.py` `269L` and `video_jobs.py` `285L`), clear resolved `BUG-10`..`BUG-30` entries from §5, and add completed Session 5 Step 2 & Step 3 modules to §13 (`SWEEP-03`).
- [ ] **documentation/deployment.rst**: Update `/record/start` description on line 184 to note default `RollingDvrWriter` (`dvr.enabled=True`) with `PipelineVideoWriter` fallback (`SWEEP-04`).
- [ ] **documentation/vms.rst**: Update `/record/start` writer description on line 133 (`SWEEP-04`) and add `4x4` Matrix Multi-View to the grid modes overview on lines 31–38 (`SWEEP-05`).
- [ ] **AGENTS.md**: Refresh stale parenthetical near-cap line counts (`cameras.py 319L`, `video_jobs.py 285L`, `_event_formatters.py 269L`, `scrubber_library_bridge.js 347L`, `studio_overlays.js 249L`) while keeping the file strictly under `10 KB` (`SWEEP-06`).

---

## Verification

- `MPLBACKEND=Agg python -m unittest tests/test_step2_session5_live_dvr_layouts.py tests/test_step4_session5_multi_hub.py`
- `MPLBACKEND=Agg python -m unittest discover tests`
- `python -m sphinx -W --keep-going documentation/ documentation/_build/html/`
- `diagnose.py audit --path dashboard/static/js/live_dvr_layout.js dashboard/static/js/hud_hub_manager.js tests/test_step2_session5_live_dvr_layouts.py`
