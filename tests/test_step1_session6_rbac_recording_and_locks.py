"""Milestone 1 (Session 6) tests: RBAC step-down, /ws/multiview auth, CFR DVR & lock-free I/O."""

import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
from starlette.websockets import WebSocketDisconnect

from dashboard.routers import auth as auth_router_mod
from dashboard.routers import multiview as multiview_router_mod
from dashboard.routers import processes as processes_router_mod
from dashboard.routers import video_jobs as video_jobs_router_mod
from dashboard.services import auth_service as auth_svc_mod
from dashboard.services.admin_config_service import AdminConfigService
from dashboard.services.async_inference_worker import AsyncInferenceWorker
from dashboard.services.auth_middleware import RbacAuthMiddleware
from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.camera_source_bootstrap import _record_probe_error
from dashboard.services.hardware_watcher import HardwareWatcher
from dashboard.services.stream_recording import StreamRecordingController
from intelligent_tracker.lifecycle import StreamLifecycleManager
from intelligent_tracker.video._dvr_ffmpeg_helpers import (
    compute_cfr_repeat_count,
    resolve_recording_fps,
)
from intelligent_tracker.video.capture_worker import CaptureWorkerMixin
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
from intelligent_tracker.video.lifecycle import CaptureLifecycleMixin


class TestSession6RbacAndMultiviewAuth(unittest.TestCase):
    """Verify superuser VIEW step-down, /ws/multiview auth, and router auth fallbacks."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_svc = auth_svc_mod._default_auth_service
        auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
        self.addCleanup(setattr, auth_svc_mod, "_default_auth_service", self._orig_svc)
        self._admin_cfg = AdminConfigService(
            settings_path=Path(self._tmp.name) / "app_settings.yaml"
        )

    def _build_auth_app(self) -> FastAPI:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        app.include_router(auth_router_mod.router)
        app.include_router(multiview_router_mod.router)
        return app

    def test_superuser_logout_sets_view_stepdown_and_login_clears_it(self) -> None:
        env = {"IT_AUTH_MODE": "superuser", "TRACKER_ADMIN_PASSWORD": "secret-password"}
        with patch.dict(os.environ, env, clear=False), \
             patch("dashboard.routers.auth.get_admin_config_service", return_value=self._admin_cfg), \
             patch("dashboard.services.auth_middleware.get_admin_config_service", return_value=self._admin_cfg):
            client = TestClient(self._build_auth_app())
            self.assertEqual(client.get("/api/auth/status").json()["role"], "ADMIN")
            out = client.post("/api/auth/logout")
            self.assertEqual(out.status_code, 200)
            self.assertIn(auth_svc_mod.VIEW_STEPDOWN_COOKIE_NAME, out.cookies)
            st_view = client.get("/api/auth/status").json()
            self.assertEqual(st_view["role"], "VIEW")
            self.assertEqual(st_view["auth_method"], "view_stepdown")
            login = client.post("/api/auth/login", json={"password": "secret-password", "username": "ops"})
            self.assertEqual(login.status_code, 200)
            st_admin = client.get("/api/auth/status").json()
            self.assertEqual(st_admin["role"], "ADMIN")

    def test_ws_multiview_enforces_require_login_for_view(self) -> None:
        self._admin_cfg.update_settings({"auth": {"require_login_for_view": True}})
        app = self._build_auth_app()
        with patch.dict(os.environ, {"IT_AUTH_MODE": "enforce"}, clear=False), \
             patch("dashboard.services.auth_middleware.get_admin_config_service", return_value=self._admin_cfg), \
             patch("dashboard.routers.multiview.authorize_websocket", return_value=(True, "ok")):
            client = TestClient(app)
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("/ws/multiview"):
                    pass

    def test_router_resolve_request_auth_does_not_escalate_to_admin(self) -> None:
        fake_req = MagicMock()
        fake_req.state = MagicMock(spec=[])
        fake_req.headers = {}
        fake_req.cookies = {}
        with patch.dict(os.environ, {"IT_AUTH_MODE": "enforce"}, clear=False):
            ctx_p = processes_router_mod._resolve_request_auth(fake_req)
            ctx_v = video_jobs_router_mod._resolve_request_auth(fake_req)
            self.assertEqual(ctx_p.role, auth_svc_mod.Role.VIEW)
            self.assertEqual(ctx_v.role, auth_svc_mod.Role.VIEW)

    def test_frontend_auth_view_guards_lock_mutating_controls_in_view_mode(self) -> None:
        js_dir = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "js"
        auth_src = (js_dir / "auth_session.js").read_text(encoding="utf-8")
        guard_src = (js_dir / "auth_view_guards.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const makeEl = (id) => ({{ id, disabled: false, title: '', dataset: {{}}, classList: {{ _s: new Set(), add(c){{this._s.add(c);}}, remove(c){{this._s.delete(c);}}, has(c){{return this._s.has(c);}} }} }});
const nodes = {{ '#btn-mode-draw-zone': makeEl('btn-mode-draw-zone'), '.btn-delete-entity': makeEl('del-1'), '.btn-confirm': makeEl('conf-1'), '#btn-save-camera': makeEl('save-cam') }};
const doc = {{ readyState: 'complete', body: {{ dataset: {{}} }}, cookie: '', getElementById: () => null, querySelector: (s) => nodes[s] || null, querySelectorAll: () => Object.values(nodes) }};
const ctx = {{ window: null, document: doc, fetch: async () => ({{ ok: true, json: async () => ({{ role: 'VIEW', auth_mode: 'superuser', authenticated: false }}) }}), setTimeout, clearTimeout }};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext({json.dumps(auth_src)}, ctx);
vm.runInContext({json.dumps(guard_src)}, ctx);
(async () => {{
  await ctx.AuthSession.refresh();
  const res = {{ isAdmin: ctx.AuthSession.isAdmin(), label: ctx.AuthSession.getRoleLabel(), locked: Object.values(nodes).every((n) => n.disabled && n.classList.has('rbac-readonly-locked')) }};
  console.log(JSON.stringify(res));
}})();
"""
        out = subprocess.check_output(["node", "-e", script], text=True, timeout=15).strip()
        data = json.loads(out)
        self.assertFalse(data["isAdmin"])
        self.assertEqual(data["label"], "VIEW")
        self.assertTrue(data["locked"])


