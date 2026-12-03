# Diagnostic Bridge Restoration Plan

> **Target Scope**: `intelligent_tracker` runtime diagnostic bridge and log handler (`dashboard/services/`, `dashboard/app.py`).
> **Related Skills Plan**: `diagnostics_trace_and_brief_hardening_plan` (in `<skills_root>/.TODO/`; linked by slug only — zero absolute paths).
> **Goal**: Restore live trace emission to `.diagnostics/traces/trace_YYYYMMDD.jsonl` and `.diagnostics/trace_catalog.json` when running with `--local --debug --debug-observations` (`FRONTIER_DEBUG_OBSERVATIONS=1`).

---

## Scenario Combinations Matrix

| Scenario | Trigger | Expected Outcome | Verification |
| :--- | :--- | :--- | :--- |
| **Unhandled / Handled 5xx HTTP Response** | Request triggers a `5xx` error under `FRONTIER_DEBUG_OBSERVATIONS=1` | Correlated trace event written to `.diagnostics/traces/trace_YYYYMMDD.jsonl` and `trace_catalog.json` | Bridge unit/integration test |
| **Logged `ERROR+` Record** | Application logger emits `ERROR` or `CRITICAL` record | `diagnostic_log_handler.py` forwards structured trace event without blocking request path | Bridge unit/integration test |
| **WebSocket Handler Exception** | WebSocket endpoint raises an unexpected exception | Exception recorded with WS route context in `.diagnostics/traces/` | Bridge unit/integration test |
| **Test Suite Isolation** | Run `unittest` / `pytest` against `dashboard/` | Test exceptions do not pollute live `.diagnostics/trace_catalog.json` | `unittest` suite |

---

## Milestone 1: Diagnose & Restore Live Diagnostic Bridge Emission *(Active)*

- [x] **dashboard/services/diagnostic_bridge.py**: Investigate why `.diagnostics/traces/` stopped receiving events after `2026-11-21` and fix initialization/wiring so `FRONTIER_DEBUG_OBSERVATIONS=1` reliably attaches exception and `5xx` recording.
- [x] **dashboard/services/diagnostic_log_handler.py**: Ensure `ERROR+` log records emit correlated traces (including `recording_id` when present) without double-logging or swallowing errors.
- [x] **dashboard/app.py**: Verify `--local --debug --debug-observations` startup wiring installs the diagnostic bridge and middleware in the active ASGI/WebSocket stack.
- [x] **tests/test_diagnostic_bridge.py**: Add focused tests covering `5xx` responses, `ERROR+` log forwarding, WebSocket exception capture, and test-mode isolation.
- [x] **Verifier (Milestone 1)**:
  - [x] `python -m unittest discover -s tests -p "test_diagnostic_bridge*.py" -v`
