"""Step 4 Milestone 3 tests: CLI RBAC auth (Cookie/CSRF & Hub Bearer) and `--no-layers` parity (AUD-13)."""

import ast
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from fastapi.testclient import TestClient

from dashboard.app import create_app
from dashboard.dependencies import (
    bind_app_state,
    clear_app_state,
    get_camera_pool,
    get_lifecycle_manager,
    get_stream_manager,
)
from dashboard.services import admin_config_service as admin_cfg_mod
from dashboard.services import auth_service as auth_svc_mod
from dashboard.services.auth_service import Role, hash_password, sign_hub_token
from dashboard.services.dvr_service import DvrService
from intelligent_tracker.cli import ctl
from intelligent_tracker.database import TrackerDB

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_SECRET = "step4-cli-hub-secret-key"
ADMIN_PASS = "cli-admin-secret-pass"


class _FakeHttpResponse:
    """Context-manager HTTP response adapter preserving FastAPI TestClient headers."""

    def __init__(self, body_bytes: bytes, headers: object) -> None:
        self._body = body_bytes
        self.headers = headers

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class _StubStream:
    """Lightweight StreamManager stub capturing recording parameters."""

    def __init__(self, camera_id: str = "cam_01") -> None:
        self.camera_id = camera_id
        self.last_record_kwargs: dict[str, object] = {}

    def start_recording(self, **kwargs: object) -> dict[str, object]:
        self.last_record_kwargs = dict(kwargs)
        return {
            "camera_id": self.camera_id,
            "is_recording": True,
            "status": "recording",
            "annotated": bool(kwargs.get("annotated", True)),
            "record_layers": bool(kwargs.get("record_layers", True)),
            "frames_written": 0,
            "output_path": str(kwargs.get("filename") or "stub.mp4"),
        }

    def stop_recording(self) -> dict[str, object]:
        return {
            "camera_id": self.camera_id,
            "is_recording": False,
            "status": "stopped",
            "frames_written": 3,
            "output_path": "stub.mp4",
        }

    def get_recording_status(self) -> dict[str, object]:
        return {
            "camera_id": self.camera_id,
            "is_recording": False,
            "status": "idle",
            "frames_written": 0,
            "output_path": None,
        }


class _StubPool:
    """Minimal CameraPool stub supporting record and evict endpoints."""

    def __init__(self, stream: _StubStream) -> None:
        self._stream = stream
        self.camera_configs = {stream.camera_id: {"id": stream.camera_id}}

    def get_stream(self, camera_id: str | None = None) -> _StubStream | None:
        if camera_id in (None, self._stream.camera_id):
            return self._stream
        return None

    def get_all_streams(self) -> dict[str, _StubStream]:
        return {self._stream.camera_id: self._stream}

    def force_evict_stream(self, camera_id: str) -> dict[str, object]:
        return {"camera_id": camera_id, "new_state": "hibernating", "evicted_subscribers": 2}


