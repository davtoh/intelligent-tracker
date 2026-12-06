# Tooling Plan: Task State, Quiet Error Logs & Scoped Audit

Origin: Session 5 Step 1 / Milestone 2 retrospective. `diagnose.py audit --path <files>` produced no output and no
progress signal for >2 minutes when run as an agent background task, and the agent could not tell "slow" from "stuck".
Run by the user in a terminal, the same audit finished fine.

## Findings
- `typecheck_logs` shows `SKIPPED: No ruff/mypy installed in <system python>`: the audit resolves a system interpreter
  instead of the project `.venv` (violates the venv-first invariant).
- Full-repo `diagnose audit` runs ruff + mypy + AST smells over everything; the `--path` flag does not obviously skip
  repo-wide stages. Output is only emitted at the end.
- mypy error `Source file found twice under different module names` (`scripts/debug_inspect.py`) needs
  `--explicit-package-bases` or a mypy config fix.
- PowerShell 5.1 wraps native stderr as `NativeCommandError`, polluting agent output.

## Milestone 1: Task state + quiet logs (agent-facing contract)
- [ ] **system-diagnostics/scripts/diagnose.py**: every long command writes `.diagnostics/runs/<id>/state.json`
  (`queued|running|done|error|timeout`, `started_at`, `last_progress_at`, `stage`, `exit_code`) and full output to
  `.diagnostics/runs/<id>/output.log`.
- [ ] **system-diagnostics/scripts/diagnose.py**: stdout prints only a <= 15-line summary + run id + log path; add
  `diagnose.py runs list|status <id>|tail <id> --lines N`.
- [ ] **tests/**: unit tests for state transitions (done, error, timeout, killed) using temp dirs.

## Milestone 2: Audit stages, scoping & interpreter
- [ ] **diagnose.py audit**: emit stage markers (`ruff`, `mypy`, `smells`) with per-stage timeouts (default 120s) and
  heartbeat updates to `state.json`.
- [ ] **diagnose.py audit**: `--path` scopes ruff/mypy/smells to the given files; add `--only smells|ruff|mypy`.
- [ ] **diagnose.py audit**: resolve `.venv\Scripts\python.exe` / `.venv/bin/python` for ruff/mypy; report an explicit
  `SKIPPED (tool missing)` status instead of silent PASS.
- [ ] **pyproject/mypy config**: set `explicit_package_bases = true` to fix duplicate-module error.

## Milestone 3: Windows shell hygiene
- [ ] **system-diagnostics/scripts/run_diagnose.py**: run native commands via `subprocess` with
  `encoding='utf-8'`, redirecting stderr into the log file so PowerShell never emits `NativeCommandError` noise.
- [ ] **frontier-architect/scripts/plan_engine.py**: `verify` consumes `state.json` instead of scraping stdout.

## Verifier (OS-agnostic)
`python -m unittest discover -s system-diagnostics/tests -p "test_*.py"` and a scoped
`diagnose audit --path <changed files> --json` that completes in < 60s with a non-empty `state.json`.

## Scenario Combinations Matrix
| Scenario | Expected state | Output to agent |
| :--- | :--- | :--- |
| Audit passes | `done` | summary + run id |
| Defects found | `done` (exit 1) | top 5 + log path |
| Tool missing | `done` + `SKIPPED` stage | explicit skipped list |
| Stage exceeds timeout | `timeout` | stage name + log path |
| Process killed | `error` (stale heartbeat) | last stage + log tail pointer |
