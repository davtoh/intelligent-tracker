"""Isolated unit & integration tests for Step 1 (Session 7) Milestone 1.

Covers replay cache invariance under unrelated SQLite writes, schema v9
``idx_world_timeline_events_is_read`` query plan, throttled ConfidenceEngine
persistence, cached synthetic background parity, synthetic CaptureReadGuard
bypass, RTSP reconnection exhaustion ``_eof``, DEFECT-001/002 counters,
and AUD-28 router/schema/DI parity.
"""

from collections import deque
import inspect
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from dashboard.dependencies import get_db
from dashboard.routers import processes as processes_router
from dashboard.routers import video_scenarios as video_scenarios_router
from dashboard.services.file_detection_replay import FileDetectionReplayProvider
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.matching import _gallery_snapshot
from intelligent_tracker.matching.session_gallery import SessionGalleryManager
from intelligent_tracker.matching.types import SessionEntity
from intelligent_tracker.memory.confidence import ConfidenceEngine
from intelligent_tracker.repositories.schema_manager import SCHEMA_VERSION
from intelligent_tracker.repositories.video_schema import compute_transcode_root
from intelligent_tracker.video.capture_worker import _step_capture_iteration
from intelligent_tracker.video.source import VideoSource
from intelligent_tracker.video.synthetic import SyntheticFrameGenerator


