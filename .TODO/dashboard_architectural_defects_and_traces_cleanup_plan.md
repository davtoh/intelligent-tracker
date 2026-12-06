# Dashboard Architectural Defects, Runtime Traces & Test Catalog Cleanup Plan

**Status:** In Progress  
**Active Milestone:** 1/3

## Architectural Pre-Flight & Invariants
- **FastAPI DI Parity (`ROUTER_BARE_DI_LOOKUP`)**: Every route handler and router helper in `dashboard/routers/` must receive collaborators (`db`, `camera_pool`, `scenario_mgr`) through FastAPI `Depends(...)` or `request.app.state` rather than calling bare `get_db()` / `get_camera_pool()` / `get_scenario_mgr()` inside route bodies.
- **Cross-Module Attribute & Runtime Trace Integrity**: Public properties/enums (`Role.value`, `RollingDvrWriter.dvr_dir`, `PipelineVideoWriter.using_fallback`) and active runtime trace crashes (`TRC-021` `/api/entities/{id}/ground-truth` 500, `TRC-014` `stream_telemetry.py` `NoneType.is_calibrated`) must have explicit contracts and regression tests before closing catalog entries.
- **Modularity Budgets**: Keep every modified file under `350` lines (hard ceiling `500`), classes `<= 10-12` methods, and functions `<= 40` lines.

## Scenario Combinations Matrix

| Scenario / Objective | Target Scope | Key Parameters | Exact Runnable Command |
| :--- | :--- | :--- | :--- |
| Scan Dashboard Routers & Services | `dashboard/` | `--path dashboard/ --strict` | `python -m unittest discover -s tests -p "test_dashboard_di.py"` |
| Verify Active Runtime Traces | `.diagnostics/trace_catalog.json` | `traces list --recent 10` | `python -m unittest discover -s tests -p "test_camera_probe_guard.py"` |
| Full Defect Catalog Gate | Repository-wide | `scan --strict` | `python -m unittest discover -s tests -p "test_*.py"` |

---

## Milestone 1: FastAPI Router DI Parity (`18 ROUTER_BARE_DI_LOOKUP` Defects)
- [ ] **dashboard/routers/analytics.py**: Inject `db` via `Depends(get_db)` in `delete_entity` (L248) and `list_sighting_sources` (L296) (`DEFECT-069`, `DEFECT-070`).
- [ ] **dashboard/routers/events_admin.py**: Inject `db` via `Depends(get_db)` in `get_events_facets_route` (L44) (`DEFECT-071`).
- [ ] **dashboard/routers/learned_classes.py**: Pass `Depends`-resolved collaborators into `_service` helpers (L57, L60) (`DEFECT-072`, `DEFECT-073`).
- [ ] **dashboard/routers/multiview.py**: Resolve pool via `websocket.app.state` / DI parameter in `websocket_multiview` (L38) (`DEFECT-074`).
- [ ] **dashboard/routers/review.py**: Replace bare `get_db()` / `get_camera_pool()` lookups across all 8 review endpoints (L142, L177, L196, L236, L256, L279, L299, L319) with `Depends(...)` parameters (`DEFECT-075`..`DEFECT-082`).
- [ ] **dashboard/routers/tagging.py**: Pass `Depends`-resolved collaborators into `_build_service` (L86, L89) and `_build_negative_service` (L228, L231) (`DEFECT-083`..`DEFECT-086`).
- [ ] **tests/test_dashboard_di.py**: Add DI override regression tests covering analytics, events_admin, learned_classes, multiview, review, and tagging routes.

**Verification:** `python -m unittest tests.test_dashboard_di`

---

## Milestone 2: Cross-Module Contracts & Active Runtime Traces (`TRC-*`) *(Deferred to Next Turn / Milestone)*
- [ ] **dashboard/routers/auth.py** & **dashboard/services/auth_service.py**: Normalize `Role` enum/string `.value` handling at L117 and L211 (`DEFECT-064`, `DEFECT-065`).
- [ ] **dashboard/services/dvr_service.py** & **dashboard/services/recording_dvr_bridge.py**: Expose explicit `dvr_dir` property on `RollingDvrWriter` and `using_fallback` property on `PipelineVideoWriter` (`DEFECT-066`, `DEFECT-067`).
- [ ] **dashboard/routers/analytics.py** & **dashboard/services/stream_telemetry.py**: Fix `TRC-021` (`GET /api/entities/{id}/ground-truth` `jsonable_encoder` `TypeError`) and `TRC-014` (`NoneType.is_calibrated` guard at `stream_telemetry.py:121`), then resolve verified `TRC-*` entries (`TRC-011`, `TRC-014`, `TRC-016`, `TRC-019`..`TRC-023`).

**Verification:** `python -m unittest discover -s tests -p "test_*auth*.py"`

---

## Milestone 3: Test-Suite Catalog Triage & Zero-Defect Strict Gate *(Deferred to Next Turn / Milestone)*
- [ ] **tests/test_step4_video_run_repo.py**: Wrap transaction fixture at L106 with explicit cleanup/rollback (`DEFECT-068`).
- [ ] **tests/**: Reconcile or dismiss test-double dynamic attribute findings (`DEFECT-002`..`DEFECT-063`) and verify zero active defects under `scan --strict`.

**Verification:** `python -m unittest tests.test_step4_video_run_repo`
