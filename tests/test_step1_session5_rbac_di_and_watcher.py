"""Session 5 Step 1 / Milestone 2: RBAC hardening, router DI parity, async camera routes & HardwareWatcher."""

import logging
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dashboard.dependencies import get_camera_pool, get_db, get_scenario_mgr
from dashboard.routers import cameras as cameras_router_mod
from dashboard.routers import camera_diagnostics as diag_router_mod
from dashboard.routers import dvr as dvr_router_mod
from dashboard.routers import streaming as streaming_router_mod
from dashboard.routers import video_jobs as video_jobs_router_mod
from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
from dashboard.services.auth_middleware import RbacAuthMiddleware
from dashboard.services.auth_service import Role, sign_hub_token
from dashboard.services.camera_diagnostics import CameraHealthManager, _find_active_pool_snapshot
from dashboard.services.diagnostic_bridge import DiagnosticTraceMiddleware
from dashboard.services.dvr_service import DvrService
from dashboard.services.hardware_watcher import HardwareWatcher

HUB_SECRET = "unit-hub-shared-secret"


class _AuthEnvMixin:
    """Enforce-mode RBAC with an isolated admin settings file."""

    def _setup_auth(self, require_login: bool = False) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        svc = AdminConfigService(settings_path=Path(tmp.name) / "app_settings.yaml", dvr_service=DvrService())
        if require_login:
            svc.update_settings({"auth": {"require_login_for_view": True}})
        set_admin_config_service(svc)
        self.addCleanup(set_admin_config_service, None)
        env = patch.dict(os.environ, {"IT_AUTH_MODE": "enforce", "TRACKER_SHARED_SECRET": HUB_SECRET})
        env.start()
        self.addCleanup(env.stop)
        self.admin = {"X-Hub-Auth": sign_hub_token("adm@corp", Role.ADMIN, HUB_SECRET)}
        self.viewer = {"X-Hub-Auth": sign_hub_token("view@corp", Role.VIEW, HUB_SECRET)}


class TestNonApiRbac(_AuthEnvMixin, unittest.TestCase):
    PATHS = ["/stream/cam1", "/videos/a.mp4", "/cameras", "/entities", "/events", "/sightings",
             "/analytics/x", "/zones", "/status", "/crops/a.jpg"]

    def _client(self) -> TestClient:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        for path in self.PATHS + ["/api/system/debug/summary", "/api/cameras/diagnostics/traces/recent"]:
            app.add_api_route(path, lambda: {"ok": True}, methods=["GET"])
        return TestClient(app)

    def test_non_api_view_routes_require_login_when_enabled(self) -> None:
        self._setup_auth(require_login=True)
        client = self._client()
        for path in self.PATHS:
            self.assertEqual(client.get(path).status_code, 401, path)
            self.assertEqual(client.get(path, headers=self.viewer).status_code, 200, path)

    def test_non_api_view_routes_open_when_login_not_required(self) -> None:
        self._setup_auth(require_login=False)
        client = self._client()
        for path in self.PATHS:
            self.assertEqual(client.get(path).status_code, 200, path)

    def test_debug_summary_and_traces_are_admin_only(self) -> None:
        self._setup_auth()
        client = self._client()
        for path in ("/api/system/debug/summary", "/api/cameras/diagnostics/traces/recent"):
            self.assertEqual(client.get(path, headers=self.viewer).status_code, 403, path)
            self.assertEqual(client.get(path).status_code, 403, path)
            self.assertEqual(client.get(path, headers=self.admin).status_code, 200, path)


