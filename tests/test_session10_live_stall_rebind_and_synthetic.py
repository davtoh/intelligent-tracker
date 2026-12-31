"""Isolated backend and Node VM tests for Session 10 Milestone 1."""

import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.camera_route_helpers import build_update_response
from dashboard.services.diagnostic_bridge import MAX_SCREENSHOT_BODY_READ, _max_body_read
from dashboard.services.recording_dvr_bridge import build_active_recording_status, tick_stalled_recording_watchdog
from dashboard.services.stream_subscribers import StreamSubscriberRegistry
from dashboard.services.stream_worker_recovery import publish_error_placeholders
from intelligent_tracker.camera_resolver import CameraPathResolver
from intelligent_tracker.discovery.connection import _test_synthetic_source
from intelligent_tracker.video._dvr_ffmpeg_helpers import (
    check_dvr_duration_watchdog,
    compute_cfr_repeat_count,
    compute_stall_metrics,
)
from intelligent_tracker.video.capture_helpers import handle_file_eof, mark_reconnect_exhausted, reset_fps_telemetry

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_node_stdin(script: str) -> dict:
    proc = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, encoding="utf-8", timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestSession10Backend(unittest.TestCase):
    """Backend tests for stall FPS/track clearing, DVR watchdog, WS close, synthetic parity, and bridge cap."""

    def test_reset_fps_telemetry_and_eof_helpers(self) -> None:
        worker = SimpleNamespace(
            source="rtsp://192.0.2.1/s", _measured_fps=24.5, _last_frame_time=12.0,
            _frame_interval_samples=[0.04, 0.05], _running=True, _eof=False, _is_connected=True, _queue=None,
        )
        reset_fps_telemetry(worker)
        self.assertEqual(worker._measured_fps, 0.0)
        self.assertIsNone(worker._last_frame_time)
        self.assertEqual(worker._frame_interval_samples, [])
        worker._measured_fps = 19.0
        mark_reconnect_exhausted(worker, "exhausted")
        self.assertEqual(worker._measured_fps, 0.0)
        self.assertTrue(worker._eof)
        worker._measured_fps = 15.0
        handle_file_eof(worker)
        self.assertEqual(worker._measured_fps, 0.0)

    def test_publish_error_placeholders_clears_tracks_cache_and_broadcasts(self) -> None:
        bcast, notify = MagicMock(), MagicMock()
        async_w = SimpleNamespace(clear_latest_result=MagicMock())
        mgr = SimpleNamespace(
            camera_id="cam_s10", name="S10", width=320, height=240, _lock=threading.Lock(),
            _latest_telemetry={"status": "online", "fps": 14.0, "active_tracks": [{"track_id": 1}]},
            _latest_jpeg=b"old", _latest_raw_jpeg=b"old", _latest_raw_frame="frame",
            _broadcast_telemetry=bcast, notify_frame_ready=notify,
        )
        self.addCleanup(CameraHealthManager()._reports.pop, "cam_s10", None)
        publish_error_placeholders(mgr, "NO_FRAMES_DECODED", "stalled", status="stalled", async_worker=async_w)
        async_w.clear_latest_result.assert_called_once()
        self.assertEqual(mgr._latest_telemetry["fps"], 0.0)
        self.assertEqual(mgr._latest_telemetry["active_tracks"], [])
        self.assertEqual(mgr._latest_telemetry["status"], "stalled")
        self.assertIsNone(mgr._latest_raw_frame)
        bcast.assert_called_once()
        notify.assert_called_once()

    def test_dvr_stall_metrics_catchup_cap_and_watchdog(self) -> None:
        stalled, dur = compute_stall_metrics(10.0, 13.5, is_open=True, stall_threshold_s=2.0)
        self.assertTrue(stalled)
        self.assertAlmostEqual(dur, 3.5, places=2)
        not_stalled, _ = compute_stall_metrics(10.0, 13.5, is_open=False)
        self.assertFalse(not_stalled)
        capped = compute_cfr_repeat_count(
            fps=20.0, frames_written=10, first_frame_mono=0.0, now_mono=10.0, last_frame_mono=0.5, stall_recovery_s=2.0,
        )
        self.assertLessEqual(capped, 10)
        writer = SimpleNamespace(
            _lock=threading.RLock(), _is_open=True, max_duration_s=5.0, _start_mono=100.0,
            needs_finalize=False, _now_mono=lambda: 106.0,
        )
        self.assertTrue(check_dvr_duration_watchdog(writer))
        self.assertFalse(writer._is_open)
        self.assertTrue(writer.needs_finalize)

    def test_tick_stalled_recording_watchdog_finalizes_without_frames(self) -> None:
        writer = SimpleNamespace(
            is_open=True, check_duration_watchdog=lambda: True,
            snapshot=lambda: {"stalled": True, "stall_duration_s": 6.0},
        )
        ctrl = SimpleNamespace(
            _lock=threading.RLock(), _writer=writer, _active_meta={"recording_id": "r1"},
            _current_processing_mode=lambda: (None, "full_analytics"),
            _finalize_locked=MagicMock(return_value=(writer, {"status": "completed"}, False, [], {})),
            _post_finalize_outside_lock=MagicMock(),
        )
        self.assertTrue(tick_stalled_recording_watchdog(ctrl))
        ctrl._finalize_locked.assert_called_once()
        ctrl._post_finalize_outside_lock.assert_called_once()
        status = build_active_recording_status(ctrl, writer, {"recording_id": "r1"})
        self.assertTrue(status["stalled"])
        self.assertEqual(status["stall_duration_s"], 6.0)

    def test_ws_close_subscribers_notifies_and_clears(self) -> None:
        reg = StreamSubscriberRegistry()
        q: asyncio.Queue = asyncio.Queue()
        received: list[dict[str, object]] = []
        reg.register_ws_subscriber(q)
        reg.register_ws_subscriber(received.append)
        closed = reg.close_ws_subscribers(code=1012, reason="restart")
        self.assertEqual(closed, 2)
        self.assertTrue(q.get_nowait()["__ws_close__"])
        self.assertEqual(received[0]["code"], 1012)
        self.assertEqual(reg.subscriber_count, 0)

    def test_ws_endpoint_closes_1012_when_manager_stops(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.routers import streaming

        app = FastAPI()
        app.include_router(streaming.router)
        reg = StreamSubscriberRegistry()
        fake_mgr = SimpleNamespace(
            register_ws_subscriber=reg.register_ws_subscriber,
            unregister_ws_subscriber=reg.unregister_ws_subscriber,
            is_running=True, _stop_event=threading.Event(),
        )
        auth_ctx = SimpleNamespace(role=streaming.Role.VIEW)
        with patch.object(streaming, "authorize_websocket", return_value=(True, "")), \
             patch.object(streaming, "authenticate_websocket_ctx", return_value=auth_ctx), \
             patch.object(streaming, "is_websocket_view_allowed", return_value=True), \
             patch.object(streaming, "get_active_stream_manager", return_value=fake_mgr), \
             TestClient(app) as client:
            with client.websocket_connect("/ws/cam_s10") as ws:
                threading.Timer(0.05, lambda: reg.close_ws_subscribers(code=1012, reason="stop")).start()
                msg = ws.receive()
                self.assertEqual(msg["type"], "websocket.close")
                self.assertEqual(msg["code"], 1012)

    def test_synthetic_demo_aliases_and_degraded_update_response(self) -> None:
        resolved, meta = CameraPathResolver.resolve_camera_source("demo")
        self.assertEqual((resolved, meta["resolved_by"], meta["status"]), ("synthetic", "synthetic", "ok"))
        for alias in ("synthetic", "mock", "test", "demo"):
            res = _test_synthetic_source(f" {alias.upper()} ")
            assert res is not None
            self.assertTrue(res["success"])
            self.assertEqual(res["backend"], "synthetic")
        with tempfile.TemporaryDirectory() as tmp:
            store = CameraConfigStore(config_file=str(Path(tmp) / "cameras.json"))
            store.build_and_store_entry("c1", "Cam1", "rtsp://192.0.2.1/s", cam_type="rtsp")
            ok, needs_restart, cfg = store.update_entry("c1", cam_type="synthetic")
            self.assertTrue(ok and needs_restart)
            assert cfg is not None
            self.assertEqual((cfg["type"], cfg["source"], cfg["detector"]), ("synthetic", "synthetic", "mock"))
        pool = SimpleNamespace(camera_configs={"c1": {"id": "c1", "enabled": True}}, streams={}, autostart=True, _config_store=None)
        code, body = build_update_response(pool, "c1", True)
        self.assertEqual(code, 502)
        self.assertTrue(body["degraded"])

    def test_diagnostic_bridge_attachment_8mib_cap(self) -> None:
        self.assertEqual(_max_body_read("POST", "/observations/OBS-001/attachment"), MAX_SCREENSHOT_BODY_READ)
        self.assertEqual(_max_body_read("POST", "/observations/OBS-001/screenshot"), MAX_SCREENSHOT_BODY_READ)
        self.assertNotEqual(_max_body_read("GET", "/observations/OBS-001/attachment"), MAX_SCREENSHOT_BODY_READ)


class TestSession10FrontendVM(unittest.TestCase):
    """Node VM tests for LiveStallGuard, active-camera rebind, synthetic form UX, and #rtsp:// prefix."""

    def test_live_stall_guard_clears_tracks_fps_and_shows_stalled_badge(self) -> None:
        src = (REPO_ROOT / "dashboard/static/js/live_stall_guard.js").read_text(encoding="utf-8")
        script = f"""
        const vm = require('vm');
        let now = 1000, cleared = 0, syncs = 0;
        const els = {{}};
        const mkEl = (id) => els[id] || (els[id] = {{
          id, textContent: '', hidden: true, title: '', dataset: {{}}, style: {{}},
          classList: {{ s: new Set(), add(c){{this.s.add(c);}}, remove(c){{this.s.delete(c);}}, contains(c){{return this.s.has(c);}} }},
          setAttribute(){{}}, insertBefore(child){{ els[child.id] = child; }}, getContext(){{ return {{ clearRect(){{ cleared++; }} }}; }},
        }});
        mkEl('header-fps-val').textContent = '18.0';
        mkEl('drawer-fps-val').textContent = '18.0';
        mkEl('interactive-canvas');
        const pill = mkEl('rec-status-pill'); pill.parentElement = mkEl('rec-cluster');
        const ctx = {{
          window: {{ latestTelemetry: {{ camera_id: 'c1', fps: 18, active_tracks: [{{ id: 1 }}] }} }},
          document: {{ getElementById: (id) => els[id] || null, createElement: (t) => mkEl('rec-stall-badge') }},
          performance: {{ now: () => now }},
          setInterval: () => 1, clearInterval: () => {{}},
        }};
        ctx.window.document = ctx.document;
        vm.createContext(ctx);
        vm.runInContext({json.dumps(src)}, ctx);
        const state = {{ tracks: [{{ id: 1 }}] }};
        ctx.window.LiveStallGuard.onTelemetry({{ camera_id: 'c1', status: 'online', active_tracks: [{{ id: 1 }}], recording: {{ is_recording: true, stalled: true, stall_duration_s: 4.2 }} }}, {{ state, syncCanvas: () => syncs++ }});
        const badgeShown = !els['rec-stall-badge'].hidden && els['rec-stall-badge'].textContent.includes('STALLED');
        now = 7000;
        ctx.window.LiveStallGuard._tickWatchdog();
        console.log(JSON.stringify({{ badgeShown, tracks: state.tracks.length, fps: els['header-fps-val'].textContent, cleared, syncs, winFps: ctx.window.latestTelemetry.fps }}));
        """
        out = _run_node_stdin(script)
        self.assertTrue(out["badgeShown"])
        self.assertEqual(out["tracks"], 0)
        self.assertEqual(out["fps"], "0.0")
        self.assertEqual(out["winFps"], 0)
        self.assertGreater(out["cleared"], 0)

    def test_synthetic_form_and_discovery_prefix_guards(self) -> None:
        fh_src = (REPO_ROOT / "dashboard/static/js/camera_form_helpers.js").read_text(encoding="utf-8")
        disc_src = (REPO_ROOT / "dashboard/static/js/camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
        const vm = require('vm');
        const els = {{}};
        const mk = (id, val='') => els[id] || (els[id] = {{
          id, value: val, required: true, hidden: false, style: {{}}, dataset: {{}},
          _parent: {{ hidden: false, style: {{}} }},
          closest() {{ return this._parent; }},
          addEventListener(ev, fn) {{ this['_on_' + ev] = fn; }},
        }});
        ['cam-type-select','cam-source-input','cam-detector-select','cam-preset-select','cam-ip-input','cam-user-input','cam-channel-input','cam-port-input','cam-pass-input','cam-stream-select'].forEach(id => mk(id));
        els['cam-type-select'].value = 'rtsp';
        els['cam-ip-input'].value = '192.0.2.55';
        els['cam-source-input'].value = 'rtsp://192.0.2.55/live';
        const ctx = {{ window: {{}}, document: {{ readyState: 'complete', getElementById: (id) => els[id] || null, addEventListener: () => {{}} }} }};
        ctx.window.document = ctx.document;
        vm.createContext(ctx);
        vm.runInContext({json.dumps(fh_src)}, ctx);
        vm.runInContext({json.dumps(disc_src)}, ctx);
        ctx.window.CameraFormHelpers.syncCameraTypeFields('synthetic');
        els['cam-type-select'].value = 'synthetic';
        const afterSynthSrc = els['cam-source-input'].value;
        const afterSynthDet = els['cam-detector-select'].value;
        const afterSynthReq = els['cam-source-input'].required;
        const afterSynthHidden = els['cam-source-input']._parent.hidden;
        ctx.window.CameraDiscovery.updatePresetUrl();
        const presetKeptSynth = els['cam-source-input'].value === 'synthetic';
        ctx.window.CameraFormHelpers.syncCameraTypeFields('rtsp');
        console.log(JSON.stringify({{ afterSynthSrc, afterSynthDet, afterSynthReq, afterSynthHidden, presetKeptSynth, restoredReq: els['cam-source-input'].required, restoredHidden: els['cam-source-input']._parent.hidden, hasPrefixGuard: {json.dumps(disc_src)}.includes('/^\\\\d+$/.test') }}));
        """
        out = _run_node_stdin(script)
        self.assertEqual((out["afterSynthSrc"], out["afterSynthDet"]), ("synthetic", "mock"))
        self.assertFalse(out["afterSynthReq"])
        self.assertTrue(out["afterSynthHidden"])
        self.assertTrue(out["presetKeptSynth"])
        self.assertTrue(out["restoredReq"])
        self.assertFalse(out["restoredHidden"])
        self.assertTrue(out["hasPrefixGuard"])

    def test_camera_grid_passes_force_rebind_and_app_supports_it(self) -> None:
        grid_src = (REPO_ROOT / "dashboard/static/js/camera_grid.js").read_text(encoding="utf-8")
        app_src = (REPO_ROOT / "dashboard/static/app.js").read_text(encoding="utf-8")
        overlays_src = (REPO_ROOT / "dashboard/static/js/studio_overlays.js").read_text(encoding="utf-8")
        self.assertIn("window.App.switchCamera(cam.id, { force: true })", grid_src)
        self.assertIn("function switchCamera(camId, opts)", app_src)
        self.assertIn("camera-rebound", app_src)
        self.assertIn("camera-rebound", overlays_src)
        self.assertIn("cameras-updated", overlays_src)


if __name__ == "__main__":
    unittest.main()
