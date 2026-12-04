"""Unit & API tests for Step 3 Session 4 Milestone 1: Trails & Decoupled Recording Layers."""

import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import numpy as np

from dashboard.app import app
from dashboard.dependencies import get_camera_pool, get_stream_manager
from dashboard.schemas import CameraRecordStartRequest, CameraRecordStatusResponse, OverlayUpdateRequest
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.services.stream_telemetry import _extract_track_telemetry
from dashboard.services.stream_worker import StreamWorker
from dashboard.stream_manager import _default_overlays
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.pipeline.frame_processor import FrameStepResult


class _RecordingWriterStub:
    """In-memory writer stub recording written frames for raw-vs-annotated verification."""

    def __init__(self, path: str, fps: float = 20.0, resolution: tuple[int, int] = (96, 64), **kwargs) -> None:
        self.path, self.fps, self.resolution = path, fps, resolution
        self.is_open = True
        self.written_frames: list[np.ndarray] = []

    def write(self, frame: np.ndarray) -> bool:
        self.written_frames.append(frame.copy())
        return True

    def release(self) -> None:
        self.is_open = False

    def snapshot(self) -> dict:
        n = len(self.written_frames)
        return {
            "codec": "mp4v", "fps": self.fps, "width": self.resolution[0], "height": self.resolution[1],
            "frames_written": n, "elapsed_s": round(n / max(1.0, self.fps), 3), "size_bytes": 512,
        }


class _TrackStub:
    """Minimal track stub exposing to_dict() and history."""

    def __init__(self, tid: int, entity_id: int | None = None, history: list | None = None) -> None:
        self.id = tid
        self.bbox = [10, 12, 42, 56]
        self.centroid = (26.0, 34.0)
        self.velocity = (1.5, -0.5)
        self.label = "person"
        self.confidence = 0.91
        self.dwell_time = 2.4
        self.entity_id = entity_id
        self.entity_name = "Alice" if entity_id else None
        self.entity_category = "vip" if entity_id else None
        self.state = "confirmed"
        self.history = history if history is not None else [(20.0, 30.0, 1.0), (26.0, 34.0, 2.0)]

    def to_dict(self) -> dict:
        return {
            "track_id": self.id, "bbox": list(self.bbox), "entity_id": self.entity_id,
            "entity_name": self.entity_name, "category": self.entity_category or self.label,
            "confidence": self.confidence, "label": self.label,
        }


