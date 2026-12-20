# Retro 16-Session Follow-Ups Backlog (2026-12-20)

Compiled from `retro_16sess_1220` local telemetry (`.frontier/LEARN_QUEUE.md`, `diagnose.py traces`, `diagnose.py defects`, `plan_engine.py reconcile`) so all pending lessons, runtime traces, scan defects, and ledger drift items are Git-tracked before switching computers.

- **Upstream tooling note:** Shared skill/tooling fixes from `retro_16sess_1220` live in `skills/.TODO/retro_16sess_1220_tooling_backlog.md`.
- **Unpushed branch note:** Confirm branch commits are pushed to remote before switching computers.

## Milestone 1: Learn Queue Promotion, Runtime Traces & Scan Defect Triage

*Active Execution Target.*

- [x] **AGENTS.md**: review and promote durable invariants from the 12 pending `.frontier/LEARN_QUEUE.md` candidates captured in the Pending Lessons Snapshot below (discard already-landed items, promote durable rules while keeping `AGENTS.md` under 24,000 bytes).
- [x] **dashboard/services/** and **intelligent_tracker/**: triage and resolve active runtime traces `TRC-001..009` (`TRC-008`/`TRC-009` temp `recorded_clip.mp4` `FileNotFoundError`; legacy `TRC-007` `signature_repo.py:181`, `TRC-006` `frame_overlay.py:115`, `TRC-005` `test_transcode_atomic_rollback.py:27`, `TRC-004` `video_jobs_service.py:77`, `TRC-003` `videos.py:172`, `TRC-002` `tracker/factory.py:30`, `TRC-001` `videos.py:167`) — fix any still-live bugs and resolve obsolete historical traces.
- [x] **tests/test_step3_worker_hibernation_and_ai_gating.py** and **tests/test_step2_demo_isolation.py**: triage the 14 active `diagnose.py scan` `CROSS_MODULE_MISSING_ATTR` defects (including `StreamManager._latest_telemetry`, `StreamManager.config_path`, `StreamManager.cfg`) — update stale test attribute references or dismiss confirmed false positives with rationale.

Verifier: `python -m unittest tests/test_step3_worker_hibernation_and_ai_gating.py tests/test_step2_demo_isolation.py` *(run via repo `.venv` Python: `.venv/bin/python` on macOS/Linux or `.venv\Scripts\python.exe` on Windows)*

## Milestone 2: Missing Retrospectives, Ledger Drift Repair & Verification

*Deferred to Next Turn / Milestone.*

- [x] **.frontier/plans/session7_perf_profiler_rbac_and_ux_master_roadmap/** and **.frontier/plans/regress_audit_session6_perf_followups/**: backfill missing `plan_engine.py retrospective` entries (`1/3` and `0/1` logged) so `LEARNING_SCAFFOLD.md` integrity warnings clear.
- [x] **.TODO/**: run `plan_engine.py reconcile --apply` and `plan_engine.py plan-doctor --fix unreachable-sha` (after reviewing dry-run output) to clean up the 9 drifted/stale plans (`camera_pipeline_and_detector_configuration_plan`, `local_mini_ci_plan`, `step_1_unified_pipeline_engine`, `step_2_scoped_world_graph`, `step_3_monolith_decomposition_di_sqlite`, `world_architecture_master_roadmap`, `dashboard_refactor_plan`, `dashboard_modernization_plan`, `milestone_plan`).
- [x] **tests/**: run full `diagnose.py scan`, `diagnose.py traces`, and `plan_engine.py plans` to verify 0 drift and clean active defect/trace catalogs.

Verifier: `python -m pytest -q` *(run via repo `.venv` Python: `.venv/bin/python` on macOS/Linux or `.venv\Scripts\python.exe` on Windows)*

## Pending Lessons Snapshot (from `.frontier/LEARN_QUEUE.md`)

- Dynamic pipeline factory with ONNX detector model and fallback mock detector integration
- SortTracker kwargs normalization and Capabilities API frontend gating
- VideoFeedModal and VideoBatch modal architecture with dynamic capabilities synchronization
- Normalize KeyError from DetectorFactory.create to ValueError in build_detector for consistent strict-mode contract
- FrameProcessor.step() uses tracker.update(detections, timestamp=now) and perf_counter FPS window to unify CLI and Dashboard stepping
- Subprocess entrypoint --help tests and order-independent sys.modules checks prevent unittest discover order flakiness
- Extract _lifecycle helpers early when WorldGraph methods approach 300-line class ceiling
- Initialize WorldEntity.last_seen with event/bridge timestamp rather than time.time() default so synthetic timestamps and deterministic TTL pruning work cleanly
- Always clear global app_module test fixtures in tearDownClass and verify _conn is not None in DB resolvers so closed test DBs do not leak across unittest discovery order.
- threading.RLock is a factory function in stdlib, so RLock | None raises TypeError at runtime without future annotations; use Any for optional lock annotations.
- Decomposing analytics and legacy camera/sync classes with property descriptors and zone_stats helpers keeps all classes <=10 methods and functions <=40 lines while preserving 100% backward compatibility
- Decomposing monolithic SPA HTML shells into Jinja2 partials rendered at GET / satisfies <250L modularity budgets while keeping both disk-level rglob HTML contract tests and HTTP response tests 100% green.

## Scenario Combinations Matrix

| Scenario | Trigger / Input | Expected Behavior | Verifier |
| :--- | :--- | :--- | :--- |
| Runtime trace resolution | Active `TRC-001..009` reviewed against current branch | Live bugs fixed with regression tests; obsolete historical traces resolved | `diagnose.py traces` |
| Test attribute defect triage | 14 `CROSS_MODULE_MISSING_ATTR` findings on `StreamManager.*` | Stale test refs fixed or confirmed FPs dismissed with rationale | `diagnose.py scan` + unit tests |
| Missing retrospective backfill | `session7` (`1/3`) and `regress_audit_session6_perf_followups` (`0/1`) | Integrity warnings cleared in `LEARNING_SCAFFOLD.md` | `plan_engine.py digest` |
| Plan drift repair | 9 drifted/stale plans from `reconcile` dry-run | Ledger statuses and rewritten SHAs repaired cleanly | `plan_engine.py plans` |
