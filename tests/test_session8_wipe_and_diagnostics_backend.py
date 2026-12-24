"""Session 8 Milestone 1 tests: 8 MiB diagnostics cap (OBS-170) & non-blocking in-place wipe (OBS-167)."""

import asyncio
import base64
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.routers.admin_config import router as admin_config_router
from dashboard.services import diagnostic_bridge
from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
from dashboard.services.admin_wipe_service import wipe_custom_data
from dashboard.services.diagnostic_bridge import (
    MAX_BODY_READ,
    MAX_BUNDLE_BODY_READ,
    MAX_SCREENSHOT_BODY_READ,
    _max_body_read,
    register_observation_routes,
)
from dashboard.services.dvr_service import DvrService
from intelligent_tracker.database import TrackerDB

_HAS_OBS_ENGINE = diagnostic_bridge._obs is not None
_SKIP_NO_OBS = "system-diagnostics observation_routes engine not installed"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _make_incompressible_png(width: int = 160, height: int = 160) -> bytes:
    """Create a deterministic valid PNG > 64 KB using SHA-256 expanded pixel rows."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter byte 0
        row_bytes = bytearray()
        block = 0
        while len(row_bytes) < width * 3:
            row_bytes.extend(hashlib.sha256(f"{y}:{block}".encode("ascii")).digest())
            block += 1
        raw.extend(row_bytes[: width * 3])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=1)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


class TestDiagnosticsBodyCap(unittest.TestCase):
    """Verify route-aware 8 MiB body read limits for screenshots and import bundles."""

    def test_max_body_read_routing(self) -> None:
        self.assertEqual(_max_body_read("POST", "/observations/OBS-001/screenshot"), MAX_SCREENSHOT_BODY_READ)
        self.assertEqual(_max_body_read("POST", "/observations/import"), MAX_BUNDLE_BODY_READ)
        self.assertEqual(_max_body_read("POST", "/observation"), MAX_BODY_READ)
        self.assertEqual(_max_body_read("GET", "/observations/OBS-001/screenshot"), MAX_BODY_READ)
        self.assertEqual(_max_body_read("POST", "/observations/a/b/screenshot"), MAX_BODY_READ)
        self.assertEqual(_max_body_read("PATCH", "/observations/OBS-001"), MAX_BODY_READ)

    @unittest.skipUnless(_HAS_OBS_ENGINE, _SKIP_NO_OBS)
    def test_screenshot_upload_over_64kb_returns_201_and_over_8mb_returns_413(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            with patch.dict(os.environ, {"FRONTIER_DEBUG_OBSERVATIONS": "1"}, clear=False):
                app = FastAPI()
                register_observation_routes(app, workspace_root=ws)
                client = TestClient(app, client=("127.0.0.1", 50000))

                created = client.post(
                    "/api/diagnostics/observation",
                    json={"schema": 1, "kind": "note", "page_path": "/#live", "message": "shot cap test"},
                )
                self.assertEqual(created.status_code, 201)
                obs_id = created.json()["id"]

                png_bytes = _make_incompressible_png()
                self.assertGreater(len(png_bytes), 65537)
                b64 = base64.b64encode(png_bytes).decode("ascii")
                ok_resp = client.post(
                    f"/api/diagnostics/observations/{obs_id}/screenshot",
                    json={"tier": 1, "size": {"w": 160, "h": 160}, "dpr": 1, "png": b64},
                )
                self.assertEqual(ok_resp.status_code, 201, ok_resp.text)
                self.assertEqual(ok_resp.json()["bytes"], len(png_bytes))

                huge_resp = client.post(
                    f"/api/diagnostics/observations/{obs_id}/screenshot",
                    content=b'{"png":"' + (b"A" * (8 * 1024 * 1024 + 64)) + b'"}',
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(huge_resp.status_code, 413)
                self.assertEqual(huge_resp.json().get("error"), "payload_too_large")

                obs_big = client.post(
                    "/api/diagnostics/observation",
                    json={"kind": "note", "message": "x", "attrs": {"pad": "p" * 70000}},
                )
                self.assertEqual(obs_big.status_code, 413)


class TestAdminWipeService(unittest.TestCase):
    """Verify non-blocking, in-place SQLite, no-premeasure, and partial-error wipe contracts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "data" / "tracker.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = TrackerDB(db_path=str(self.db_path))
        self.addCleanup(self.db.close)

        self.cfg_svc = AdminConfigService(
            settings_path=self.tmp_path / "app_settings.yaml",
            dvr_service=DvrService(),
        )
        set_admin_config_service(self.cfg_svc)
        self.addCleanup(set_admin_config_service, None)

    def test_in_place_sqlite_wipe_clears_tables_and_preserves_open_handle(self) -> None:
        eid = self.db.add_entity("Alice", category="person")
        self.db.add_sighting(entity_id=eid, track_id=1, source="cam_0", confidence=0.92)
        self.db.index_timeline_event(
            summary="Alice entered lobby",
            event_type="sighting",
            entity_id=eid,
            entity_name="Alice",
            category="person",
            camera_id="cam_0",
            timestamp=time.time(),
            title="Alice seen",
        )
        res = self.cfg_svc.wipe_custom_data(["db"], "WIPE", base_dir=self.tmp_path, db=self.db)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["scopes"], ["db"])
        self.assertIn("db", res["removed"])
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["scope"], "db")
        self.assertEqual(res["results"][0]["status"], "ok")
        self.assertGreaterEqual(res["results"][0]["removed_count"], 3)

        # DB file and active connection stay usable immediately after in-place wipe.
        self.assertTrue(self.db_path.is_file())
        assert self.db._conn is not None
        with self.db._lock:
            self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 0)
            self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM sightings").fetchone()[0], 0)
            self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM world_timeline_events").fetchone()[0], 0)
            self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM world_timeline_fts").fetchone()[0], 0)
            self.assertGreater(self.db._conn.execute("SELECT COUNT(*) FROM custom_categories").fetchone()[0], 0)

        new_eid = self.db.add_entity("Bob", category="person")
        self.assertGreater(new_eid, 0)

    def test_wipe_skips_unselected_scopes_and_avoids_rglob(self) -> None:
        reports_dir = self.tmp_path / "data" / "reports"
        videos_dir = self.tmp_path / "data" / "videos"
        reports_dir.mkdir(parents=True)
        videos_dir.mkdir(parents=True)
        (reports_dir / "r1.json").write_text("{}", encoding="utf-8")
        (videos_dir / "keep.mp4").write_bytes(b"mp4")

        with patch("pathlib.Path.rglob", side_effect=AssertionError("rglob must not be called during wipe")):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)

        self.assertEqual(res["status"], "ok")
        self.assertFalse((reports_dir / "r1.json").exists())
        self.assertTrue((videos_dir / "keep.mp4").exists())
        self.assertEqual(res["results"][0]["removed_count"], 1)

    def test_partial_locked_file_reports_per_scope_partial_status(self) -> None:
        reports_dir = self.tmp_path / "data" / "reports"
        reports_dir.mkdir(parents=True)
        unlocked = reports_dir / "unlocked.json"
        locked = reports_dir / "locked.json"
        unlocked.write_text("{}", encoding="utf-8")
        locked.write_text("{}", encoding="utf-8")

        orig_unlink = Path.unlink

        def _fake_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "locked.json":
                raise PermissionError(13, "locked by test", str(self))
            orig_unlink(self, missing_ok=missing_ok)

        with patch.object(Path, "unlink", _fake_unlink):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)

        self.assertEqual(res["status"], "partial")
        self.assertIn("reports", res["removed"])
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["results"][0]["scope"], "reports")
        self.assertEqual(res["results"][0]["status"], "partial")
        self.assertEqual(res["results"][0]["removed_count"], 1)
        self.assertFalse(unlocked.exists())
        self.assertTrue(locked.exists())

    def test_router_offloads_wipe_to_thread_without_blocking_event_loop(self) -> None:
        app = FastAPI()
        app.include_router(admin_config_router)
        app.state.db = self.db

        entered = threading.Event()
        release = threading.Event()
        original_wipe = self.cfg_svc.wipe_custom_data

        def _slow_wipe(*args, **kwargs):
            entered.set()
            release.wait(timeout=3.0)
            return original_wipe(*args, **kwargs)

        async def _run_concurrent() -> tuple[dict, dict, float]:
            import httpx

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                wipe_task = asyncio.create_task(
                    client.post("/api/admin/wipe", json={"scopes": ["db"], "confirm_token": "WIPE"})
                )
                await asyncio.to_thread(entered.wait, 2.0)
                t0 = time.monotonic()
                cfg_resp = await client.get("/api/admin/config")
                cfg_elapsed = time.monotonic() - t0
                release.set()
                wipe_resp = await wipe_task
                return cfg_resp.json(), wipe_resp.json(), cfg_elapsed

        with patch.object(self.cfg_svc, "wipe_custom_data", side_effect=_slow_wipe):
            cfg_body, wipe_body, cfg_elapsed = asyncio.run(_run_concurrent())

        self.assertIn("active_profile", cfg_body)
        self.assertLess(cfg_elapsed, 1.0)
        self.assertEqual(wipe_body["status"], "ok")


if __name__ == "__main__":
    unittest.main()
