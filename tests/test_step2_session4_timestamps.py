"""Backend unit and integration tests for Step 2 wall-clock timestamps (OBS-127)."""

from datetime import datetime
import os
import sqlite3
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from dashboard.routers.videos import _build_video_file_entry
from dashboard.services.recording_dvr_bridge import active_dvr_video_entries
from dashboard.services.stream_recording import StreamRecordingController
import dashboard.services.video_analytics_service as vas
import dashboard.services.video_report_store as vrs
from intelligent_tracker.batch import VideoIndexer
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.pipeline.frame_processor import FrameProcessor, FrameStepResult
from intelligent_tracker.video.recording_epoch import (
    parse_recording_filename_epoch,
    resolve_recording_epoch,
)


class _StubWriter:
    """In-memory video writer stub preserving StreamRecordingController contract."""

    def __init__(self, output_path: str, fps: float = 20.0, resolution: tuple[int, int] = (96, 64), **_kw: Any) -> None:
        self.output_path = output_path
        self.fps = float(fps)
        self.frames = 0
        self.is_open = True

    def write(self, _frame: np.ndarray) -> bool:
        self.frames += 1
        return True

    def release(self) -> None:
        self.is_open = False

    def snapshot(self) -> dict[str, Any]:
        return {"frames_written": self.frames, "elapsed_s": 0.1, "size_bytes": 512}


class _StubTrack:
    def __init__(self, track_id: int) -> None:
        self._data: dict[str, Any] = {"track_id": track_id, "bbox": [5, 5, 30, 40], "entity_id": 3, "label": "person"}

    def to_dict(self) -> dict[str, Any]:
        return dict(self._data)


def _write_dummy_mp4(path: str, frames: int = 3) -> str:
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 120))  # type: ignore[attr-defined]
    try:
        for _ in range(frames):
            writer.write(np.zeros((120, 160, 3), dtype=np.uint8))
    finally:
        writer.release()
    return path


