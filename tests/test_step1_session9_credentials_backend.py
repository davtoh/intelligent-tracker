"""Isolated backend tests for URI redaction, CameraSecretStore, and API/log/trace sanitization."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import dashboard.dependencies as deps
from dashboard.app import app
from dashboard.camera_pool import CameraPool
from dashboard.dependencies import bind_app_state, clear_app_state
from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.camera_secret_store import CameraSecretStore, sanitize_camera_payload
from dashboard.services.camera_source_bootstrap import _construct_manager_safely, _record_probe_error
from dashboard.services.stream_pool_coordinator import _start_stream_if_ready
from dashboard.services.stream_worker import _diagnose_source_error
from dashboard.services.stream_worker_recovery import handle_worker_exception, publish_error_placeholders
from intelligent_tracker.camera_resolver import CameraPathResolver
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.discovery.connection import test_camera_connection
from intelligent_tracker.video.capture_helpers import mark_reconnect_exhausted
from intelligent_tracker.video.hibernation import StreamHibernationMixin
from intelligent_tracker.video.lifecycle import CaptureLifecycleMixin
from intelligent_tracker.video.source import VideoSource
from intelligent_tracker.video.uri_redaction import (
    MASKED_PASSWORD,
    expand_env_tokens,
    extract_uri_credentials,
    has_embedded_password,
    has_plaintext_password,
    inject_uri_credentials,
    redact_source_uri,
    redact_text_credentials,
)
from intelligent_tracker.world.nodes import CameraNode

SECRET = "S3cr3tPass!"
SPECIAL_SECRET = "p@ss:word/1"
RAW_RTSP = f"rtsp://admin:{SECRET}@192.0.2.10:554/stream1"
MASKED_RTSP = f"rtsp://admin:{MASKED_PASSWORD}@192.0.2.10:554/stream1"
ENV_RTSP = "rtsp://admin:${CAM_TEST_PASS}@192.0.2.11:554/stream1"


class TestUriRedactionSSOT(unittest.TestCase):
    """Unit tests for intelligent_tracker.video.uri_redaction helpers."""

    def test_redact_source_uri_variants(self) -> None:
        self.assertEqual(redact_source_uri(RAW_RTSP), MASKED_RTSP)
        self.assertEqual(redact_source_uri(MASKED_RTSP), MASKED_RTSP)
        self.assertEqual(redact_source_uri(ENV_RTSP), ENV_RTSP)
        self.assertEqual(redact_source_uri(0), "0")
        self.assertEqual(redact_source_uri("synthetic"), "synthetic")
        self.assertEqual(redact_source_uri("videos/sample.mp4"), "videos/sample.mp4")
        self.assertEqual(
            redact_source_uri("rtsp://admin:p@ss:123@192.0.2.10:554/ch1"),
            "rtsp://admin:****@192.0.2.10:554/ch1",
        )
        self.assertEqual(redact_source_uri(None), "")

    def test_redact_text_credentials_multiline_and_env(self) -> None:
        raw_log = (
            f"RuntimeError: failed opening '{RAW_RTSP}' and 'https://op:TopSec@192.0.2.20/api'\n"
            f"Ignored env ref: {ENV_RTSP}\nIgnored masked ref: {MASKED_RTSP}"
        )
        scrubbed = redact_text_credentials(raw_log)
        self.assertNotIn(SECRET, scrubbed)
        self.assertNotIn("TopSec", scrubbed)
        self.assertIn(MASKED_RTSP, scrubbed)
        self.assertIn("https://op:****@192.0.2.20/api", scrubbed)
        self.assertIn(ENV_RTSP, scrubbed)

    def test_extract_has_and_inject_credentials(self) -> None:
        self.assertEqual(extract_uri_credentials(RAW_RTSP), ("admin", SECRET))
        self.assertEqual(extract_uri_credentials(ENV_RTSP), ("admin", "${CAM_TEST_PASS}"))
        self.assertEqual(extract_uri_credentials("synthetic"), (None, None))
        self.assertTrue(has_embedded_password(RAW_RTSP))
        self.assertTrue(has_embedded_password(MASKED_RTSP))
        self.assertTrue(has_embedded_password(ENV_RTSP))
        self.assertTrue(has_plaintext_password(RAW_RTSP))
        self.assertFalse(has_plaintext_password(MASKED_RTSP))
        self.assertFalse(has_plaintext_password(ENV_RTSP))
        injected = inject_uri_credentials(MASKED_RTSP, username="admin", password=SPECIAL_SECRET)
        self.assertEqual(extract_uri_credentials(injected), ("admin", SPECIAL_SECRET))
        self.assertEqual(redact_source_uri(injected), MASKED_RTSP)
        self.assertEqual(inject_uri_credentials(ENV_RTSP, password=MASKED_PASSWORD), ENV_RTSP)
        self.assertEqual(expand_env_tokens(ENV_RTSP, env={"CAM_TEST_PASS": "envPw"}), "rtsp://admin:envPw@192.0.2.11:554/stream1")


class TestCameraSecretStoreAndConfig(unittest.TestCase):
    """Tests for CameraSecretStore, one-way migration, and CameraConfigStore edit preservation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.config_file = self.tmp_dir / "cameras.json"
        self.secrets_file = self.tmp_dir / ".camera_secrets.json"

    def test_one_way_migration_and_idempotency(self) -> None:
        legacy = [
            {"id": "cam_mig", "name": "Legacy", "source": RAW_RTSP, "type": "rtsp", "enabled": False},
            {"id": "cam_env", "name": "EnvCam", "source": ENV_RTSP, "type": "rtsp", "enabled": False},
            {"id": "cam_pwf", "name": "PwField", "source": "rtsp://viewer@192.0.2.12/live", "password": "FieldPw", "type": "rtsp", "enabled": False},
        ]
        self.config_file.write_text(json.dumps(legacy), encoding="utf-8")
        store = CameraConfigStore(config_file=str(self.config_file))
        configs, seeded = store.load_cameras()
        self.assertFalse(seeded)
        disk_text = self.config_file.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, disk_text)
        self.assertNotIn("FieldPw", disk_text)
        self.assertEqual(configs["cam_mig"]["source"], MASKED_RTSP)
        self.assertTrue(configs["cam_mig"]["has_password"])
        self.assertEqual(configs["cam_mig"]["source_username"], "admin")
        self.assertEqual(configs["cam_env"]["source"], ENV_RTSP)
        self.assertEqual(configs["cam_pwf"]["source"], "rtsp://viewer:****@192.0.2.12/live")
        self.assertNotIn("password", configs["cam_pwf"])
        self.assertTrue(self.secrets_file.exists())
        self.assertEqual(extract_uri_credentials(store.secret_store.resolve_camera_source("cam_mig", configs["cam_mig"]["source"])), ("admin", SECRET))
        self.assertEqual(extract_uri_credentials(store.secret_store.resolve_camera_source("cam_pwf", configs["cam_pwf"]["source"])), ("viewer", "FieldPw"))
        with patch.dict(os.environ, {"CAM_TEST_PASS": "FromEnv99"}):
            self.assertEqual(store.secret_store.resolve_camera_source("cam_env", ENV_RTSP), "rtsp://admin:FromEnv99@192.0.2.11:554/stream1")
        self.assertFalse(store.secret_store.migrate_inline_secrets(configs))

    def test_edit_round_trip_preserves_and_deletes_secret(self) -> None:
        store = CameraConfigStore(config_file=str(self.config_file))
        store.build_and_store_entry("cam_rt", "Gate", "rtsp://admin@192.0.2.10:554/stream1", password=SECRET, enabled=False)
        self.assertEqual(store.camera_configs["cam_rt"]["source"], MASKED_RTSP)
        self.assertTrue(store.camera_configs["cam_rt"]["has_password"])

        found, restart, cfg = store.update_entry("cam_rt", name="Gate Renamed")
        assert cfg is not None
        self.assertTrue(found)
        self.assertFalse(restart)
        self.assertEqual(extract_uri_credentials(store.secret_store.resolve_camera_source("cam_rt", cfg["source"])), ("admin", SECRET))

        found, restart, cfg = store.update_entry("cam_rt", source="rtsp://admin:****@192.0.2.99:554/ch1", password=MASKED_PASSWORD)
        assert cfg is not None
        self.assertTrue(found and restart)
        resolved_new_host = store.secret_store.resolve_camera_source("cam_rt", cfg["source"])
        self.assertEqual(extract_uri_credentials(resolved_new_host), ("admin", SECRET))
        self.assertIn("192.0.2.99:554/ch1", resolved_new_host)

        found, restart, cfg = store.update_entry("cam_rt", password="UpdatedPw!")
        assert cfg is not None
        self.assertTrue(found and restart)
        self.assertEqual(extract_uri_credentials(store.secret_store.resolve_camera_source("cam_rt", cfg["source"])), ("admin", "UpdatedPw!"))

        store.remove_entry("cam_rt")
        self.assertIsNone(store.secret_store.get_camera_secret("cam_rt"))

    def test_sanitize_camera_payload_strips_password_field(self) -> None:
        store = CameraSecretStore(config_file=str(self.config_file))
        sanitized = sanitize_camera_payload({"id": "c1", "source": RAW_RTSP, "password": "oops"}, store)
        assert sanitized is not None
        self.assertNotIn("password", sanitized)
        self.assertEqual(sanitized["source"], MASKED_RTSP)
        self.assertTrue(sanitized["has_password"])

    def test_secret_lifecycle_switch_host_clear_user_and_orphan_masked(self) -> None:
        store = CameraConfigStore(config_file=str(self.config_file))
        sec = store.secret_store

        # 1. Switching to USB, file, or ${ENV} deletes stored secret and clears stale username
        for new_src, exp_has_pw, exp_user in (("0", False, None), ("videos/clip.mp4", False, None), (ENV_RTSP, True, "admin")):
            store.build_and_store_entry("cam_sw", "Cam", RAW_RTSP, enabled=False)
            self.assertIsNotNone(sec.get_camera_secret("cam_sw"))
            found, _, cfg = store.update_entry("cam_sw", source=new_src)
            assert cfg is not None
            self.assertTrue(found)
            self.assertIsNone(sec.get_camera_secret("cam_sw"))
            self.assertEqual(cfg["has_password"], exp_has_pw)
            self.assertEqual(cfg["source_username"], exp_user)

        # 2. Host change without credentials never re-injects old secret (via config_store & direct call)
        store.build_and_store_entry("cam_hc", "HostCam", RAW_RTSP, enabled=False)
        _, _, cfg = store.update_entry("cam_hc", source="rtsp://192.0.2.99:554/ch1")
        assert cfg is not None
        self.assertEqual(cfg["source"], "rtsp://192.0.2.99:554/ch1")
        self.assertFalse(cfg["has_password"])
        self.assertIsNone(cfg["source_username"])
        self.assertIsNone(sec.get_camera_secret("cam_hc"))
        self.assertNotIn(SECRET, sec.resolve_camera_source("cam_hc", cfg["source"]))

        sec.prepare_entry_source("cam_hc2", RAW_RTSP)
        direct_src, direct_meta = sec.prepare_entry_source("cam_hc2", "rtsp://other@192.0.2.99:554/ch1", is_update=True)
        self.assertEqual(direct_src, "rtsp://other@192.0.2.99:554/ch1")
        self.assertEqual(direct_meta, {"has_password": False, "source_username": "other"})
        self.assertIsNone(sec.get_camera_secret("cam_hc2"))

        # 3. Explicit empty username (rtsp://:****@host) clears stored username while keeping password
        store.build_and_store_entry("cam_cu", "UserCam", RAW_RTSP, enabled=False)
        _, _, cfg = store.update_entry("cam_cu", source="rtsp://:****@192.0.2.10:554/stream1")
        assert cfg is not None
        self.assertEqual(cfg["source"], "rtsp://:****@192.0.2.10:554/stream1")
        self.assertTrue(cfg["has_password"])
        self.assertIsNone(cfg["source_username"])
        saved = sec.get_camera_secret("cam_cu")
        assert saved is not None
        self.assertNotIn("username", saved)
        self.assertEqual(saved["password"], SECRET)
        self.assertEqual(extract_uri_credentials(sec.resolve_camera_source("cam_cu", cfg["source"])), (None, SECRET))

        # 4. Submitting **** with is_update=True and no stored secret returns has_password=False & strips ****
        orphan_src, orphan_meta = sec.prepare_entry_source("cam_missing", MASKED_RTSP, is_update=True)
        self.assertEqual(orphan_src, "rtsp://admin@192.0.2.10:554/stream1")
        self.assertEqual(orphan_meta, {"has_password": False, "source_username": "admin"})
        self.assertFalse(sec.get_secret_metadata("cam_missing", orphan_src)["has_password"])