class TestCliAuthAndNoLayersParity(unittest.TestCase):
    """End-to-end RBAC enforcement and `--no-layers` tests for `intelligent-tracker-ctl`."""

    def _configure_auth_env(self) -> None:
        """Install isolated RBAC environment variables and auth/config singletons."""
        self._cfg_svc = admin_cfg_mod.AdminConfigService(
            settings_path=Path(self._tmp.name) / "app_settings.yaml",
            dvr_service=DvrService(),
        )
        env = patch.dict(
            os.environ,
            {
                "IT_AUTH_MODE": "enforce",
                "TRACKER_ADMIN_PASSWORD_HASH": hash_password(ADMIN_PASS, iterations=10_000),
                "TRACKER_SHARED_SECRET": HUB_SECRET,
                "TRACKER_SESSION_SECRET": "step4-cli-session-secret",
                "IT_AUTH_TOKEN": "",
                "IT_AUTH_PASSWORD": "",
                "IT_AUTH_USERNAME": "",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)

        admin_cfg_mod.set_admin_config_service(self._cfg_svc)
        self.addCleanup(admin_cfg_mod.set_admin_config_service, None)
        orig_auth = auth_svc_mod._default_auth_service
        auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
        self.addCleanup(setattr, auth_svc_mod, "_default_auth_service", orig_auth)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._db = TrackerDB(db_path=os.path.join(self._tmp.name, "cli_auth.db"))
        self.addCleanup(self._db.close)
        self._db.add_entity("Alice", category="staff")
        self._configure_auth_env()

        self._stream = _StubStream("cam_01")
        self._pool = _StubPool(self._stream)
        self._lm = MagicMock()
        self._lm.evict_subscribers.return_value = {
            "success": True,
            "camera_id": "cam_01",
            "new_state": "hibernating",
            "evicted_subscribers": 2,
        }
        self._app = create_app()
        bind_app_state(self._app, db=self._db, camera_pool=self._pool)
        self.addCleanup(lambda: clear_app_state(self._app))
        self._app.dependency_overrides[get_camera_pool] = lambda: self._pool
        self._app.dependency_overrides[get_lifecycle_manager] = lambda: self._lm
        self._app.dependency_overrides[get_stream_manager] = lambda: None
        self.addCleanup(self._app.dependency_overrides.clear)
        self._client = TestClient(self._app)
        self._seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def _fake_urlopen(self, req, timeout: float = 8.0) -> _FakeHttpResponse:
        """Route urllib Request to FastAPI TestClient without leaking TestClient's cookie jar."""
        self._client.cookies.clear()
        path = req.full_url.split("http://dashboard.test", 1)[1]
        headers = {k.lower(): v for k, v in req.header_items()}
        self._seen_requests.append((req.get_method(), path, headers))
        resp = self._client.request(req.get_method(), path, content=req.data, headers=headers)
        if resp.status_code >= 400:
            raise urllib.error.HTTPError(
                req.full_url,
                resp.status_code,
                resp.reason_phrase or "Error",
                hdrs=resp.headers,
                fp=io.BytesIO(resp.content),
            )
        return _FakeHttpResponse(resp.content, resp.headers)

    def test_unauthenticated_mutations_fail_with_clear_403_hint(self) -> None:
        """Under IT_AUTH_MODE=enforce, unauthenticated CLI mutations exit 1 with auth hints."""
        with patch("urllib.request.urlopen", side_effect=self._fake_urlopen):
            evict_out = io.StringIO()
            with redirect_stdout(evict_out), self.assertRaises(SystemExit) as cm_evict:
                ctl.main(["--url", "http://dashboard.test", "evict", "cam_01"])
            self.assertEqual(cm_evict.exception.code, 1)
            self.assertIn("403", evict_out.getvalue())
            self.assertIn("--token", evict_out.getvalue())

            rec_err = io.StringIO()
            with redirect_stderr(rec_err), self.assertRaises(SystemExit) as cm_rec:
                ctl.main(["record", "start", "cam_01", "--url", "http://dashboard.test"])
            self.assertEqual(cm_rec.exception.code, 1)
            self.assertIn("403", rec_err.getvalue())
            self.assertIn("--password", rec_err.getvalue())

    def test_password_login_sets_session_cookie_and_csrf_for_mutations_and_no_layers(self) -> None:
        """`--password` performs lazy `/api/auth/login`, sends Cookie + X-CSRF-Token, and honors `--no-layers`."""
        with patch("urllib.request.urlopen", side_effect=self._fake_urlopen):
            evict_buf = io.StringIO()
            with redirect_stdout(evict_buf):
                ctl.main(["--url", "http://dashboard.test", "--password", ADMIN_PASS, "evict", "cam_01"])
            self.assertIn("[OK]", evict_buf.getvalue())
            self.assertEqual(self._seen_requests[0][1], "/api/auth/login")
            mut_headers = self._seen_requests[1][2]
            self.assertIn("it_session=", mut_headers.get("cookie", ""))
            self.assertIn("it_csrf=", mut_headers.get("cookie", ""))
            self.assertTrue(mut_headers.get("x-csrf-token"))

            rec_buf = io.StringIO()
            with redirect_stdout(rec_buf):
                ctl.main([
                    "record", "start", "cam_01",
                    "--no-layers",
                    "--password", ADMIN_PASS,
                    "--url", "http://dashboard.test",
                    "--json",
                ])
            started = json.loads(rec_buf.getvalue())
            self.assertTrue(started["is_recording"])
            self.assertFalse(self._stream.last_record_kwargs["record_layers"])

            rec_default = io.StringIO()
            with patch.dict(os.environ, {"IT_AUTH_PASSWORD": ADMIN_PASS}, clear=False):
                with redirect_stdout(rec_default):
                    ctl.main(["record", "start", "cam_01", "--url", "http://dashboard.test", "--json"])
            self.assertTrue(json.loads(rec_default.getvalue())["is_recording"])
            self.assertTrue(self._stream.last_record_kwargs["record_layers"])

    def test_bearer_hub_token_flag_and_env_across_ctl_and_ask(self) -> None:
        """`--token` / `IT_AUTH_TOKEN` forwards Bearer auth for ADMIN and blocks VIEW on ADMIN routes."""
        admin_token = sign_hub_token("cli-admin", Role.ADMIN, HUB_SECRET)
        view_token = sign_hub_token("cli-viewer", Role.VIEW, HUB_SECRET)

        with patch("urllib.request.urlopen", side_effect=self._fake_urlopen):
            evict_buf = io.StringIO()
            with redirect_stdout(evict_buf):
                ctl.main(["evict", "cam_01", "--url", "http://dashboard.test", "--token", admin_token])
            self.assertIn("[OK]", evict_buf.getvalue())
            self.assertEqual(self._seen_requests[-1][2].get("authorization"), f"Bearer {admin_token}")

            ask_buf = io.StringIO()
            with patch.dict(os.environ, {"IT_AUTH_TOKEN": admin_token}, clear=False):
                with redirect_stdout(ask_buf):
                    ctl.main(["ask", "Where", "was", "Alice?", "--url", "http://dashboard.test", "--json"])
            ask_data = json.loads(ask_buf.getvalue())
            self.assertIn("answer", ask_data)
            self.assertEqual(self._seen_requests[-1][2].get("authorization"), f"Bearer {admin_token}")

            denied_out = io.StringIO()
            with redirect_stdout(denied_out), self.assertRaises(SystemExit) as cm_view:
                ctl.main(["--url", "http://dashboard.test", "--token", view_token, "evict", "cam_01"])
            self.assertEqual(cm_view.exception.code, 1)
            self.assertIn("403", denied_out.getvalue())

    def test_http_client_has_zero_dashboard_imports(self) -> None:
        """Architectural contract: `intelligent_tracker/cli/http_client.py` must not import `dashboard`."""
        src = (REPO_ROOT / "intelligent_tracker" / "cli" / "http_client.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("dashboard"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(node.module.startswith("dashboard"))


if __name__ == "__main__":
    unittest.main()