class TestStep1Session7PerfAndRtsp(unittest.TestCase):
    """Tests for Milestone 1 P0 perf, DB index, RTSP exhaustion, and audit fixes."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="it_s7_m1_")
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "test_s7.db")

    def test_replay_cache_ignores_unrelated_db_writes_and_avoids_double_ensure(self) -> None:
        db_reader, db_writer = TrackerDB(self.db_path), TrackerDB(self.db_path)
        self.addCleanup(db_reader.close)
        self.addCleanup(db_writer.close)
        dets = [{"frame": 0, "time": 0.0, "tracks": [{"id": 1, "bbox": [10, 10, 20, 40]}]}]
        db_writer.save_video_run("clip_a.mp4", {"total_frames": 2}, frame_detections=dets, source_fps=30.0, source_resolution=[640, 480], run_id="run_1", timestamp=1700000000.0)
        vs = type("VS", (), {"is_file": True, "source": "clip_a.mp4", "source_fps": 30.0})()
        provider = FileDetectionReplayProvider(db_reader, vs, revision_ttl_s=0.0)
        self.assertTrue(provider.ensure_loaded())
        self.assertEqual(provider._reload_count, 1)
        db_writer.index_timeline_event(event_type="alert", summary="unrelated write", timestamp=1700000001.0)
        eid = db_writer.add_entity("Alice", category="person")
        db_writer.upsert_entity_confidence(entity_id=eid, confidence=0.8, last_seen_at=1700000002.0)
        self.assertTrue(provider.ensure_loaded())
        self.assertEqual(provider._reload_count, 1)
        with patch.object(provider, "ensure_loaded", wraps=provider.ensure_loaded) as spy:
            step = provider.build_step_result(np.zeros((480, 640, 3), dtype=np.uint8), now=10.0, frame_seq=1)
        self.assertIsNotNone(step)
        self.assertEqual(spy.call_count, 1)
        dets2 = dets + [{"frame": 1, "time": 0.1, "tracks": [{"id": 2, "bbox": [50, 10, 20, 40]}]}]
        db_writer.save_video_run("clip_a.mp4", {"total_frames": 4}, frame_detections=dets2, source_fps=30.0, source_resolution=[640, 480], run_id="run_2", timestamp=1700000099.0)
        self.assertTrue(provider.ensure_loaded())
        self.assertEqual(provider._reload_count, 2)
        provider.invalidate()
        self.assertTrue(provider.ensure_loaded())
        self.assertEqual(provider._reload_count, 3)

    def test_schema_v9_creates_is_read_index_and_migrates_v8_db(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 9)
        db = TrackerDB(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.get_schema_version(), 9)
        assert db._conn is not None
        plan_rows = db._conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM world_timeline_events WHERE is_read = 0"
        ).fetchall()
        plan_text = " ".join(str(r[3]) for r in plan_rows)
        self.assertIn("USING", plan_text)
        self.assertIn("is_read", plan_text.lower())

        # Downgrade user_version to 8, drop index, insert row, and re-migrate
        row_id = db.index_timeline_event(event_type="alert", summary="keep me", timestamp=1700000005.0)
        db._conn.execute("DROP INDEX IF EXISTS idx_world_timeline_events_is_read;")
        db._conn.execute("PRAGMA user_version = 8;")
        db._conn.commit()
        db._init_schema()
        self.assertEqual(db.get_schema_version(), 9)
        idx_row = db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_world_timeline_events_is_read'"
        ).fetchone()
        self.assertIsNotNone(idx_row)
        kept = db._conn.execute("SELECT id, summary FROM world_timeline_events WHERE id=?", (row_id,)).fetchone()
        self.assertEqual(kept[1], "keep me")

    def test_confidence_engine_default_persist_interval_throttles_writes(self) -> None:
        db = TrackerDB(self.db_path)
        self.addCleanup(db.close)
        eid = db.add_entity("Bob", category="person")
        engine = ConfidenceEngine(db=db)
        self.assertEqual(engine.persist_interval, 5.0)
        with patch.object(db, "upsert_entity_confidence", wraps=db.upsert_entity_confidence) as spy:
            engine.record_observation(entity_id=eid, visual_similarity=0.7, timestamp=100.0)
            self.assertEqual(spy.call_count, 1)  # observation_count == 1 forced
            engine.record_observation(entity_id=eid, visual_similarity=0.8, timestamp=100.2)
            self.assertEqual(spy.call_count, 1)  # throttled inside 5.0s window
            engine.record_human_feedback(entity_id=eid, action="confirm", timestamp=100.3)
            self.assertEqual(spy.call_count, 2)  # feedback always forced

    def test_synthetic_background_cached_and_copy_isolated(self) -> None:
        gen = SyntheticFrameGenerator(width=320, height=240, fps=30)
        ok1, f1 = gen.read()
        self.assertTrue(ok1)
        assert f1 is not None and gen._bg_cache is not None
        cache_id = id(gen._bg_cache)
        bg_before = gen._bg_cache.copy()
        f1[:] = 255  # Mutate returned frame
        np.testing.assert_array_equal(gen._bg_cache, bg_before)
        ok2, _ = gen.read()
        self.assertTrue(ok2)
        self.assertEqual(id(gen._bg_cache), cache_id)

    def test_synthetic_bypasses_read_guard_and_rtsp_exhaustion_sets_eof(self) -> None:
        synth = VideoSource(source="synthetic", width=160, height=120, fps_limit=30)
        synth._cap = SyntheticFrameGenerator(width=160, height=120, fps=30)
        synth._running = True
        synth._first_frame_read = True
        fake_guard = MagicMock()
        ok, _, _, _ = _step_capture_iteration(synth, fake_guard, 30.0, 0.0, 0.0, 0, 0)
        self.assertTrue(ok)
        fake_guard.read.assert_not_called()

        rtsp = VideoSource(source="rtsp://example.invalid/stream", auto_reconnect=True, max_reconnect_attempts=2)
        rtsp._running = True
        keep, attempts = rtsp._handle_reconnection(2)
        self.assertFalse(keep)
        self.assertEqual(attempts, 2)
        self.assertFalse(rtsp._running)
        self.assertTrue(rtsp._eof)
        with patch.object(rtsp, "start") as start_spy:
            ret, frame = rtsp.read(timeout=0.05)
        self.assertFalse(ret)
        self.assertIsNone(frame)
        start_spy.assert_not_called()

    def test_empty_frame_exhaustion_sets_eof_and_bounds_clean_reopens(self) -> None:
        """Non-file stream returning empty frames after clean reopen stops at max_reconnect_attempts."""
        rtsp = VideoSource(
            source="rtsp://example.invalid/empty",
            auto_reconnect=True,
            reconnect_delay=0.0,
            max_reconnect_attempts=2,
        )
        rtsp._running = True
        rtsp._cap = MagicMock()
        rtsp._cap.isOpened.return_value = True
        rtsp._read_guard = MagicMock(is_reconnecting=False, last_read_timed_out=False)
        rtsp._read_guard.read.return_value = (False, None)
        reopen_calls = 0

        def fake_open() -> bool:
            nonlocal reopen_calls
            reopen_calls += 1
            rtsp._cap = MagicMock()
            rtsp._cap.isOpened.return_value = True
            return True

        with patch.object(rtsp, "_open_capture", side_effect=fake_open), \
                patch("intelligent_tracker.video.capture_worker.CameraDeviceHandler.safe_release"):
            rtsp._capture_worker()

        self.assertEqual(reopen_calls, 2)
        self.assertFalse(rtsp._running)
        self.assertTrue(rtsp._eof)
        self.assertIsNone(rtsp._queue.get_nowait())
        with patch.object(rtsp, "start") as start_spy:
            ret, frame = rtsp.read(timeout=0.05)
        self.assertFalse(ret)
        self.assertIsNone(frame)
        start_spy.assert_not_called()

        no_retry = VideoSource(source="rtsp://example.invalid/noretry", auto_reconnect=False, max_reconnect_attempts=5)
        no_retry._running = True
        keep, _, _ = no_retry._handle_empty_frame(0, 0)
        self.assertFalse(keep)
        self.assertFalse(no_retry._running)
        self.assertTrue(no_retry._eof)
        self.assertIsNone(no_retry._queue.get_nowait())

    def test_gallery_mismatch_warnings_and_counters(self) -> None:
        mgr = SessionGalleryManager()
        ent = SessionEntity(
            session_id=1, label="Person #1", category="person",
            feature_history=deque([np.ones(8, dtype=np.float32)], maxlen=5),
            first_seen=1.0, last_seen=1.0, last_centroid=(10.0, 10.0), assigned_track_ids=[1],
        )
        mgr.session_entities[1] = ent
        trk = type("T", (), {"track_id": 2, "label": "person", "class_id": 0, "centroid": (12.0, 12.0)})()
        with self.assertLogs("intelligent_tracker.matching.session_gallery", level="WARNING"):
            mgr._find_best_dormant_candidate(trk, np.ones(16, dtype=np.float32), 2.0, {})
        self.assertEqual(mgr.shape_mismatch_count, 1)

        before = _gallery_snapshot.SIGNATURE_MISMATCH_SKIP_COUNT
        sigs = [{"id": 99, "embedding": np.ones(8, dtype=np.float32), "crop_path": ""}]
        with self.assertLogs("intelligent_tracker.matching._gallery_snapshot", level="WARNING"):
            _gallery_snapshot.recompute_mismatched_from_sigs(MagicMock(), MagicMock(), 2560, sigs)
        self.assertEqual(_gallery_snapshot.SIGNATURE_MISMATCH_SKIP_COUNT, before + 1)

    def test_aud28_transcode_root_router_503_and_processes_di(self) -> None:
        for bad in ("..", ".", "video:..", "video:.", ""):
            self.assertEqual(compute_transcode_root(bad), "")
        self.assertEqual(compute_transcode_root("clip_01_h264.mp4"), "clip_01")

        app = FastAPI()
        app.include_router(video_scenarios_router.router)
        broken_db = MagicMock()
        broken_db.get_video_metadata.side_effect = RuntimeError("db down")
        broken_db.upsert_video_metadata.side_effect = RuntimeError("db down")
        app.dependency_overrides[get_db] = lambda: broken_db
        client = TestClient(app)
        self.assertEqual(client.get("/api/video-scenarios/clip_01.mp4").status_code, 503)
        self.assertEqual(client.put("/api/video-scenarios/clip_01.mp4", json={"zones": []}).status_code, 503)
        self.assertEqual(client.put("/api/videos/clip_01.mp4/metadata/hubs", json={"hubs": {}}).status_code, 503)

        sig = inspect.signature(processes_router.get_processes_snapshot)
        dep = sig.parameters["dvr_svc"].default
        self.assertIs(getattr(dep, "dependency", None), processes_router._resolve_dvr_service)

    def test_replay_tolerance_resets_from_base_across_reloads_and_invalidate(self) -> None:
        """Loading a sample_rate=1 run must not ratchet tolerance_s down for later runs."""
        db = TrackerDB(self.db_path)
        self.addCleanup(db.close)
        dets = [{"frame": 0, "time": 0.0, "tracks": [{"id": 1, "bbox": [10, 10, 20, 40]}]}]
        db.save_video_run(
            "tol.mp4", {"total_frames": 2}, config={"sample_rate": 1},
            frame_detections=dets, source_fps=30.0, source_resolution=[640, 480],
            run_id="r1", timestamp=1700000001.0,
        )
        vs = type("VS", (), {"is_file": True, "source": "tol.mp4", "source_fps": 30.0})()
        provider = FileDetectionReplayProvider(db, vs, tolerance_s=0.45, revision_ttl_s=0.0)
        self.assertTrue(provider.ensure_loaded())
        self.assertAlmostEqual(provider.tolerance_s, 0.08, places=4)

        provider.invalidate()
        self.assertAlmostEqual(provider.tolerance_s, 0.45, places=4)

        # Reload with sample_rate=1 -> 0.08, then revision-bump to sample_rate=10 without invalidate()
        self.assertTrue(provider.ensure_loaded())
        self.assertAlmostEqual(provider.tolerance_s, 0.08, places=4)
        db.save_video_run(
            "tol.mp4", {"total_frames": 2}, config={"sample_rate": 10},
            frame_detections=dets, source_fps=30.0, source_resolution=[640, 480],
            run_id="r2", timestamp=1700000002.0,
        )
        self.assertTrue(provider.ensure_loaded())
        self.assertAlmostEqual(provider.tolerance_s, (10 * 1.15) / 30.0, places=4)

        # Revision-bump to a run without sample_rate restores base tolerance_s (0.45)
        db.save_video_run(
            "tol.mp4", {"total_frames": 2}, config={},
            frame_detections=dets, source_fps=30.0, source_resolution=[640, 480],
            run_id="r3", timestamp=1700000003.0,
        )
        self.assertTrue(provider.ensure_loaded())
        self.assertAlmostEqual(provider.tolerance_s, 0.45, places=4)


if __name__ == "__main__":
    unittest.main()