class TestSession6CfrDvrAndLockFreeIO(unittest.TestCase):
    """Verify wall-clock CFR pacing and lock-free FFmpeg, _cap, and SQLite calls."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_cfr_repeat_count_matches_wall_clock_duration_within_10_pct(self) -> None:
        fps, elapsed_s, src_fps = 20.0, 4.0, 8.0
        total_written = 0
        t0 = 100.0
        steps = int(elapsed_s * src_fps)
        for idx in range(steps + 1):
            now_m = t0 + (idx / src_fps)
            rep = compute_cfr_repeat_count(
                fps=fps, frames_written=total_written, first_frame_mono=t0, now_mono=now_m,
            )
            total_written += rep
        playback_s = total_written / fps
        ratio = playback_s / elapsed_s
        self.assertGreaterEqual(ratio, 0.90)
        self.assertLessEqual(ratio, 1.10)

    def test_resolve_recording_fps_prefers_valid_measured_fps(self) -> None:
        src = MagicMock()
        src.measured_fps = 12.5
        src.source_fps = 30.0
        self.assertEqual(resolve_recording_fps(src, 20.0), 12.5)
        src2 = MagicMock()
        src2.measured_fps = 0.0
        src2.source_fps = 15.0
        self.assertEqual(resolve_recording_fps(src2, 20.0), 15.0)

    def test_dvr_write_runs_stdin_outside_lock(self) -> None:
        dvr_dir = Path(self._tmp.name) / "dvr"
        dvr_dir.mkdir(parents=True, exist_ok=True)
        cfg = DvrRingConfig(
            dvr_id="d1", dvr_dir=dvr_dir, output_path=Path(self._tmp.name) / "out.mp4",
            fps=10.0, resolution=(32, 24), ffmpeg_bin="ffmpeg",
        )
        lock_free_stdin: list[bool] = []
        with patch("intelligent_tracker.video.dvr_ring._open_dvr_backend"):
            writer = RollingDvrWriter(cfg)
        writer._is_open = True
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None

        def _stdin_write(data: bytes) -> int:
            acq = writer._lock.acquire(blocking=False)
            lock_free_stdin.append(acq)
            if acq:
                writer._lock.release()
            return len(data)

        fake_proc.stdin.write.side_effect = _stdin_write
        writer._proc = fake_proc
        frame = np.zeros((24, 32, 3), dtype=np.uint8)
        self.assertTrue(writer.write(frame))
        self.assertTrue(lock_free_stdin and all(lock_free_stdin))

    def test_controller_write_frame_runs_outside_lock(self) -> None:
        ctrl_lock_free: list[bool] = []

        class _ProbeWriter:
            is_open = True
            needs_finalize = False
            codec = "h264"

            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            def snapshot(self) -> dict[str, Any]:
                return {"frames_written": 1, "elapsed_s": 0.1, "size_bytes": 10}

            def write(self, _frame: Any) -> bool:
                acq = ctrl._lock.acquire(blocking=False)
                ctrl_lock_free.append(acq)
                if acq:
                    ctrl._lock.release()
                return True

            def release(self) -> None:
                self.is_open = False

        ctrl = StreamRecordingController("c1", output_dir=self._tmp.name, writer_factory=_ProbeWriter)
        ctrl.start(fps=10.0, resolution=(32, 24))
        self.assertTrue(ctrl.write_frame(np.zeros((24, 32, 3), dtype=np.uint8)))
        self.assertTrue(ctrl_lock_free and all(ctrl_lock_free))
        ctrl.stop()

    def test_capture_stop_and_lifecycle_run_blocking_ops_outside_lock(self) -> None:
        class _DummySrc(CaptureLifecycleMixin, CaptureWorkerMixin):
            def __init__(self) -> None:
                self._lock: Any = threading.RLock()
                self._stop_event = threading.Event()
                self._pause_event = threading.Event()
                self._ready_event = threading.Event()
                self._queue: queue.Queue[Any] = queue.Queue(maxsize=4)
                self._running = True
                self._is_connected = True
                self._thread = None
                self._cap = MagicMock()
                self.source = "rtsp://example/stream"
                self.auto_reconnect = True
                self.max_reconnect_attempts = 1
                self.reconnect_delay = 0.01
                self._reconnections = 0

        src = _DummySrc()
        keep, _ = src._handle_reconnection(reconnect_attempts=1)
        self.assertFalse(keep)
        self.assertFalse(src._running)
        self.assertIsNone(src._queue.get_nowait())

        src._running = True
        src._cap = MagicMock()
        released_unlocked: list[bool] = []

        def _fake_release(_cap: Any, settle_delay: float = 0.0) -> None:
            acq = src._lock.acquire(blocking=False)
            released_unlocked.append(acq)
            if acq:
                src._lock.release()

        with patch("intelligent_tracker.video.lifecycle.CameraDeviceHandler.safe_release", side_effect=_fake_release):
            src.stop()
        self.assertEqual(released_unlocked, [True])

    def test_stream_lifecycle_manager_runs_pause_and_sqlite_outside_lock(self) -> None:
        pool_mock = MagicMock()
        db_mock = MagicMock()
        mgr = StreamLifecycleManager(camera_pool=pool_mock, db=db_mock)
        pause_unlocked: list[bool] = []
        db_unlocked: list[bool] = []
        sm = MagicMock()
        sm.subscriber_count = 0
        sm._subscriber_lock = threading.Lock()
        sm._subscribers = set()
        sm._ws_subscribers = set()
        sm._subscriber_registry = None

        def _pause() -> None:
            acq = mgr._lock.acquire(blocking=False)
            pause_unlocked.append(acq)
            if acq:
                mgr._lock.release()

        def _rec_ev(**_kw: Any) -> None:
            acq = mgr._lock.acquire(blocking=False)
            db_unlocked.append(acq)
            if acq:
                mgr._lock.release()

        sm.video_source.pause.side_effect = _pause
        db_mock.record_lifecycle_event.side_effect = _rec_ev
        pool_mock._lock = threading.Lock()
        pool_mock.streams = {"c1": sm}
        mgr.evict_subscribers("c1")
        mgr.hibernate_all_idle()
        self.assertEqual(pause_unlocked, [True, True])
        self.assertEqual(db_unlocked, [True, True])


class TestSession6SchedulerTracesAndPersistence(unittest.TestCase):
    """Verify live mono_ts scheduler calls, probe timeout trace hygiene, and overlays persistence."""

    def test_async_inference_passes_live_monotonic_to_scheduler(self) -> None:
        sched = MagicMock()
        proc = MagicMock()
        proc.step.return_value = MagicMock(tracks=[], analytics={})
        worker = AsyncInferenceWorker(processor=proc, camera_id="c1", scheduler=sched)
        with patch("dashboard.services.async_inference_worker.time.monotonic", side_effect=[500.0, 500.2]):
            worker._execute_step(np.zeros((16, 16, 3), dtype=np.uint8), wall_ts=1700000000.0, mono_ts=100.0, seq=1)
        sched.record_inference_start.assert_called_once_with("c1", now=500.0)
        self.assertEqual(sched.record_inference_end.call_args.kwargs["now"], 500.2)

    def test_probe_timeout_skips_shutdown_trace_and_watcher_skips_wedged_guard(self) -> None:
        health = CameraHealthManager()
        health.set_error("c_wedged", "timeout", error_code="PROBE_TIMEOUT")
        with patch("dashboard.services.camera_source_bootstrap._is_shutting_down", return_value=True), \
             patch("dashboard.services.camera_source_bootstrap.capture_runtime_exception") as mock_cap:
            _record_probe_error("c_wedged", "Cam", "0", 0, {"error_code": "PROBE_TIMEOUT", "error": "cancelled during shutdown"})
            mock_cap.assert_not_called()

        pool = MagicMock()
        pool._lock = threading.Lock()
        pool.camera_configs = {"c_wedged": {"enabled": True}}
        retried: list[str] = []
        watcher = HardwareWatcher(
            pool,
            device_provider=lambda: [{"name": "USB", "device_path": "p1"}],
            retry_fn=lambda _p, cid: retried.append(cid),
            settle_delay_s=0.0,
        )
        watcher._baseline = frozenset()
        with patch("intelligent_tracker.camera_probe_guard._DEFAULT_GUARD.is_wedged", return_value=True):
            res = watcher.tick()
        self.assertEqual(res, [])
        self.assertEqual(retried, [])

    def test_camera_config_store_persists_overlays_and_hubs_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "cameras.json")
            store = CameraConfigStore(cfg_path, threading.Lock())
            store.build_and_store_entry(
                "c1", "Front", "synthetic", cam_type="synthetic",
                overlays={"bboxes": False, "zones": True}, hubs={"bev": {"x": 0.1}},
            )
            store.save_cameras()
            store2 = CameraConfigStore(cfg_path, threading.Lock())
            store2.load_cameras()
            self.assertEqual(store2.camera_configs["c1"]["overlays"], {"bboxes": False, "zones": True})
            self.assertEqual(store2.camera_configs["c1"]["hubs"], {"bev": {"x": 0.1}})


if __name__ == "__main__":
    unittest.main()
