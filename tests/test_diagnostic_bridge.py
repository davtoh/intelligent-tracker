#!/usr/bin/env python3
"""Tests for diagnostic bridge restoration: 5xx capture, ERROR+ logs, WS errors, and test isolation."""

import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dashboard.app import create_app
from dashboard.services import diagnostic_bridge
from dashboard.services.diagnostic_bridge import (
    DiagnosticTraceMiddleware,
    _is_active_test_runner,
    capture_runtime_exception,
    get_current_recording_id,
    init_diagnostic_tracer,
)
from dashboard.services.diagnostic_log_handler import (
    DiagnosticLogHandler,
    install_diagnostic_log_handler,
    remove_diagnostic_log_handler,
)

_HAS_TRACE_RECORDER = diagnostic_bridge._recorder_mod is not None
_SKIP_NO_RECORDER = "system-diagnostics trace_recorder engine not installed"


class TestDiagnosticBridgeRestoration(unittest.TestCase):
    """Verify HTTP 5xx, ERROR+ log correlation, WebSocket errors, and live vs test isolation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workspace = Path(self._tmp.name) / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)

    def _build_app(self) -> FastAPI:
        app = FastAPI()
        app.add_middleware(DiagnosticTraceMiddleware, workspace_root=self.workspace)

        @app.get("/ok")
        def _ok() -> dict[str, bool]:
            return {"ok": True}

        @app.get("/client-err")
        def _client_err() -> None:
            raise HTTPException(status_code=404, detail="not found")

        @app.get("/handled-503")
        def _handled_503() -> None:
            raise HTTPException(status_code=503, detail="upstream unavailable")

        @app.get("/json-500")
        def _json_500() -> JSONResponse:
            return JSONResponse({"error": "internal"}, status_code=500)

        @app.get("/unhandled-500")
        def _unhandled_500() -> None:
            raise RuntimeError("unhandled route crash")

        @app.get("/log-error")
        def _log_error() -> dict[str, str | None]:
            logging.getLogger("dashboard.test_route").error("handled failure during request")
            return {"recording_id": get_current_recording_id()}

        @app.websocket("/ws/crash")
        async def _ws_crash(ws: WebSocket) -> None:
            await ws.accept()
            raise RuntimeError("ws frame handler exploded")

        @app.websocket("/ws/clean-close")
        async def _ws_clean_close(ws: WebSocket) -> None:
            await ws.accept()
            raise WebSocketDisconnect(code=1000)

        return app

    def _read_trace_events(self) -> list[dict]:
        traces_dir = self.workspace / ".diagnostics" / "traces"
        if not traces_dir.is_dir():
            return []
        events: list[dict] = []
        for path in sorted(traces_dir.glob("trace_*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        return events

    def _read_catalog(self) -> dict:
        cat_path = self.workspace / ".diagnostics" / "trace_catalog.json"
        if not cat_path.is_file():
            return {}
        return json.loads(cat_path.read_text(encoding="utf-8"))

    @unittest.skipUnless(_HAS_TRACE_RECORDER, _SKIP_NO_RECORDER)
    def test_handled_and_unhandled_5xx_emit_correlated_traces(self) -> None:
        client = TestClient(self._build_app(), raise_server_exceptions=False, client=("127.0.0.1", 50000))
        env = {"IT_DEBUG_MODE": "0", "FRONTIER_DEBUG_OBSERVATIONS": "1"}
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(client.get("/ok").status_code, 200)
            self.assertEqual(client.get("/client-err").status_code, 404)
            r503 = client.get("/handled-503", headers={"X-Debug-Recording-Id": "rec-503-test"})
            r500 = client.get("/json-500", headers={"X-Debug-Recording-Id": "rec-500-json"})
            rcrash = client.get("/unhandled-500", headers={"X-Debug-Recording-Id": "rec-500-crash"})

        self.assertEqual(r503.status_code, 503)
        self.assertEqual(r500.status_code, 500)
        self.assertEqual(rcrash.status_code, 500)

        events = self._read_trace_events()
        self.assertEqual(len(events), 3)
        by_path = {ev["context"]["http_path"]: ev for ev in events}
        self.assertEqual(by_path["/handled-503"]["context"]["http_status"], 503)
        self.assertTrue(by_path["/handled-503"]["context"]["handled_5xx"])
        self.assertEqual(by_path["/handled-503"]["context"]["recording_id"], "rec-503-test")
        self.assertEqual(by_path["/json-500"]["context"]["http_status"], 500)
        self.assertEqual(by_path["/json-500"]["context"]["recording_id"], "rec-500-json")
        self.assertEqual(by_path["/unhandled-500"]["context"]["recording_id"], "rec-500-crash")

        catalog = self._read_catalog()
        self.assertGreaterEqual(catalog["summary"]["total_events"], 3)

    @unittest.skipUnless(_HAS_TRACE_RECORDER, _SKIP_NO_RECORDER)
    def test_error_log_handler_correlates_recording_id_without_double_logging(self) -> None:
        handler = install_diagnostic_log_handler(workspace_root=self.workspace, cooldown_s=0.0)
        self.addCleanup(remove_diagnostic_log_handler, handler)

        client = TestClient(self._build_app(), raise_server_exceptions=False, client=("127.0.0.1", 50000))
        with patch.dict(os.environ, {"IT_DEBUG_MODE": "0"}, clear=False):
            resp = client.get("/log-error", headers={"X-Debug-Recording-Id": "rec-log-42"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["recording_id"], "rec-log-42")

        events = self._read_trace_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["context"]["logger"], "dashboard.test_route")
        self.assertEqual(events[0]["context"]["recording_id"], "rec-log-42")
        self.assertIsNone(get_current_recording_id())

        # Bridge self-logger and _diagnostic_traced records must not double-log
        bridge_handler = DiagnosticLogHandler(workspace_root=self.workspace, cooldown_s=0.0)
        with patch("dashboard.services.diagnostic_log_handler.capture_runtime_exception") as mock_cap:
            rec_self = logging.LogRecord("intelligent_tracker.diagnostic_bridge", logging.ERROR, __file__, 1, "dup", (), None)
            rec_marked = logging.LogRecord("dashboard.x", logging.ERROR, __file__, 2, "marked", (), None)
            setattr(rec_marked, "_diagnostic_traced", True)
            bridge_handler.emit(rec_self)
            bridge_handler.emit(rec_marked)
            mock_cap.assert_not_called()

    @unittest.skipUnless(_HAS_TRACE_RECORDER, _SKIP_NO_RECORDER)
    def test_websocket_exception_captured_and_normal_disconnect_ignored(self) -> None:
        client = TestClient(self._build_app(), raise_server_exceptions=False, client=("127.0.0.1", 50000))
        with patch.dict(os.environ, {"IT_DEBUG_MODE": "0"}, clear=False):
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("/ws/clean-close"):
                    pass
            with self.assertRaises(RuntimeError):
                with client.websocket_connect("/ws/crash", headers={"X-Debug-Recording-Id": "rec-ws-99"}) as ws:
                    ws.receive_text()

        events = self._read_trace_events()
        self.assertEqual(len(events), 1)
        ctx = events[0]["context"]
        self.assertEqual(ctx["scope_type"], "websocket")
        self.assertEqual(ctx["ws_path"], "/ws/crash")
        self.assertEqual(ctx["recording_id"], "rec-ws-99")
        self.assertIn("ws frame handler exploded", events[0]["message"])

    @unittest.skipUnless(_HAS_TRACE_RECORDER, _SKIP_NO_RECORDER)
    def test_test_runner_isolation_vs_live_server_with_numpy_unittest_import(self) -> None:
        # Under this unittest runner without workspace_root, live catalog must NOT be touched
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DIAGNOSTICS_TRACE_IN_TESTS", None)
            os.environ.pop("IT_TRACE_TEST_MODE", None)
            self.assertTrue(_is_active_test_runner())
            self.assertFalse(init_diagnostic_tracer())
            res = capture_runtime_exception(RuntimeError("must not pollute live catalog"))
            self.assertEqual(res, {"skipped": True, "reason": "test_runner_active"})

        # Simulate live server (__main__ is dashboard.server) while 'unittest' IS in sys.modules
        fake_main = types.ModuleType("__main__")
        fake_main.__file__ = str(Path("dashboard") / "server.py")
        fake_main.__spec__ = types.SimpleNamespace(name="dashboard.server")  # type: ignore[assignment]
        with patch.dict(sys.modules, {"__main__": fake_main}, clear=False):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PYTEST_CURRENT_TEST", None)
                os.environ.pop("IT_TRACE_TEST_MODE", None)
                os.environ.pop("DIAGNOSTICS_TRACE_IN_TESTS", None)
                self.assertIn("unittest", sys.modules)
                self.assertFalse(_is_active_test_runner())
                # Verify trace_recorder uses our patched detector and tags live origin
                ev = diagnostic_bridge._recorder_mod.extract_trace_event(
                    RuntimeError, RuntimeError("live server failure"), None, workspace_root=self.workspace
                )
                self.assertEqual(ev["origin"], "live")

    def test_create_app_wires_diagnostic_middleware_and_observation_gate(self) -> None:
        with patch.dict(os.environ, {"FRONTIER_DEBUG_OBSERVATIONS": "1"}, clear=False):
            app_on = create_app()
            mw_classes = [m.cls for m in app_on.user_middleware]
            self.assertIn(DiagnosticTraceMiddleware, mw_classes)
            paths_on = [getattr(r, "path", "") for r in app_on.routes]
            if diagnostic_bridge._obs is not None:
                self.assertTrue(any(p.startswith("/api/diagnostics") for p in paths_on))

        with patch.dict(os.environ, {"FRONTIER_DEBUG_OBSERVATIONS": "0"}, clear=False):
            app_off = create_app()
            paths_off = [getattr(r, "path", "") for r in app_off.routes]
            self.assertFalse(any(p.startswith("/api/diagnostics") for p in paths_off))


if __name__ == "__main__":
    unittest.main()