class TestWebSocketRbac(_AuthEnvMixin, unittest.TestCase):
    def _client(self):
        mgr = MagicMock()
        mgr.toggle_heatmap.return_value = True
        app = FastAPI()
        app.include_router(streaming_router_mod.router)
        # Isolate from process-global shutdown state leaked by other test modules (event bound to a
        # foreign/closed loop made the handler exit without a reply and hung receive_json()).
        import asyncio

        for patcher in (
            patch.object(streaming_router_mod, "get_active_stream_manager", return_value=mgr),
            patch.object(streaming_router_mod, "get_shutdown_event", side_effect=lambda: asyncio.Event()),
            patch.object(streaming_router_mod, "is_shutting_down", return_value=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        return TestClient(app), mgr

    def test_view_role_cannot_toggle_heatmap(self) -> None:
        self._setup_auth()
        client, mgr = self._client()
        with client.websocket_connect("/ws/cam1", headers=self.viewer) as ws:
            ws.send_json({"action": "toggle_heatmap"})
            msg = ws.receive_json()
            self.assertEqual(msg["type"], "error")
            ws.send_json({"action": "ping"})
            self.assertEqual(ws.receive_json()["type"], "pong")
        mgr.toggle_heatmap.assert_not_called()

    def test_admin_role_can_toggle_heatmap(self) -> None:
        self._setup_auth()
        client, mgr = self._client()
        with client.websocket_connect("/ws/cam1", headers=self.admin) as ws:
            ws.send_json({"action": "toggle_heatmap"})
            self.assertEqual(ws.receive_json(), {"type": "heatmap_state", "enabled": True})
        mgr.toggle_heatmap.assert_called_once()

    def test_unauthenticated_ws_rejected_when_login_required(self) -> None:
        self._setup_auth(require_login=True)
        client, _ = self._client()
        with self.assertRaises(WebSocketDisconnect):
            with client.websocket_connect("/ws/cam1") as ws:
                ws.receive_json()


class TestRouterDependencyOverrides(unittest.TestCase):
    def test_dvr_routes_use_injected_pool_and_service(self) -> None:
        app = FastAPI()
        app.include_router(dvr_router_mod.router)
        pool = MagicMock()
        pool.get_stream.return_value = MagicMock(video_source=MagicMock(is_seekable=False))
        app.dependency_overrides[get_camera_pool] = lambda: pool
        app.dependency_overrides[dvr_router_mod._resolve_dvr_service] = lambda: DvrService()
        client = TestClient(app)
        self.assertEqual(client.post("/api/cameras/c1/seek", json={"offset_sec": 1}).status_code, 400)
        pool.get_stream.assert_called_once_with("c1")
        self.assertEqual(client.get("/api/dvr/sessions").json(), {"sessions": []})

    def test_video_jobs_reevaluate_uses_injected_deps(self) -> None:
        app = FastAPI()
        app.include_router(video_jobs_router_mod.router)
        db, scen, pool = object(), object(), object()
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_scenario_mgr] = lambda: scen
        app.dependency_overrides[get_camera_pool] = lambda: pool
        with patch.object(video_jobs_router_mod, "reevaluate_video_run_scenarios", return_value={"ok": 1}) as fn:
            resp = TestClient(app).post("/api/videos/re-evaluate-scenarios", json={"video_filename": "v.mp4"})
        self.assertEqual(resp.status_code, 200)
        args, kwargs = fn.call_args
        self.assertIs(args[0], db)
        self.assertIs(kwargs["scenario_mgr"], scen)
        self.assertIs(kwargs["pool"], pool)


class _FakePool:
    def __init__(self, update_ok: bool = True) -> None:
        self.camera_configs: dict = {"c1": {"id": "c1"}}
        self.update_ok = update_ok
        self.threads: dict[str, str] = {}

    def _note(self, op: str) -> None:
        self.threads[op] = threading.current_thread().name

    def add_camera(self, **kw) -> None:
        self._note("add")
        self.camera_configs[kw["camera_id"]] = {"id": kw["camera_id"]}

    def update_camera(self, **kw) -> bool:
        self._note("update")
        return self.update_ok

    def remove_camera(self, camera_id: str) -> None:
        self._note("remove")
        self.camera_configs.pop(camera_id, None)

    def toggle_camera(self, camera_id: str, enabled=None) -> bool:
        self._note("toggle")
        return bool(enabled)

    def get_active_usb_indices(self) -> set:
        return set()


class TestAsyncCameraRoutes(unittest.TestCase):
    def _client(self, pool: _FakePool) -> TestClient:
        app = FastAPI()
        app.include_router(cameras_router_mod.router)
        app.dependency_overrides[get_camera_pool] = lambda: pool
        return TestClient(app)

    def test_mutations_run_off_the_event_loop_thread(self) -> None:
        pool = _FakePool()
        client = self._client(pool)
        client.post("/api/cameras", json={"id": "c2", "name": "Two", "source": "synthetic"})
        client.post("/api/cameras/c1/toggle?enabled=true")
        client.delete("/api/cameras/c2")
        client.put("/api/cameras/c1", json={"name": "x"})
        self.assertEqual(set(pool.threads), {"add", "toggle", "remove", "update"})
        for op, name in pool.threads.items():
            self.assertTrue(name.startswith("asyncio"), f"{op} ran on {name}")

    def test_failed_restart_returns_explicit_degraded_status(self) -> None:
        client = self._client(_FakePool(update_ok=False))
        resp = client.put("/api/cameras/c1", json={"name": "x"})
        self.assertEqual(resp.status_code, 502)
        body = resp.json()
        self.assertEqual(body["status"], "failed")
        self.assertTrue(body["degraded"])

    def test_successful_update_stays_200(self) -> None:
        resp = self._client(_FakePool()).put("/api/cameras/c1", json={"name": "x"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "success")


class TestDiagnosticsAndResolver(unittest.TestCase):
    def test_run_channel_probe_reuses_active_indices(self) -> None:
        seen: dict = {}

        def fake_resolve(source, **kwargs):
            seen.update(kwargs)
            return 1, {"status": "ok"}

        with patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", side_effect=fake_resolve), \
                patch.object(diag_router_mod.CameraDeviceHandler, "probe_device", return_value={"valid": True}):
            result = diag_router_mod._run_channel_probe("real", None, {0})
        self.assertEqual(seen["active_indices"], {0})
        self.assertTrue(result["operational"])

    def test_active_snapshot_reads_source_resolution(self) -> None:
        stream = MagicMock(is_running=True)
        stream.get_latest_frame_jpeg.return_value = b"jpeg"
        stream.get_latest_telemetry.return_value = {"source_resolution": "1280x720", "fps": 24}
        stream._resolved_source = None
        pool = MagicMock()
        pool.camera_configs = {"c1": {"source": "0"}}
        with patch("dashboard.services.camera_pool_queries.snapshot_pool_streams", return_value={"c1": stream}):
            snap = _find_active_pool_snapshot(pool, 0, requested_source="0")
        self.assertEqual((snap["width"], snap["height"]), (1280, 720))

    def test_no_physical_camera_logs_warning_not_error(self) -> None:
        from intelligent_tracker.camera_device import CameraDeviceHandler
        from intelligent_tracker.camera_resolver import CameraPathResolver

        with patch.object(CameraDeviceHandler, "get_device_infos", return_value=[]), \
                patch.object(CameraDeviceHandler, "find_first_working_camera", return_value=None), \
                self.assertLogs("intelligent_tracker.camera_resolver", level="WARNING") as cm:
            _, meta = CameraPathResolver.resolve_camera_source("real")
        self.assertEqual(meta["error_code"], "NO_PHYSICAL_CAMERA_AVAILABLE")
        self.assertTrue(all(r.levelno == logging.WARNING for r in cm.records))

    def test_numeric_virtual_index_logs_warning(self) -> None:
        from intelligent_tracker.camera_device import CameraDeviceHandler
        from intelligent_tracker.camera_resolver import CameraPathResolver

        infos = [{"index": 0, "name": "OBS Virtual Camera", "device_path": "", "is_virtual": True}]
        with patch.object(CameraDeviceHandler, "get_device_infos", return_value=infos), \
                self.assertLogs("intelligent_tracker.camera_resolver", level="WARNING") as cm:
            idx, meta = CameraPathResolver.resolve_camera_source("0")
        self.assertEqual(idx, 0)
        self.assertTrue(meta["is_virtual"])
        self.assertTrue(any("virtual" in r.getMessage().lower() for r in cm.records))

    def test_handled_503_not_captured_but_500_is(self) -> None:
        import asyncio

        async def run(status: int) -> int:
            async def app(scope, receive, send):
                await send({"type": "http.response.start", "status": status, "headers": []})
                await send({"type": "http.response.body", "body": b""})

            async def noop_send(_m):
                return None

            async def noop_receive():
                return {"type": "http.request"}

            scope = {"type": "http", "method": "GET", "path": "/stream/x", "headers": [], "query_string": b""}
            with patch("dashboard.services.diagnostic_bridge.capture_runtime_exception") as cap:
                await DiagnosticTraceMiddleware(app)(scope, noop_receive, noop_send)
            return cap.call_count

        self.assertEqual(asyncio.run(run(503)), 0)
        self.assertEqual(asyncio.run(run(500)), 1)


class TestHardwareWatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = MagicMock()
        self.pool._lock = threading.RLock()
        self.pool.camera_configs = {"c1": {"enabled": True}, "c2": {"enabled": False}}
        self.addCleanup(CameraHealthManager().set_online, "c1")
        self.addCleanup(CameraHealthManager().set_online, "c2")
        self.devices = [{"name": "Cam A", "device_path": "pathA"}]
        self.retry = MagicMock()
        self.watcher = HardwareWatcher(
            self.pool, poll_s=0.05, device_provider=lambda: list(self.devices), retry_fn=self.retry
        )

    def test_attach_triggers_retry_only_for_failing_enabled_cameras(self) -> None:
        CameraHealthManager().set_error("c1", "none", error_code="NO_PHYSICAL_CAMERA_AVAILABLE")
        CameraHealthManager().set_error("c2", "none", error_code="NO_PHYSICAL_CAMERA_AVAILABLE")
        self.assertEqual(self.watcher.tick(), [])  # baseline
        self.assertEqual(self.watcher.tick(), [])  # no change
        self.devices.append({"name": "Cam B", "device_path": "pathB"})
        self.assertEqual(self.watcher.tick(), ["c1"])
        self.retry.assert_called_once_with(self.pool, "c1")

    def test_idle_when_no_camera_is_hardware_unavailable(self) -> None:
        CameraHealthManager().set_online("c1")
        provider = MagicMock(return_value=[])
        watcher = HardwareWatcher(self.pool, poll_s=0.05, device_provider=provider, retry_fn=self.retry)
        self.assertEqual(watcher.tick(), [])
        provider.assert_not_called()

    def test_retry_runs_outside_pool_lock_and_thread_stops_cleanly(self) -> None:
        CameraHealthManager().set_error("c1", "locked", error_code="DEVICE_LOCKED")
        held: list[bool] = []

        def retry(pool, cam_id):
            acquired = pool._lock.acquire(blocking=False)
            held.append(acquired)
            if acquired:
                pool._lock.release()

        self.watcher._retry_fn = retry
        self.watcher.tick()
        self.devices.append({"name": "Cam C", "device_path": "pathC"})
        self.watcher.tick()
        self.assertEqual(held, [True])
        self.watcher.start()
        self.watcher.stop(timeout=2.0)
        self.assertIsNone(self.watcher._thread)


if __name__ == "__main__":
    unittest.main()
