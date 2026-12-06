# Regress-Audit Cleanup Backlog (Session 5 Branch)

- **Audited Branch**: `feature/debug-session-5-applications` (`045d97c40e6627fd7ca49fa7a5e44e3ab9b3f4e7`)
- **Base Ref**: `merge-base:main` (`01a1e57d3cc6dbefa860d76e9f4ea29494c1cd78`)
- **Scope**: 5 verified `new-long-function` modularity budget overruns (`41–52` lines vs `40` line limit) and 2 load-sensitive full-suite test failures (`test_motion_gate_speed_and_first_trigger`, `test_stream_worker_survives_transient_exceptions_and_recovers`; both pass in isolation).

---

## Phase 1: Trim `new-long-function` Modularity Overruns (`<= 40` lines)

- [x] **intelligent_tracker/camera_resolver.py**: Extract helper from `_resolve_numeric_camera()` (`41L -> <=40L`; finding `RA-NEW-LONG-FUNCTION-bfb5cf`).
- [x] **intelligent_tracker/cli/ctl.py**: Extract row-formatting helper from `cmd_history()` (`42L -> <=40L`; finding `RA-NEW-LONG-FUNCTION-b47697`).
- [x] **tests/test_dashboard_di.py**: Split or extract setup helper from `test_dependency_overrides_analytics_events_learned_review_tagging()` (`52L -> <=40L`; finding `RA-NEW-LONG-FUNCTION-2c5280`).
- [x] **tests/test_step1_session5_dvr_and_serialization.py**: Extract worker setup helper from `test_async_inference_and_live_metadata_deduplicate_cached_sightings_and_alerts()` (`45L -> <=40L`; finding `RA-NEW-LONG-FUNCTION-eaf744`).
- [x] **tests/test_step4_session5_cli_auth_and_layers.py**: Extract environment/app wiring helper from `setUp()` (`51L -> <=40L`; finding `RA-NEW-LONG-FUNCTION-34451e`).

---

## Phase 2: Harden Load-Flaky Tests *(Active)*

- [ ] **tests/test_analytics_scheduler.py**: Harden `test_motion_gate_speed_and_first_trigger()` against CPU contention under full-suite runs (observed `6.7058ms` vs `5.0ms` threshold).
- [ ] **tests/test_cross_platform_pipeline_hardening.py**: Harden `test_stream_worker_survives_transient_exceptions_and_recovers()` against full-suite timing/singleton contention (observed `'error' != 'online'`; passes in isolation).

---

## Verification

1. Modularity budget check (OS-agnostic):
   - `diagnose.py audit --path intelligent_tracker/camera_resolver.py intelligent_tracker/cli/ctl.py tests/test_dashboard_di.py tests/test_step1_session5_dvr_and_serialization.py tests/test_step4_session5_cli_auth_and_layers.py`
2. Targeted unit tests:
   - `MPLBACKEND=Agg python -m unittest tests/test_analytics_scheduler.py tests/test_cross_platform_pipeline_hardening.py tests/test_dashboard_di.py tests/test_step1_session5_dvr_and_serialization.py tests/test_step4_session5_cli_auth_and_layers.py`
3. Full regression suite:
   - `MPLBACKEND=Agg python -m unittest discover tests`
