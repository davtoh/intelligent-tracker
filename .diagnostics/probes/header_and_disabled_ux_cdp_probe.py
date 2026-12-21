#!/usr/bin/env python3
"""Diagnostic Probe: header_and_disabled_ux_cdp_probe (OBS-135, OBS-165)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest.mock

REPO_ROOT = Path(__file__).resolve().parents[2]
PROBES_DIR = Path(__file__).resolve().parent
for p in (REPO_ROOT, PROBES_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from spa_nine_tab_cdp_probe import DIAGNOSE_PY, _start_server, _stop_server

SWEEP_JS_PATH = PROBES_DIR / "header_and_disabled_ux_sweep.js"
VIEWPORTS = (
    "580x900", "768x900", "1080x900", "1081x900",
    "1280x900", "1281x900", "1360x900", "1440x900",
    "1441x900", "1500x900", "1600x900", "1601x900", "1920x1080",
)
HEADER_SELECTORS = ".header-left,.nav-tabs-container,.header-right,#btn-open-enrollment"
NAV_RATIO_WIDTHS = {1080, 1081, 1280, 1281, 1360, 1440, 1441, 1500, 1600}


def _parse_cdp_outputs(stdout: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dec = json.JSONDecoder()
    pos = 0
    vp_reports: list[dict[str, Any]] = []
    eval_data: dict[str, Any] = {}
    while (idx := stdout.find("{", pos)) >= 0:
        obj, end = dec.raw_decode(stdout[idx:])
        if isinstance(obj, dict):
            if isinstance(obj.get("viewports"), list):
                vp_reports = obj["viewports"]
            elif "navWidthRatio" in obj:
                eval_data = obj
            elif isinstance(obj.get("eval", {}).get("value"), dict) and "navWidthRatio" in obj["eval"]["value"]:
                eval_data = obj["eval"]["value"]
        pos = idx + end
    return vp_reports, eval_data


def _rect_box(entry: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(entry, dict):
        return None
    rect = entry.get("rect")
    if not isinstance(rect, dict):
        return None
    w = float(rect.get("width", 0))
    h = float(rect.get("height", 0))
    if w <= 0 or h <= 0:
        return None
    x = float(rect.get("x", 0))
    y = float(rect.get("y", 0))
    return (x, y, x + w, y + h)


def _check_viewport_report(rep: dict[str, Any], failures: list[str]) -> dict[str, Any]:
    vp = str(rep.get("requestedViewport") or "")
    width = int(vp.split("x", 1)[0]) if "x" in vp else int(rep.get("viewport", {}).get("innerWidth", 0))
    overflow_x = bool(rep.get("viewport", {}).get("hasHorizontalWindowScroll", False))
    if overflow_x:
        failures.append(f"{vp}: horizontal overflow detected")
    q = rep.get("queriedSelectors") or {}
    boxes = [(sel, _rect_box(q.get(sel))) for sel in (".header-left", ".nav-tabs-container", ".header-right")]
    visible = [(sel, box) for sel, box in boxes if box is not None]
    overlaps = _find_overlaps(visible)
    if overlaps:
        failures.append(f"{vp}: header overlaps detected: {overlaps}")
    nav_box = _rect_box(q.get(".nav-tabs-container"))
    nav_w = (nav_box[2] - nav_box[0]) if nav_box else 0.0
    ratio = round(nav_w / width, 4) if width > 0 else 0.0
    if width in NAV_RATIO_WIDTHS and ratio < 0.45:
        failures.append(f"{vp}: .nav-tabs-container width ratio {ratio} < 0.45 (width={nav_w:.1f})")
    return {"overflowX": overflow_x, "navWidth": round(nav_w, 1), "navWidthRatio": ratio, "overlaps": overlaps}


def _find_overlaps(visible: list[tuple[str, tuple[float, float, float, float]]]) -> list[dict[str, Any]]:
    overlaps: list[dict[str, Any]] = []
    for i in range(len(visible)):
        sa, ba = visible[i]
        for j in range(i + 1, len(visible)):
            sb, bb = visible[j]
            ox = min(ba[2], bb[2]) - max(ba[0], bb[0])
            oy = min(ba[3], bb[3]) - max(ba[1], bb[1])
            if ox > 1 and oy > 1:
                overlaps.append({"a": sa, "b": sb, "overlapX": round(ox, 1), "overlapY": round(oy, 1)})
    return overlaps


def _check_eval_data(eval_data: dict[str, Any], failures: list[str]) -> None:
    if eval_data.get("enrollColor") != "rgb(255, 255, 255)":
        failures.append(f"#btn-open-enrollment color {eval_data.get('enrollColor')} != rgb(255, 255, 255)")
    checks = eval_data.get("disabledChecks") or {}
    for key in ("analyze", "addCamera"):
        btn = checks.get(key)
        if not isinstance(btn, dict):
            failures.append(f"1280x900: missing disabled button snapshot for {key}")
            continue
        if not btn.get("disabled"):
            failures.append(f"1280x900: #{btn.get('id')} expected disabled=true")
        if btn.get("cursor") != "not-allowed":
            failures.append(f"1280x900: #{btn.get('id')} cursor {btn.get('cursor')} != not-allowed")
        if float(btn.get("opacity", 1.0)) > 0.6:
            failures.append(f"1280x900: #{btn.get('id')} opacity {btn.get('opacity')} > 0.6")
        if btn.get("pointerEvents") == "none":
            failures.append(f"1280x900: #{btn.get('id')} pointer-events must not be none")


def _run_single_cdp_session(port: int, js_file: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    cmd = [
        sys.executable, str(DIAGNOSE_PY), "ui",
        "--url", f"http://127.0.0.1:{port}/",
        "--headless", "--no-capture-runtime",
        "--window-size", "1280x900",
        "--audit-layout",
        "--viewports", ",".join(VIEWPORTS),
        "--selectors", HEADER_SELECTORS,
        "--wait", "0.8",
        "--eval-file", str(js_file),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=50, check=False)
    except subprocess.TimeoutExpired as exc:
        return [], {}, f"CDP multi-viewport session timed out: {exc}"
    vp_reports, eval_data = _parse_cdp_outputs(proc.stdout or "")
    if len(vp_reports) < len(VIEWPORTS) or not eval_data:
        return [], {}, f"Incomplete CDP output (vps={len(vp_reports)}, eval={bool(eval_data)}, rc={proc.returncode}): {(proc.stderr or '')[:200]}"
    return vp_reports, eval_data, None


def run_probe() -> dict[str, Any]:
    """Run single-session multi-viewport header compaction and disabled-button CDP checks."""
    failures: list[str] = []
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmpdir, unittest.mock.patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False):
        tmp = Path(tmpdir)
        js_file = tmp / "header_sweep.js"
        js_file.write_text(SWEEP_JS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        srv, th, port, refs, orig_init = _start_server(tmp)
        try:
            vp_reports, eval_data, infra_err = _run_single_cdp_session(port, js_file)
        finally:
            _stop_server(srv, th, refs, orig_init)
    if infra_err:
        return {"status": "INFRA_UNAVAILABLE", "summary": infra_err, "details": {"failures": failures}}
    for rep in vp_reports:
        vp = str(rep.get("requestedViewport") or "unknown")
        results[vp] = _check_viewport_report(rep, failures)
    _check_eval_data(eval_data, failures)
    status = "error" if failures else "ok"
    summary = (
        f"header_and_disabled_ux_cdp_probe: {len(failures)} failure(s)"
        if failures
        else f"header_and_disabled_ux_cdp_probe passed across {len(VIEWPORTS)} viewports."
    )
    return {"status": status, "summary": summary, "details": {"results": results, "eval": eval_data, "failures": failures}}


if __name__ == "__main__":
    res = run_probe()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["status"] == "ok" else 1)
