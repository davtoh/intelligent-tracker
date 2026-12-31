#!/usr/bin/env python3
"""Workspace seam probe for Session 10: live stall telemetry, WS restart teardown, synthetic normalization & IP rebind."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _check_empty_frame_stall_broadcast(failures: list[str]) -> bool:
    from dashboard.services.camera_diagnostics import CameraHealthManager
    from dashboard.services.stream_worker_recovery import publish_error_placeholders

    bcast, notify = MagicMock(), MagicMock()
    async_w = SimpleNamespace(clear_latest_result=MagicMock())
    mgr = SimpleNamespace(
        camera_id="cam_probe_stall", name="Probe", width=320, height=240, _lock=threading.Lock(),
        _latest_telemetry={"status": "online", "fps": 12.0, "active_tracks": [{"track_id": 1}]},
        _latest_jpeg=b"old", _latest_raw_jpeg=b"old", _latest_raw_frame="frame",
        _broadcast_telemetry=bcast, notify_frame_ready=notify,
    )
    try:
        publish_error_placeholders(mgr, "NO_FRAMES_DECODED", "stalled", status="stalled", async_worker=async_w)
        ok = (
            mgr._latest_telemetry["fps"] == 0.0
            and mgr._latest_telemetry["active_tracks"] == []
            and mgr._latest_telemetry["status"] == "stalled"
            and mgr._latest_raw_frame is None
            and bcast.called
            and notify.called
            and async_w.clear_latest_result.called
        )
        if not ok:
            failures.append(f"empty-frame stall broadcast failed: {mgr._latest_telemetry}")
        return ok
    finally:
        CameraHealthManager()._reports.pop("cam_probe_stall", None)


def _check_ws_teardown_close(failures: list[str]) -> bool:
    from dashboard.services.stream_subscribers import StreamSubscriberRegistry

    reg = StreamSubscriberRegistry()
    received: list[dict[str, object]] = []
    q: asyncio.Queue[object] = asyncio.Queue()
    reg.register_ws_subscriber(q)
    reg.register_ws_subscriber(received.append)
    closed = reg.close_ws_subscribers(code=1012, reason="restart")
    ok = closed == 2 and bool(received) and (not q.empty())
    if not ok:
        failures.append(f"ws teardown close failed: closed={closed} received={received}")
    return ok


def _check_synthetic_normalization(failures: list[str]) -> bool:
    from dashboard.services.camera_config_store import CameraConfigStore

    with tempfile.TemporaryDirectory(prefix="it_probe_s10_") as tmp:
        store = CameraConfigStore(config_file=os.path.join(tmp, "cameras.json"))
        entry = store.build_and_store_entry("cam_syn", "Demo", "mock", cam_type="synthetic")
        ok = entry["source"] == "synthetic" and entry["type"] == "synthetic" and entry["detector"] == "mock"
        if not ok:
            failures.append(f"synthetic normalization failed: {entry}")
        return ok


def _check_ip_rebind_preservation(failures: list[str]) -> bool:
    from dashboard.camera_pool import CameraPool
    from dashboard.services.camera_diagnostics import CameraHealthManager
    from dashboard.services.camera_rebind_service import discover_rebind_candidates, rebind_camera_ip
    from intelligent_tracker.discovery.types import DiscoveredCamera

    with tempfile.TemporaryDirectory(prefix="it_probe_s10_rebind_") as tmp:
        pool = CameraPool(config_file=os.path.join(tmp, "cameras.json"), autostart=False)
        try:
            pool._config_store.build_and_store_entry(
                "cam_rebind", "Hall", "rtsp://admin:Pr0beRebindPw@192.168.1.20:554/stream1",
                details={"mac": "aa:bb:cc:11:22:33"}, hubs={"h0": {"x": 0.5, "y": 0.5}},
            )
            CameraHealthManager().set_error("cam_rebind", "timeout", "RTSP_TIMEOUT")
            def _disc(**_kw):
                return [DiscoveredCamera(id="o1", name="Hall", source="rtsp://192.168.1.88:554/stream1", type="onvif", ip="192.168.1.88", details={"mac": "aa:bb:cc:11:22:33"})]
            st_d, body_d = discover_rebind_candidates(pool, "cam_rebind", active_verify=False, discover_fn=_disc)
            with patch.object(pool._coordinator, "restart_stream"):
                st_r, body_r = rebind_camera_ip(pool, "cam_rebind", "192.168.1.88")
            sec = pool._config_store.secret_store.get_camera_secret("cam_rebind") or {}
            ok = (
                st_d == 200 and len(body_d["candidates"]) == 1
                and st_r == 200 and body_r["secret_preserved"] is True
                and sec.get("password") == "Pr0beRebindPw" and sec.get("host") == "192.168.1.88:554"
                and pool.camera_configs["cam_rebind"].get("hubs") == {"h0": {"x": 0.5, "y": 0.5}}
                and "Pr0beRebindPw" not in json.dumps(body_r)
            )
            if not ok:
                failures.append(f"rebind check failed: disc=({st_d},{body_d}) rebind=({st_r},{body_r})")
            return ok
        finally:
            CameraHealthManager()._reports.pop("cam_rebind", None)
            pool.stop_all()


def _check_probe_guard_isolation(failures: list[str]) -> bool:
    from intelligent_tracker.camera_probe_guard import CameraProbeGuard, CameraProbeTimeoutError

    guard = CameraProbeGuard(recovery_cooldown_s=5.0)
    ev = threading.Event()
    try:
        try:
            guard.run(lambda: ev.wait(timeout=2.0), timeout_s=0.06, label="discover-usb")
            failures.append("discover-usb did not time out as expected")
            return False
        except CameraProbeTimeoutError:
            pass
        val = guard.run(lambda: "live-ok", timeout_s=0.5, label="cam_live")
        ok = guard.is_wedged("discover-usb") and (not guard.is_wedged("channel:cam_live")) and val == "live-ok"
        if not ok:
            failures.append("probe guard scope isolation failed")
        return ok
    finally:
        ev.set()


def run_probe() -> dict[str, Any]:
    failures: list[str] = []
    details = {
        "empty_frame_stall_broadcast": _check_empty_frame_stall_broadcast(failures),
        "ws_teardown_close": _check_ws_teardown_close(failures),
        "synthetic_normalization": _check_synthetic_normalization(failures),
        "ip_rebind_preservation": _check_ip_rebind_preservation(failures),
        "probe_guard_isolation": _check_probe_guard_isolation(failures),
        "failures": failures,
    }
    status = "ok" if not failures else "error"
    return {
        "status": status,
        "summary": "Session 10 stall telemetry, WS teardown, synthetic, IP-rebind, and scoped probe-guard checks passed." if status == "ok" else "; ".join(failures),
        "details": details,
    }


if __name__ == "__main__":
    out = run_probe()
    print(json.dumps(out, indent=2))
    raise SystemExit(0 if out["status"] == "ok" else 1)
