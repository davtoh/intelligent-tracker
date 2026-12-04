"""Isolated backend & DVR concurrency tests for Session 4 Step 1 Milestone 1."""

import dataclasses
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from dashboard.dependencies import get_db
from dashboard.routers.admin_config import router as admin_config_router
from dashboard.routers.analytics import _fetch_entities_summary, _resolve_entity_thumbnail_url
from dashboard.routers.gallery_health import router as gallery_health_router
from dashboard.services.admin_config_service import (
    AdminConfigService,
    get_admin_config_service,
    set_admin_config_service,
)
from dashboard.services.auth_service import AuthService, _b64url_encode
from dashboard.services.dvr_service import DvrService, get_dvr_service, set_dvr_service
from dashboard.services.stream_recording import StreamRecordingController
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter, _drain_pipe


class _BlockingReleaseWriter:
    """Mock writer whose release() blocks until an event is set, to test lock-free stop()."""

    def __init__(self, entered: threading.Event, allow_exit: threading.Event) -> None:
        self._entered = entered
        self._allow_exit = allow_exit
        self.is_open = True
        self.frames_written = 3

    def write(self, _frame: np.ndarray) -> bool:
        return True

    def release(self) -> None:
        self._entered.set()
        self._allow_exit.wait(timeout=5.0)
        self.is_open = False

    def snapshot(self) -> dict:
        return {
            "output_path": "rec.mp4",
            "codec": "h264",
            "fps": 20.0,
            "width": 64,
            "height": 48,
            "frames_written": self.frames_written,
            "size_bytes": 1024,
            "is_open": self.is_open,
        }