class TestDecoupledRecordingLayers(unittest.TestCase):
    """Verify 2x2 annotated x record_layers matrix and rich live_capture reports."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "tracker.db"))
        self.addCleanup(self.db.close)

    def _run_matrix_case(self, filename: str, *, annotated: bool, record_layers: bool):
        writers: list[_RecordingWriterStub] = []

        def _factory(*args, **kwargs):
            w = _RecordingWriterStub(*args, **kwargs)
            writers.append(w)
            return w

        ctrl = StreamRecordingController(
            "cam_01", output_dir=self.tmpdir.name, writer_factory=_factory,
            db_getter=lambda: self.db, auto_transcode=False,
        )
        start_status = ctrl.start(
            filename=filename, fps=20.0, resolution=(96, 64),
            annotated=annotated, record_layers=record_layers,
        )
        needs_ann = ctrl.needs_annotated_frames
        raw = np.full((64, 96, 3), 10, dtype=np.uint8)
        ann = np.full((64, 96, 3), 240, dtype=np.uint8)
        step = FrameStepResult(
            frame=raw, detections=[object()], tracks={1: _TrackStub(1, entity_id=7)},
            analytics={"zone_events": [{"event_type": "zone_entry", "zone": "lobby"}]},
            identifications=[SimpleNamespace(entity_id=7, entity_name="Alice", category="vip", confidence=0.92)],
            timestamp=100.0, fps=20.0, frame_count=1,
        )
        zones = [{"name": "lobby", "occupancy": 1, "is_breached": True, "polygon": [[0, 0], [50, 0], [50, 50]]}]
        tripwires = [{"name": "gate", "in_count": 2, "out_count": 1, "line": [[5, 5], [80, 5]]}]
        ctrl.write_frame(raw, ann if annotated else None, step_res=step, zones=zones, tripwires=tripwires)
        stop_meta = ctrl.stop()
        return start_status, needs_ann, writers[0], stop_meta

    def test_clean_video_with_canvas_layers(self) -> None:
        """annotated=False, record_layers=True writes raw frames and rich live_capture report."""
        start, needs_ann, writer, stop_meta = self._run_matrix_case("clean_layers.mp4", annotated=False, record_layers=True)
        self.assertFalse(start["annotated"])
        self.assertTrue(start["record_layers"])
        self.assertFalse(needs_ann)
        self.assertEqual(int(writer.written_frames[0][0, 0, 0]), 10)
        self.assertIn("report_run_id", stop_meta)
        runs = self.db.list_video_runs("clean_layers.mp4")
        self.assertEqual(len(runs), 1)
        rep = runs[0]["report"]
        self.assertEqual(rep["recording_layers"], {"annotated_video": False, "record_layers": True})
        self.assertEqual(len(rep["entities"]), 1)
        self.assertEqual(rep["entities"][0]["name"], "Alice")
        self.assertEqual(rep["entities"][0]["sighting_count"], 1)
        self.assertEqual(rep["zone_metrics"]["lobby"]["max_occupancy"], 1)
        self.assertEqual(rep["tripwire_counts"]["gate"], {"in": 2, "out": 1})
        self.assertEqual(len(rep["alerts"]), 1)
        stream = self.db.get_video_detection_stream("clean_layers.mp4")
        self.assertIsNotNone(stream)
        assert stream is not None
        self.assertEqual(stream["frame_detections"][0]["tracks"][0]["trail"], [[20.0, 30.0], [26.0, 34.0]])
        self.assertEqual(stream["frame_detections"][0]["zones"][0]["name"], "lobby")

    def test_burned_hud_only_skips_live_capture_persistence(self) -> None:
        """annotated=True, record_layers=False burns overlays into MP4 without persisting video_runs."""
        start, needs_ann, writer, stop_meta = self._run_matrix_case("burned_only.mp4", annotated=True, record_layers=False)
        self.assertTrue(start["annotated"])
        self.assertFalse(start["record_layers"])
        self.assertTrue(needs_ann)
        self.assertEqual(int(writer.written_frames[0][0, 0, 0]), 240)
        self.assertNotIn("report_run_id", stop_meta)
        self.assertEqual(self.db.list_video_runs("burned_only.mp4"), [])

    def test_burned_hud_and_layers_persists_both(self) -> None:
        """annotated=True, record_layers=True preserves backward-compatible full capture."""
        _, needs_ann, writer, stop_meta = self._run_matrix_case("both_layers.mp4", annotated=True, record_layers=True)
        self.assertTrue(needs_ann)
        self.assertEqual(int(writer.written_frames[0][0, 0, 0]), 240)
        self.assertIn("report_run_id", stop_meta)
        self.assertEqual(len(self.db.list_video_runs("both_layers.mp4")), 1)

    def test_raw_only_skips_annotated_and_persistence(self) -> None:
        """annotated=False, record_layers=False writes raw frames and skips live_capture run."""
        _, needs_ann, writer, stop_meta = self._run_matrix_case("raw_only.mp4", annotated=False, record_layers=False)
        self.assertFalse(needs_ann)
        self.assertEqual(int(writer.written_frames[0][0, 0, 0]), 10)
        self.assertNotIn("report_run_id", stop_meta)
        self.assertEqual(self.db.list_video_runs("raw_only.mp4"), [])


class TestWorkerTelemetryAndApiContracts(unittest.TestCase):
    """Verify StreamWorker raw-record optimization, telemetry trails, and REST API schemas."""

    def test_stream_worker_skips_annotated_encode_for_raw_recording(self) -> None:
        """StreamWorker skips _encode_annotated_frame when no annotated viewers and recorder needs raw only."""
        mgr = MagicMock()
        mgr.camera_id = "cam_01"
        mgr._lock = MagicMock()
        mgr._latest_raw_jpeg = b"raw-jpeg"
        mgr._latest_jpeg = b"ann-jpeg"
        mgr._processing_mode_service = None
        mgr.has_raw_subscribers = True
        mgr.has_annotated_subscribers = False
        mgr.analytics = None
        mgr._recording_controller = SimpleNamespace(
            is_recording=True, needs_annotated_frames=False, write_frame=MagicMock(),
        )
        worker = StreamWorker(mgr)
        enc_ann = MagicMock()
        setattr(worker, "_encode_raw_frame", MagicMock())
        setattr(worker, "_encode_annotated_frame", enc_ann)
        setattr(worker, "_build_telemetry", MagicMock(return_value={"camera_id": "cam_01"}))
        step = FrameStepResult(frame=np.zeros((48, 64, 3), dtype=np.uint8), timestamp=1.0, frame_count=1)
        worker._process_single_frame(step)
        enc_ann.assert_not_called()
        _, kwargs = mgr._recording_controller.write_frame.call_args
        self.assertEqual(kwargs.get("zones"), [])
        self.assertEqual(kwargs.get("tripwires"), [])

    def test_telemetry_emits_bounded_pixel_trail(self) -> None:
        """_extract_track_telemetry caps track trail to last 30 rounded [x, y] points."""
        long_hist = [(float(i) + 0.123, float(i * 2) + 0.456, float(i)) for i in range(45)]
        trk = _TrackStub(1, history=long_hist)
        hom = SimpleNamespace(track_to_ground=lambda _bbox: (1.2, 3.4))
        out = _extract_track_telemetry({1: trk}, hom)
        self.assertEqual(len(out), 1)
        self.assertEqual(len(out[0]["trail"]), 30)
        self.assertEqual(out[0]["trail"][0], [15.1, 30.5])
        self.assertEqual(out[0]["trail"][-1], [44.1, 88.5])

    def test_api_overlays_trails_and_record_layers_schema(self) -> None:
        """REST /overlays persists trails and /record/start forwards record_layers."""
        self.assertIn("trails", _default_overlays())
        self.assertFalse(_default_overlays()["trails"])
        self.assertTrue(CameraRecordStartRequest.model_validate({}).record_layers)
        self.assertTrue(CameraRecordStatusResponse(camera_id="c", is_recording=False, status="idle").record_layers)
        self.assertTrue(OverlayUpdateRequest.model_validate({"trails": True}).trails)

        overlays = dict(_default_overlays())
        mgr = MagicMock()
        mgr.camera_id = "cam_01"
        mgr.get_overlays.side_effect = lambda: dict(overlays)
        mgr.set_overlays.side_effect = lambda u: (overlays.update(u), dict(overlays))[1]
        mgr.start_recording.return_value = {
            "camera_id": "cam_01", "is_recording": True, "status": "recording",
            "annotated": False, "record_layers": True,
        }
        app.dependency_overrides[get_camera_pool] = lambda: None
        app.dependency_overrides[get_stream_manager] = lambda: mgr
        self.addCleanup(app.dependency_overrides.clear)
        client = TestClient(app)

        ov_res = client.post("/api/cameras/cam_01/overlays", json={"trails": True})
        self.assertEqual(ov_res.status_code, 200)
        self.assertTrue(ov_res.json()["overlays"]["trails"])

        rec_res = client.post("/api/cameras/cam_01/record/start", json={"annotated": False, "record_layers": True})
        self.assertEqual(rec_res.status_code, 200)
        self.assertFalse(rec_res.json()["annotated"])
        self.assertTrue(rec_res.json()["record_layers"])
        _, rec_kwargs = mgr.start_recording.call_args
        self.assertFalse(rec_kwargs["annotated"])
        self.assertTrue(rec_kwargs["record_layers"])


if __name__ == "__main__":
    unittest.main()