class TestCredentialsApiAndLogSanitization(unittest.TestCase):
    """TestClient & component tests ensuring zero plaintext leaks across endpoints, JPEGs, and logs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.config_file = self.tmp_dir / "cameras.json"
        self.config_file.write_text("[]", encoding="utf-8")
        self.db_path = self.tmp_dir / "tracker.db"
        self.db = TrackerDB(db_path=str(self.db_path))
        self.pool = CameraPool(config_file=str(self.config_file), db_path=str(self.db_path), autostart=False)
        self.prev_db = getattr(deps, "_db", None)
        self.prev_pool = getattr(deps, "_camera_pool", None)
        deps._db, deps._camera_pool = self.db, self.pool
        bind_app_state(app, db=self.db, camera_pool=self.pool)
        app.dependency_overrides[deps.get_camera_pool] = lambda: self.pool
        app.dependency_overrides[deps.get_db] = lambda: self.db
        self.client = TestClient(app)
        self.addCleanup(self._cleanup_state)

    def _cleanup_state(self) -> None:
        CameraHealthManager()._reports.pop("cam_api", None)
        app.dependency_overrides.clear()
        clear_app_state(app)
        deps._db, deps._camera_pool = self.prev_db, self.prev_pool
        self.pool.stop_all()
        self.db.close()

    def _create_camera_via_api(self) -> None:
        post_resp = self.client.post(
            "/api/cameras",
            json={"id": "cam_api", "name": "Front Door", "source": RAW_RTSP, "type": "rtsp", "enabled": False},
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertNotIn(SECRET, post_resp.text)
        self.assertEqual(post_resp.json()["camera"]["source"], MASKED_RTSP)
        self.assertTrue(post_resp.json()["camera"]["has_password"])
        self.assertEqual(post_resp.json()["camera"]["source_username"], "admin")
        self.assertNotIn(SECRET, self.config_file.read_text(encoding="utf-8"))

    def test_crud_and_world_endpoints_never_leak_password(self) -> None:
        self._create_camera_via_api()
        self.assertNotIn(SECRET, self.client.get("/api/cameras").text)
        get_resp = self.client.get("/api/cameras/cam_api")
        self.assertEqual(get_resp.status_code, 200)
        self.assertNotIn(SECRET, get_resp.text)
        self.assertEqual(get_resp.json()["source"], MASKED_RTSP)

        put_resp = self.client.put("/api/cameras/cam_api", json={"name": "Front Renamed", "source": MASKED_RTSP, "password": MASKED_PASSWORD})
        self.assertEqual(put_resp.status_code, 200)
        self.assertNotIn(SECRET, put_resp.text)
        resolved = self.pool._config_store.secret_store.resolve_camera_source("cam_api", MASKED_RTSP)
        self.assertEqual(extract_uri_credentials(resolved), ("admin", SECRET))

        self.pool.world_graph.register_camera(CameraNode(camera_id="cam_api", name="Front", source=RAW_RTSP))
        world_resp = self.client.get("/api/world/snapshot")
        self.assertEqual(world_resp.status_code, 200)
        self.assertNotIn(SECRET, world_resp.text)
        self.assertEqual(world_resp.json()["cameras"]["cam_api"]["source"], MASKED_RTSP)

    def test_diagnostics_jpeg_probe_test_and_release_redaction(self) -> None:
        self._create_camera_via_api()
        CameraHealthManager().set_error("cam_api", f"Failed {RAW_RTSP}", error_code="RTSP_TIMEOUT", traceback_str=f"Trace {RAW_RTSP}")
        diag_resp = self.client.get("/api/cameras/cam_api/diagnostics")
        self.assertEqual(diag_resp.status_code, 200)
        self.assertNotIn(SECRET, diag_resp.text)
        self.assertIn(MASKED_RTSP, diag_resp.json()["last_error"])

        jpeg = CameraHealthManager().create_error_placeholder_jpeg("cam_api", name="Front Door")
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertNotIn(SECRET.encode("utf-8"), jpeg)

        with patch("intelligent_tracker.discovery.network.check_port_open", return_value=False):
            test_resp = self.client.post("/api/cameras/test", json={"source": RAW_RTSP})
            self.assertEqual(test_resp.status_code, 200)
            self.assertNotIn(SECRET, test_resp.text)
            probe_resp = self.client.post("/api/cameras/cam_api/probe")
            self.assertEqual(probe_resp.status_code, 200)
            self.assertNotIn(SECRET, probe_resp.text)
            self.assertEqual(probe_resp.json()["probe"]["original_source"], MASKED_RTSP)
            self.assertEqual(probe_resp.json()["probe"]["resolved_source"], MASKED_RTSP)
            self.assertEqual(probe_resp.json()["probe"]["network_probe"]["source"], MASKED_RTSP)

        rel_resp = self.client.post("/api/cameras/cam_api/release")
        self.assertEqual(rel_resp.status_code, 200)
        self.assertNotIn(SECRET, rel_resp.text)

    def test_video_source_discovery_and_lifecycle_redaction(self) -> None:
        with patch("intelligent_tracker.camera_device.CameraDeviceHandler.open_camera", side_effect=RuntimeError(f"boom {RAW_RTSP}")), \
             patch("intelligent_tracker.discovery.connection.check_port_open", return_value=True):
            self.assertNotIn(SECRET, json.dumps(test_camera_connection(RAW_RTSP)))
        with patch("intelligent_tracker.discovery.connection.check_port_open", return_value=False) as port_mock:
            ipv6_res = test_camera_connection("RTSP://u:pw@[::1]/live")
            port_mock.assert_called_once_with("::1", 554, timeout=0.4)
            self.assertIn("[::1]:554", ipv6_res["error"])
            self.assertNotIn("pw", json.dumps(ipv6_res))
        vs = VideoSource(source=RAW_RTSP, auto_reconnect=False)
        self.assertEqual(vs.get_metrics()["source"], MASKED_RTSP)
        self.assertEqual(CameraNode(camera_id="c", source=RAW_RTSP).to_dict()["source"], MASKED_RTSP)

        class _DummyLifecycle(CaptureLifecycleMixin):
            source, auto_reconnect, _running, _cap, _lock = RAW_RTSP, False, False, None, threading.Lock()
            def _open_capture(self) -> bool:
                return False

        with self.assertRaises(RuntimeError) as ctx:
            _DummyLifecycle().start()
        self.assertNotIn(SECRET, str(ctx.exception))

        dummy_worker = SimpleNamespace(source=RAW_RTSP, _running=True, _eof=False, _queue=None)
        with self.assertLogs("intelligent_tracker.video.capture_helpers", level="ERROR") as cm:
            mark_reconnect_exhausted(dummy_worker, f"lost {RAW_RTSP}")
        self.assertNotIn(SECRET, "\n".join(cm.output))

    def test_hibernation_resolver_worker_and_bootstrap_redaction(self) -> None:
        class _DummyHib(StreamHibernationMixin):
            source, _lock, _is_paused, _pause_event = RAW_RTSP, threading.Lock(), False, threading.Event()

        with self.assertLogs("intelligent_tracker.video.hibernation", level="DEBUG") as cm:
            hib = _DummyHib()
            hib.pause()
            hib.resume()
        self.assertNotIn(SECRET, "\n".join(cm.output))
        with self.assertLogs("intelligent_tracker.camera_resolver", level="WARNING") as cm:
            CameraPathResolver.resolve_file_source(RAW_RTSP)
        self.assertNotIn(SECRET, "\n".join(cm.output))
        mgr_mock = SimpleNamespace(is_running=False, _source_error=False, _resolved_source=RAW_RTSP, start=MagicMock())
        with self.assertLogs("intelligent_tracker.stream_pool_coordinator", level="INFO") as cm:
            _start_stream_if_ready(cast(Any, mgr_mock), "cam_l", "LogCam", RAW_RTSP)
        self.assertNotIn(SECRET, "\n".join(cm.output))
        _, diag_msg = _diagnose_source_error(SimpleNamespace(is_file=False, is_webcam=False, is_rtsp=True, _is_connected=False, source=RAW_RTSP))
        self.assertNotIn(SECRET, diag_msg)

        fake_mgr = SimpleNamespace(camera_id="cam_rec", name="Rec", width=640, height=480, _lock=threading.Lock(), _latest_telemetry={"status": "online"}, _latest_jpeg=b"\xff\xd8\xff", _latest_raw_jpeg=b"\xff\xd8\xff", _stop_event=threading.Event())
        captured: list[dict[str, Any]] = []
        with patch("dashboard.services.stream_worker_recovery.capture_runtime_exception", side_effect=lambda e, context=None: captured.append({"e": str(e), "ctx": context})):
            handle_worker_exception(fake_mgr, RuntimeError(f"fail {RAW_RTSP}"), 0)
        self.assertNotIn(SECRET, json.dumps(captured))
        publish_error_placeholders(fake_mgr, "RTSP_TIMEOUT", f"err {RAW_RTSP}")
        self.assertNotIn(SECRET, fake_mgr._latest_telemetry["error_msg"])
        CameraHealthManager()._reports.pop("cam_rec", None)

        coord = SimpleNamespace(world_graph=None, base_config_path="configs/default.yaml", db_path=":memory:")
        cap_boot: list[dict[str, Any]] = []
        with patch("dashboard.services.camera_source_bootstrap.capture_runtime_exception", side_effect=lambda e, context=None: cap_boot.append({"e": str(e), "ctx": context})):
            _record_probe_error("cam_b", "Boot", RAW_RTSP, RAW_RTSP, {"error_code": "PROBE_TIMEOUT", "error": f"timeout {RAW_RTSP}"}, coordinator=coord)
            _construct_manager_safely(coord, "cam_b", "Boot", RAW_RTSP, RAW_RTSP, None, MagicMock(side_effect=RuntimeError(f"init {RAW_RTSP}")))
        self.assertNotIn(SECRET, json.dumps(cap_boot))
        CameraHealthManager()._reports.pop("cam_b", None)

    def test_capture_worker_classifies_schemes_and_redacts_logs(self) -> None:
        schemes = ("rtsp", "RTSP", "rtsps", "http", "https", "rtmp", "rtmps", "ws", "wss")
        for scheme in schemes:
            uri = f"{scheme}://admin:{SECRET}@192.0.2.10/live"
            vs = VideoSource(source=uri, auto_reconnect=True, reconnect_delay=0.0, max_reconnect_attempts=1)
            self.assertTrue(vs.is_rtsp, f"Expected is_rtsp=True for {scheme}")
            with patch.object(vs, "_open_backend_capture", side_effect=RuntimeError(f"open failed {uri}")), \
                 self.assertLogs("intelligent_tracker.video.capture_worker", level="WARNING") as cm:
                self.assertFalse(vs._open_capture())
            self.assertNotIn(SECRET, "\n".join(cm.output))
            self.assertIn(MASKED_PASSWORD, "\n".join(cm.output))

        vs_file = VideoSource(source=f"rtmp://admin:{SECRET}@192.0.2.10/missing.mp4", auto_reconnect=False)
        vs_file.is_rtsp, vs_file.is_file = False, True
        with self.assertLogs("intelligent_tracker.video.capture_worker", level="WARNING") as cm:
            self.assertIsNone(vs_file._open_backend_capture())
        self.assertNotIn(SECRET, "\n".join(cm.output))

        vs_rec = VideoSource(source=RAW_RTSP, auto_reconnect=True, reconnect_delay=0.0, max_reconnect_attempts=2)
        with patch.object(vs_rec, "_open_capture", return_value=True), \
             self.assertLogs("intelligent_tracker.video.capture_worker", level="INFO") as cm:
            self.assertEqual(vs_rec._handle_reconnection(0), (True, 0))
        joined = "\n".join(cm.output)
        self.assertNotIn(SECRET, joined)
        self.assertIn(MASKED_RTSP, joined)

    def test_resolver_attempted_paths_schemes_and_health_set_error_redaction(self) -> None:
        raw_enc = "rtsp://admin:p%40ss%3Aword@192.0.2.10/missing.mp4"
        with self.assertLogs("intelligent_tracker.camera_resolver", level="WARNING") as cm:
            _, err_code, attempted = CameraPathResolver.resolve_file_source(f"rtmp://admin:{SECRET}@192.0.2.10/missing.mp4")
            _, _, enc_attempted = CameraPathResolver.resolve_file_source(raw_enc)
            _, _, env_attempted = CameraPathResolver.resolve_file_source(ENV_RTSP)
        self.assertEqual(err_code, "FILE_NOT_FOUND")
        self.assertNotIn(SECRET, "\n".join(attempted) + "\n".join(cm.output))
        self.assertTrue(any(MASKED_PASSWORD in p for p in attempted))
        self.assertNotIn("p%40ss%3Aword", "\n".join(enc_attempted))
        self.assertNotIn("p@ss:word", "\n".join(enc_attempted))
        self.assertTrue(any("${CAM_TEST_PASS}" in p for p in env_attempted))

        for scheme in ("rtsp", "RTSP", "rtsps", "http", "HTTPS", "rtmp", "RTMPS", "ws", "wss"):
            uri = f"{scheme}://admin:{SECRET}@192.0.2.10/live"
            resolved, meta = CameraPathResolver.resolve_camera_source(uri)
            self.assertEqual(resolved, uri)
            self.assertEqual(meta, {"resolved_by": "network_stream", "status": "ok"})

        mgr = CameraHealthManager()
        self.addCleanup(lambda: mgr._reports.pop("cam_att", None))
        mgr.set_error("cam_att", "err", attempted_paths=[RAW_RTSP, f"rtmp://admin:{SECRET}@192.0.2.10/live", "data/videos/a.mp4"])
        stored = mgr.get_health("cam_att").attempted_paths
        self.assertNotIn(SECRET, "\n".join(stored))
        self.assertIn(MASKED_RTSP, stored)
        self.assertIn("data/videos/a.mp4", stored)

    def test_camera_test_resolves_stored_secret_and_respects_manual_source(self) -> None:
        self._create_camera_via_api()
        seen: list[Any] = []

        def _fake_probe(src: Any) -> dict[str, Any]:
            seen.append(src)
            return {"success": False, "source": src, "error": f"fail {src}"}

        with patch("intelligent_tracker.discovery.test_camera_connection", side_effect=_fake_probe):
            r_same = self.client.post("/api/cameras/test", json={"camera_id": "cam_api", "source": MASKED_RTSP})
            r_diff = self.client.post("/api/cameras/test", json={"camera_id": "cam_api", "source": "rtsp://admin:****@192.0.2.99:554/stream1"})
            r_man = self.client.post(
                "/api/cameras/test",
                json={"source": "rtsp://u:custom@192.0.2.77/live", "preset": "hikvision", "ip": "192.0.2.10", "username": "admin", "password": "ignored"},
            )
            r_mask_pw = self.client.post(
                "/api/cameras/test",
                json={"camera_id": "cam_api", "source": MASKED_RTSP, "preset": "generic", "ip": "192.0.2.10", "username": "admin", "password": MASKED_PASSWORD},
            )
            r_preset_match = self.client.post(
                "/api/cameras/test",
                json={"source": "rtsp://admin:****@192.0.2.10/Streaming/Channels/101", "preset": "hikvision", "ip": "192.0.2.10", "username": "admin", "password": "NewPw!"},
            )
        self.assertEqual(extract_uri_credentials(seen[0]), ("admin", SECRET))
        self.assertNotIn(SECRET, r_same.text)
        self.assertEqual(seen[1], "rtsp://admin:****@192.0.2.99:554/stream1")
        self.assertNotIn(SECRET, r_diff.text)
        self.assertEqual(seen[2], "rtsp://u:custom@192.0.2.77/live")
        self.assertNotIn("custom", r_man.text)
        self.assertEqual(extract_uri_credentials(seen[3]), ("admin", SECRET))
        self.assertNotIn(SECRET, r_mask_pw.text)
        self.assertEqual(seen[4], "rtsp://admin:NewPw%21@192.0.2.10/Streaming/Channels/101")
        self.assertNotIn("NewPw", r_preset_match.text)


if __name__ == "__main__":
    unittest.main()