class TestStep1Session4BackendAndDvr(unittest.TestCase):
    """Covers TRC-021, ADM-01, DVR-01, and OBS-106 regressions."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self._orig_admin_svc = get_admin_config_service()
        self._orig_dvr_svc = get_dvr_service()
        self.addCleanup(set_admin_config_service, self._orig_admin_svc)
        self.addCleanup(set_dvr_service, self._orig_dvr_svc)

    def _make_db(self) -> TrackerDB:
        db = TrackerDB(db_path=str(self.tmp_path / "tracker.db"))
        self.addCleanup(db.close)
        return db

    def test_ground_truth_endpoint_serializes_numpy_negative_exemplars(self) -> None:
        """TRC-021: GET /api/entities/{id}/ground-truth strips np.ndarray embeddings to dim."""
        db = self._make_db()
        eid = db.add_entity("Alice", category="staff")
        vec = np.ones(64, dtype=np.float32)
        db.add_signature(eid, vec, crop_path="alice_anchor.jpg", is_anchor=True)
        db.add_negative_exemplar(
            embedding=np.full(128, 0.25, dtype=np.float32),
            entity_id=eid,
            label="Alice",
            crop_path="neg_crop.jpg",
            source="review_dismiss",
            notes="false match",
        )
        app = FastAPI()
        app.include_router(gallery_health_router)
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app)

        resp = client.get(f"/api/entities/{eid}/ground-truth")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["counts"]["negative_count"], 1)
        self.assertEqual(len(body["negatives"]), 1)
        neg = body["negatives"][0]
        self.assertNotIn("embedding", neg)
        self.assertEqual(neg["source"], "review_dismiss")

        # Also verify direct np.ndarray embedding payload is stripped to dim without jsonable_encoder crash
        orig_get_negs = db.get_negative_exemplars
        raw_with_vec = [
            {**row, "embedding": np.full(128, 0.25, dtype=np.float32)}
            for row in orig_get_negs(entity_id=eid)
        ]
        with patch.object(db, "get_negative_exemplars", return_value=raw_with_vec):
            resp2 = client.get(f"/api/entities/{eid}/ground-truth")
        self.assertEqual(resp2.status_code, 200)
        neg2 = resp2.json()["negatives"][0]
        self.assertNotIn("embedding", neg2)
        self.assertEqual(neg2["dim"], 128)

    def test_admin_config_live_dvr_propagation_and_yaml_cache(self) -> None:
        """ADM-01 & DVR-01: PUT /api/admin/config updates live DVR cap without mutating frozen config."""
        dvr_svc = DvrService()
        cfg = DvrRingConfig(
            dvr_id="cam1_test",
            dvr_dir=self.tmp_path / ".dvr" / "cam1_test",
            output_path=self.tmp_path / "cam1_test.mp4",
            max_storage_mb=512.0,
            ffmpeg_bin="",
        )
        writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        dvr_svc.register_session("cam1_test", "cam1", "cam1_test.mp4", writer)

        settings_path = self.tmp_path / "app_settings.yaml"
        admin_svc = AdminConfigService(settings_path=settings_path, dvr_service=dvr_svc)
        set_admin_config_service(admin_svc)
        set_dvr_service(dvr_svc)

        app = FastAPI()
        app.include_router(admin_config_router)
        client = TestClient(app)

        resp = client.put("/api/admin/config", json={"dvr": {"max_storage_mb": 256.0}})
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["propagated_dvr_sessions"], 1)
        self.assertEqual(writer.dvr_manifest()["max_storage_mb"], 256.0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.max_storage_mb = 128.0  # type: ignore[misc]

        with patch("dashboard.services.admin_config_service.yaml.safe_load") as spy_load:
            _ = admin_svc.get_settings()
            _ = admin_svc.get_settings()
            spy_load.assert_not_called()

    def test_wipe_dvr_rejected_when_active_session_exists(self) -> None:
        """DVR-01: wipe_custom_data(['dvr']) fails closed while a DVR session is active."""
        dvr_svc = DvrService()
        cfg = DvrRingConfig(
            dvr_id="cam2_active",
            dvr_dir=self.tmp_path / ".dvr" / "cam2_active",
            output_path=self.tmp_path / "cam2_active.mp4",
            ffmpeg_bin="",
        )
        writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        dvr_svc.register_session("cam2_active", "cam2", "cam2_active.mp4", writer)

        admin_svc = AdminConfigService(
            settings_path=self.tmp_path / "app_settings.yaml",
            dvr_service=dvr_svc,
        )
        with self.assertRaisesRegex(ValueError, "active DVR session"):
            admin_svc.wipe_custom_data(["dvr"], "WIPE", base_dir=self.tmp_path)

        set_admin_config_service(admin_svc)
        app = FastAPI()
        app.include_router(admin_config_router)
        client = TestClient(app)
        resp = client.post("/api/admin/wipe", json={"scopes": ["dvr"], "confirm_token": "WIPE"})
        self.assertEqual(resp.status_code, 400)

    def test_verify_session_token_malformed_exp_fails_closed(self) -> None:
        """DVR-01: Signed session token with non-numeric exp returns None instead of raising."""
        svc = AuthService()
        for bad_exp in ("not-a-timestamp", None, {"bad": 1}):
            payload = {"sub": "admin", "role": "ADMIN", "exp": bad_exp}
            payload_b64 = _b64url_encode(
                json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            )
            sig = hmac.new(
                svc.get_session_secret().encode("utf-8"),
                payload_b64.encode("ascii"),
                hashlib.sha256,
            ).digest()
            token = f"{payload_b64}.{_b64url_encode(sig)}"
            self.assertIsNone(svc.verify_session_token(token))

    def test_dvr_release_runs_remux_outside_lock_and_drains_stderr(self) -> None:
        """DVR-01: remux_hls_to_mp4 runs outside writer._lock and _drain_pipe empties pipes."""
        pipe = io.BytesIO(b"ffmpeg log line\n" * 100)
        _drain_pipe(pipe)
        self.assertTrue(pipe.closed)

        cfg = DvrRingConfig(
            dvr_id="cam3_remux",
            dvr_dir=self.tmp_path / ".dvr" / "cam3_remux",
            output_path=self.tmp_path / "cam3_remux.mp4",
            ffmpeg_bin="",
        )
        writer = RollingDvrWriter(cfg)
        writer._fallback_writer = None
        writer.using_fallback = False
        writer._ffmpeg_bin = "ffmpeg"
        writer.frames_written = 5
        writer._is_open = True

        lock_acquired_from_other_thread = {"ok": False}

        def _fake_remux(_bin: str, _m3u8: Path, _out: Path) -> bool:
            def _probe() -> None:
                if writer._lock.acquire(blocking=False):
                    lock_acquired_from_other_thread["ok"] = True
                    writer._lock.release()

            t = threading.Thread(target=_probe)
            t.start()
            t.join(timeout=2.0)
            return True

        with patch("intelligent_tracker.video.dvr_ring.remux_hls_to_mp4", side_effect=_fake_remux):
            writer.release()

        self.assertTrue(lock_acquired_from_other_thread["ok"])
        self.assertTrue(writer.dvr_manifest()["remux_ok"])

    def test_stream_recording_stop_releases_writer_outside_lock(self) -> None:
        """DVR-01: StreamRecordingController.stop() does not hold _lock during writer.release()."""
        entered = threading.Event()
        allow_exit = threading.Event()

        def _factory(*_args, **_kwargs):
            return _BlockingReleaseWriter(entered, allow_exit)

        ctrl = StreamRecordingController(
            camera_id="cam_lock_test",
            output_dir=str(self.tmp_path),
            writer_factory=_factory,
            auto_transcode=False,
        )
        ctrl.start(filename="lock_test.mp4")

        stop_result: dict = {}

        def _do_stop() -> None:
            stop_result["meta"] = ctrl.stop()

        t = threading.Thread(target=_do_stop)
        t.start()
        self.assertTrue(entered.wait(timeout=3.0))

        # Must not block on _lock while writer.release() is still running
        self.assertFalse(ctrl.is_recording)
        st = ctrl.status()
        self.assertFalse(st["is_recording"])

        allow_exit.set()
        t.join(timeout=3.0)
        self.assertEqual(stop_result["meta"]["frames_written"], 3)

    def test_existing_entity_roi_avatar_prefers_newest_anchor(self) -> None:
        """OBS-106: _resolve_entity_thumbnail_url prefers newest is_anchor=1 signature (desc id)."""
        sigs = [
            {"id": 1, "is_anchor": 1, "crop_path": os.path.join("data", "crops", "old_anchor.jpg")},
            {"id": 2, "is_anchor": 0, "crop_path": os.path.join("data", "crops", "auto_sig.jpg")},
            {"id": 5, "is_anchor": 1, "crop_path": os.path.join("data", "crops", "new_anchor.jpg")},
        ]
        self.assertEqual(_resolve_entity_thumbnail_url(sigs), "/crops/new_anchor.jpg")

        db = self._make_db()
        eid = db.add_entity("Bob", category="visitor")
        vec = np.ones(16, dtype=np.float32)
        db.add_signature(eid, vec, crop_path="bob_first.jpg", is_anchor=True)
        db.add_signature(eid, vec, crop_path="bob_auto.jpg", is_anchor=False)
        db.add_signature(eid, vec, crop_path="bob_latest_roi.jpg", is_anchor=True)

        summaries = _fetch_entities_summary(db, category=None)
        bob = next(e for e in summaries if e["id"] == eid)
        self.assertEqual(bob["thumbnail_url"], "/crops/bob_latest_roi.jpg")


if __name__ == "__main__":
    unittest.main()