class TestStep2WallClockTimestamps(unittest.TestCase):
    """Verify video_runs schema, epoch resolution, batch/live propagation, and /api/videos."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def test_fresh_and_legacy_video_runs_migration_adds_wall_clock_columns(self) -> None:
        """Fresh TrackerDB has wall-clock columns and legacy video_runs migrates idempotently."""
        fresh_db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "fresh.db"))
        self.addCleanup(fresh_db.close)
        assert fresh_db._conn is not None
        cols = {row[1] for row in fresh_db._conn.execute("PRAGMA table_info(video_runs);").fetchall()}
        self.assertTrue({"started_at", "base_epoch", "epoch_source"}.issubset(cols))

        legacy_path = os.path.join(self.tmpdir.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        conn.execute(
            "CREATE TABLE video_runs ("
            "run_id TEXT PRIMARY KEY, video_filename TEXT NOT NULL, base_filename TEXT NOT NULL, "
            "run_type TEXT NOT NULL DEFAULT 'batch', generated_at TEXT DEFAULT '', "
            "timestamp REAL NOT NULL DEFAULT 0.0, source_resolution TEXT, source_fps REAL, "
            "config_json TEXT DEFAULT '{}', metrics_json TEXT DEFAULT '{}', "
            "report_json TEXT DEFAULT '{}', frame_detections_json TEXT)"
        )
        conn.commit()
        conn.close()

        migrated_db = TrackerDB(db_path=legacy_path)
        self.addCleanup(migrated_db.close)
        assert migrated_db._conn is not None
        mcols = {row[1] for row in migrated_db._conn.execute("PRAGMA table_info(video_runs);").fetchall()}
        self.assertTrue({"started_at", "base_epoch", "epoch_source"}.issubset(mcols))

    def test_video_run_round_trip_and_coalesce_preservation(self) -> None:
        """save_video_run persists started_at/base_epoch/epoch_source and preserves on None re-upsert."""
        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "roundtrip.db"))
        self.addCleanup(db.close)

        saved = db.save_video_run(
            video_filename="cam_01_20261203_172208_abc123.mp4",
            report={"frames_processed": 5},
            frame_detections=[{"time": 0.0, "frame": 0, "tracks": []}],
            run_id="run_ts_01",
            started_at=1764799328.0,
            epoch_source="filename",
        )
        self.assertEqual(saved["started_at"], 1764799328.0)
        self.assertEqual(saved["base_epoch"], 1764799328.0)
        self.assertEqual(saved["epoch_source"], "filename")

        listed = db.list_video_runs("cam_01_20261203_172208_abc123.mp4")
        self.assertEqual(listed[0]["started_at"], 1764799328.0)
        stream = db.get_video_detection_stream("cam_01_20261203_172208_abc123.mp4", run_id="run_ts_01")
        assert stream is not None
        self.assertEqual(stream["started_at"], 1764799328.0)
        self.assertEqual(stream["base_epoch"], 1764799328.0)
        self.assertEqual(stream["epoch_source"], "filename")

        reupserted = db.save_video_run(
            video_filename="cam_01_20261203_172208_abc123.mp4",
            report={"frames_processed": 6},
            run_id="run_ts_01",
            started_at=None,
            base_epoch=None,
            epoch_source="",
        )
        self.assertEqual(reupserted["started_at"], 1764799328.0)
        self.assertEqual(reupserted["base_epoch"], 1764799328.0)
        self.assertEqual(reupserted["epoch_source"], "filename")

    def test_parse_and_resolve_recording_epoch_priority(self) -> None:
        """resolve_recording_epoch prefers live_capture, falls back to filename, else processing."""
        expected = datetime(2026, 12, 3, 17, 22, 8).timestamp()
        self.assertEqual(parse_recording_filename_epoch("cam_01_20261203_172208_abc123.mp4"), expected)
        self.assertEqual(parse_recording_filename_epoch("cam_01_20261203_172208_abc123_h264.mp4"), expected)
        self.assertIsNone(parse_recording_filename_epoch("arbitrary_upload.mp4"))
        self.assertIsNone(parse_recording_filename_epoch("bad_20269999_172208_abc.mp4"))

        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "resolve.db"))
        self.addCleanup(db.close)
        fname = "cam_01_20261203_172208_abc123.mp4"
        self.assertEqual(resolve_recording_epoch(fname, db=db), (expected, "filename"))
        self.assertEqual(resolve_recording_epoch("arbitrary_upload.mp4", db=db), (None, "processing"))

        db.save_video_run(
            video_filename=fname,
            report={"frames_processed": 2},
            run_type="live_capture",
            run_id="run_live_1",
            started_at=expected + 42.5,
            epoch_source="live_capture",
        )
        self.assertEqual(resolve_recording_epoch(fname, db=db), (expected + 42.5, "live_capture"))

    def test_video_indexer_uses_explicit_base_epoch(self) -> None:
        """VideoIndexer stamps explicit base_epoch + video_ts while keeping frame_detections relative."""
        vid_path = _write_dummy_mp4(os.path.join(self.tmpdir.name, "cam_01_20261203_172208_deadbe.mp4"))
        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "indexer.db"))
        self.addCleanup(db.close)
        indexer = VideoIndexer(
            db=db, detector_name="mock", reid_name="color", conf_threshold=0.95,
            video_filename=os.path.basename(vid_path),
        )
        explicit_epoch = 1764799328.0
        seen_ts: list[float] = []
        orig_step = FrameProcessor.step

        def _spy_step(proc_self: FrameProcessor, frame: np.ndarray, timestamp: float | None = None, **kw: Any) -> FrameStepResult:
            if proc_self.bundle.db is db and timestamp is not None:
                seen_ts.append(float(timestamp))
            return orig_step(proc_self, frame, timestamp=timestamp, **kw)

        with patch.object(FrameProcessor, "step", _spy_step):
            summary = indexer.process_video(vid_path, verbose=False, base_epoch=explicit_epoch)

        self.assertEqual(len(seen_ts), 3)
        self.assertAlmostEqual(seen_ts[0], explicit_epoch, delta=0.2)
        self.assertEqual(summary["base_epoch"], explicit_epoch)
        self.assertLess(summary["frame_detections"][0]["time"], 10.0)

    def test_run_sync_analytics_persists_filename_epoch(self) -> None:
        """run_sync_analytics resolves filename epoch and stores started_at/base_epoch/epoch_source."""
        fname = "cam_01_20261203_172208_deadbe.mp4"
        vid_path = _write_dummy_mp4(os.path.join(self.tmpdir.name, fname))
        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "sync.db"))
        self.addCleanup(db.close)
        with patch.object(vrs, "_resolve_db", return_value=(db, False)), patch.object(vas, "_resolve_db", return_value=db):
            sync_rep = vas.run_sync_analytics(
                fname, vid_path, {"detector": "mock", "sample_rate": 1, "confidence": 0.95, "classes": None},
            )
            saved = db.get_video_run(str(sync_rep["run_id"]))
            assert saved is not None
            self.assertEqual(saved["epoch_source"], "filename")
            self.assertEqual(saved["started_at"], parse_recording_filename_epoch(vid_path))
            self.assertEqual(saved["base_epoch"], saved["started_at"])

    def test_live_capture_persists_started_at_and_epoch_source(self) -> None:
        """Stopping StreamRecordingController saves started_at and epoch_source='live_capture'."""
        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "live.db"))
        self.addCleanup(db.close)
        ctrl = StreamRecordingController(
            "cam_01", output_dir=self.tmpdir.name, writer_factory=_StubWriter, db_getter=lambda: db
        )
        ctrl.start(filename="live_ts_clip.mp4", fps=20.0, resolution=(96, 64))
        frame = np.zeros((64, 96, 3), dtype=np.uint8)
        step = FrameStepResult(
            frame=frame, detections=[object()], tracks={1: _StubTrack(1)},
            identifications=[SimpleNamespace(entity_id=3)], timestamp=1764799328.0, fps=20.0, frame_count=1,
        )
        ctrl.write_frame(frame, frame, step_res=step)
        meta = ctrl.stop()

        runs = db.list_video_runs("live_ts_clip.mp4")
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(float(runs[0]["started_at"]), meta["started_at"], places=4)
        self.assertAlmostEqual(float(runs[0]["base_epoch"]), meta["started_at"], places=4)
        self.assertEqual(runs[0]["epoch_source"], "live_capture")

    def test_videos_list_helper_and_dvr_bridge_expose_recorded_at(self) -> None:
        """_build_video_file_entry and active_dvr_video_entries return recorded_at."""
        ts_name = "cam_01_20261203_172208_abc123.mp4"
        ts_path = os.path.join(self.tmpdir.name, ts_name)
        plain_path = os.path.join(self.tmpdir.name, "upload.mp4")
        for p in (ts_path, plain_path):
            with open(p, "wb") as handle:
                handle.write(b"0" * 1024)

        entry_ts = _build_video_file_entry(ts_path, ts_name, {"web_compatible": True, "width": 640, "height": 480})
        entry_plain = _build_video_file_entry(plain_path, "upload.mp4", {"web_compatible": True, "width": 640, "height": 480})
        self.assertEqual(entry_ts["recorded_at"], datetime(2026, 12, 3, 17, 22, 8).timestamp())
        self.assertIsNone(entry_plain["recorded_at"])

        mock_dvr = MagicMock()
        mock_dvr.list_sessions.return_value = [{
            "dvr_id": "dvr_1", "filename": "live.mp4", "started_at": 1764799328.5,
            "playlist_url": "/api/dvr/dvr_1/hls/index.m3u8", "camera_id": "cam_01",
            "ring_bytes": 2048, "duration_s": 4.0,
        }]
        dvr_entries = active_dvr_video_entries(dvr_service=mock_dvr)
        self.assertEqual(len(dvr_entries), 1)
        self.assertEqual(dvr_entries[0]["recorded_at"], 1764799328.5)
