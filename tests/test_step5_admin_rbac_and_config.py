"""Milestone 2 tests: Centralized YAML Admin Config, RBAC, Hub HMAC & Server CLI guards."""

import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from typing import Any, cast
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.routers.admin_config import router as admin_config_router
from dashboard.routers.auth import router as auth_router
import dashboard.server as server_mod
from dashboard.services.admin_config_service import (
    AdminConfigService,
    set_admin_config_service,
)
from dashboard.services.auth_middleware import RbacAuthMiddleware
from dashboard.services.auth_service import (
    CSRF_COOKIE_NAME,
    Role,
    SESSION_COOKIE_NAME,
    hash_password,
    resolve_auth_mode,
    sign_hub_token,
    verify_hub_token,
    verify_password,
)
from dashboard.services.dvr_service import DvrService


def _build_isolated_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RbacAuthMiddleware)
    app.include_router(auth_router)
    app.include_router(admin_config_router)

    @app.get("/api/backup/export")
    async def _mock_backup_export():
        return {"status": "exported"}

    @app.get("/api/cameras")
    async def _mock_cameras():
        return {"cameras": []}

    @app.post("/api/cameras")
    async def _mock_add_camera():
        return {"status": "created"}

    return app


class TestAdminRbacAndConfig(unittest.TestCase):
    """Verify fail-closed RBAC, session/CSRF, Hub HMAC, YAML config CRUD, and wipe guards."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.settings_file = self.tmp_path / "app_settings.yaml"
        self.dvr_svc = DvrService()
        self.cfg_svc = AdminConfigService(settings_path=self.settings_file, dvr_service=self.dvr_svc)
        set_admin_config_service(self.cfg_svc)
        self.addCleanup(set_admin_config_service, None)

        self.pw_hash = hash_password("s3cret-Admin!", iterations=15_000)
        self.hub_secret = "hub-shared-secret-value"
        self.env_patch = patch.dict(
            os.environ,
            {
                "IT_AUTH_MODE": "enforce",
                "TRACKER_ADMIN_PASSWORD_HASH": self.pw_hash,
                "TRACKER_SESSION_SECRET": "unit-test-session-secret",
                "TRACKER_SHARED_SECRET": self.hub_secret,
                "TRACKER_CONFIG": "configs/default.yaml",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.app = _build_isolated_app()

    def test_pbkdf2_hash_and_fail_closed_auth_mode(self) -> None:
        self.assertTrue(verify_password("s3cret-Admin!", self.pw_hash))
        self.assertFalse(verify_password("wrong-password", self.pw_hash))
        self.assertFalse(verify_password("s3cret-Admin!", "plain$text"))
        with patch.dict(os.environ, {"IT_AUTH_MODE": "invalid_value"}, clear=False):
            self.assertEqual(resolve_auth_mode(), "enforce")
        with patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False):
            self.assertEqual(resolve_auth_mode(), "superuser")

    def test_enforce_mode_blocks_anonymous_view_mutations_and_admin_gets(self) -> None:
        client = TestClient(self.app)
        status_resp = client.get("/api/auth/status")
        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(status_resp.json()["role"], "VIEW")
        self.assertEqual(status_resp.json()["auth_mode"], "enforce")
        self.assertEqual(client.get("/api/cameras").status_code, 200)
        self.assertEqual(client.post("/api/cameras").status_code, 403)
        self.assertEqual(client.get("/api/admin/config").status_code, 403)
        self.assertEqual(client.get("/api/backup/export").status_code, 403)
        self.assertEqual(client.put("/api/admin/config", json={"dvr": {"max_storage_mb": 256}}).status_code, 403)

    def test_admin_login_cookie_and_double_submit_csrf_enforcement(self) -> None:
        client = TestClient(self.app)
        bad = client.post("/api/auth/login", json={"password": "nope"})
        self.assertEqual(bad.status_code, 401)

        ok = client.post("/api/auth/login", json={"password": "s3cret-Admin!", "username": "ops"})
        self.assertEqual(ok.status_code, 200)
        csrf_tok = ok.json()["csrf_token"]
        self.assertIn(SESSION_COOKIE_NAME, client.cookies)
        self.assertIn(CSRF_COOKIE_NAME, client.cookies)
        self.assertIn("httponly", ok.headers.get("set-cookie", "").lower())

        self.assertEqual(client.get("/api/admin/config").status_code, 200)
        self.assertEqual(client.get("/api/backup/export").status_code, 200)
        # Cookie-authenticated mutation without CSRF -> 403
        self.assertEqual(client.post("/api/cameras").status_code, 403)
        # Mismatched CSRF -> 403
        self.assertEqual(client.post("/api/cameras", headers={"X-CSRF-Token": "bad"}).status_code, 403)
        # Matching CSRF -> 200
        self.assertEqual(client.post("/api/cameras", headers={"X-CSRF-Token": csrf_tok}).status_code, 200)

        out = client.post("/api/auth/logout")
        self.assertEqual(out.status_code, 200)
        self.assertEqual(client.get("/api/auth/status").json()["role"], "VIEW")

    def test_enterprise_hub_hmac_tokens_roles_expiry_tamper_and_exchange(self) -> None:
        client = TestClient(self.app)
        admin_tok = sign_hub_token("hub-admin@corp", Role.ADMIN, self.hub_secret, ttl_s=120)
        view_tok = sign_hub_token("hub-viewer@corp", Role.VIEW, self.hub_secret, ttl_s=120)
        expired_tok = sign_hub_token("old@corp", Role.ADMIN, self.hub_secret, ttl_s=1, now=time.time() - 60)
        tampered_tok = admin_tok[:-2] + ("00" if not admin_tok.endswith("00") else "ff")

        self.assertIsNone(verify_hub_token(expired_tok, secret=self.hub_secret))
        self.assertIsNone(verify_hub_token(tampered_tok, secret=self.hub_secret))

        # Valid ADMIN Bearer token passes GET and PUT without CSRF
        r_cfg = client.get("/api/admin/config", headers={"Authorization": f"Bearer {admin_tok}"})
        self.assertEqual(r_cfg.status_code, 200)
        r_put = client.put(
            "/api/admin/config",
            headers={"X-Hub-Auth": admin_tok},
            json={"dvr": {"max_storage_mb": 256.0, "segment_seconds": 3}},
        )
        self.assertEqual(r_put.status_code, 200)

        # Valid VIEW token cannot mutate
        r_view_mut = client.post("/api/cameras", headers={"Authorization": f"Bearer {view_tok}"})
        self.assertEqual(r_view_mut.status_code, 403)

        # Expired & tampered tokens rejected with 401
        self.assertEqual(client.get("/api/cameras", headers={"Authorization": f"Bearer {expired_tok}"}).status_code, 401)
        self.assertEqual(client.get("/api/cameras", headers={"Authorization": f"Bearer {tampered_tok}"}).status_code, 401)

        # Exchange Hub token for session + CSRF cookie
        exch = client.post("/api/auth/hub-exchange", json={"token": admin_tok})
        self.assertEqual(exch.status_code, 200)
        self.assertEqual(exch.json()["role"], "ADMIN")
        self.assertEqual(client.get("/api/admin/config").status_code, 200)

    def test_yaml_config_crud_secret_masking_dvr_propagation_and_profile_switch(self) -> None:
        fake_cfg = SimpleNamespace(max_storage_mb=512.0, segment_seconds=2)
        fake_writer = SimpleNamespace(
            dvr_dir=self.tmp_path / "dvr_live",
            started_at=time.time(),
            config=fake_cfg,
            dvr_manifest=lambda: {"dvr_id": "cam1_abc", "active": True},
        )
        self.dvr_svc.register_session("cam1_abc", "cam1", "cam1.mp4", cast(Any, fake_writer))

        client = TestClient(self.app)
        admin_hdr = {"Authorization": f"Bearer {sign_hub_token('adm', Role.ADMIN, self.hub_secret)}"}

        # Reject secrets in YAML payload
        bad_sec = client.put("/api/admin/config", headers=admin_hdr, json={"enterprise_hub": {"shared_secret": "leak"}})
        self.assertEqual(bad_sec.status_code, 400)

        # Valid update persists YAML and propagates to live DVR writer
        upd = client.put(
            "/api/admin/config",
            headers=admin_hdr,
            json={"dvr": {"max_storage_mb": 128.0, "segment_seconds": 4}},
        )
        self.assertEqual(upd.status_code, 200)
        body = upd.json()
        self.assertEqual(body["dvr"]["max_storage_mb"], 128.0)
        self.assertEqual(body["propagated_dvr_sessions"], 1)
        self.assertEqual(fake_cfg.max_storage_mb, 128.0)
        self.assertEqual(fake_cfg.segment_seconds, 4)
        # Secrets masked as booleans, raw values never appear
        self.assertTrue(body["secret_status"]["admin_password_configured"])
        self.assertTrue(body["secret_status"]["shared_secret_configured"])
        self.assertNotIn(self.hub_secret, str(body))
        self.assertNotIn(self.pw_hash, str(body))

        # Profile switch
        sw = client.post("/api/admin/profile", headers=admin_hdr, json={"profile": "retail"})
        self.assertEqual(sw.status_code, 200)
        self.assertEqual(sw.json()["active_profile"], "retail")
        self.assertEqual(os.environ.get("TRACKER_CONFIG"), "configs/retail.yaml")

    def test_guarded_selective_wipe(self) -> None:
        (self.tmp_path / "data" / "reports").mkdir(parents=True)
        (self.tmp_path / "data" / "reports" / "dummy.json").write_text("{}", encoding="utf-8")
        (self.tmp_path / "data" / "videos" / ".dvr" / "s1").mkdir(parents=True)
        (self.tmp_path / "data" / "videos" / ".dvr" / "s1" / "init.mp4").write_bytes(b"ftyp")

        with self.assertRaises(ValueError):
            self.cfg_svc.wipe_custom_data(["reports"], "WRONG", base_dir=self.tmp_path)

        res = self.cfg_svc.wipe_custom_data(["reports", "dvr"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "ok")
        self.assertFalse((self.tmp_path / "data" / "reports" / "dummy.json").exists())
        self.assertFalse((self.tmp_path / "data" / "videos" / ".dvr").exists())


class TestServerCliAuthGuards(unittest.TestCase):
    """Verify --super-user loopback guard, --debug isolation, and --auth-mode enforce."""

    def test_default_enforce_and_loopback_superuser_guards(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IT_AUTH_MODE", None)
            args = server_mod.parse_args([])
            host, mode = server_mod.resolve_auth_mode_for_server(args, "0.0.0.0", debug_active=False)
            self.assertEqual((host, mode), ("0.0.0.0", "enforce"))

        # --super-user on non-loopback 0.0.0.0 is refused
        args_remote = server_mod.parse_args(["--super-user"])
        with self.assertRaises(SystemExit):
            server_mod.resolve_auth_mode_for_server(args_remote, "0.0.0.0", debug_active=False)

        # --super-user --local succeeds on loopback
        args_local = server_mod.parse_args(["--super-user", "--local"])
        self.assertEqual(
            server_mod.resolve_auth_mode_for_server(args_local, "127.0.0.1", debug_active=False),
            ("127.0.0.1", "superuser"),
        )

        # --super-user --allow-remote-superuser permits 0.0.0.0
        args_allow = server_mod.parse_args(["--super-user", "--allow-remote-superuser"])
        self.assertEqual(
            server_mod.resolve_auth_mode_for_server(args_allow, "0.0.0.0", debug_active=False),
            ("0.0.0.0", "superuser"),
        )

    def test_debug_isolated_loopback_superuser_and_enforce_override(self) -> None:
        args_dbg = server_mod.parse_args(["--debug"])
        self.assertEqual(
            server_mod.resolve_auth_mode_for_server(args_dbg, "0.0.0.0", debug_active=True),
            ("127.0.0.1", "superuser"),
        )

        args_dbg_enforce = server_mod.parse_args(["--debug", "--auth-mode", "enforce"])
        self.assertEqual(
            server_mod.resolve_auth_mode_for_server(args_dbg_enforce, "0.0.0.0", debug_active=True),
            ("127.0.0.1", "enforce"),
        )

        args_conflict = server_mod.parse_args(["--super-user", "--auth-mode", "enforce"])
        with self.assertRaises(SystemExit):
            server_mod.resolve_auth_mode_for_server(args_conflict, "127.0.0.1", debug_active=False)


if __name__ == "__main__":
    unittest.main()
