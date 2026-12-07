"""Regression tests for Milestone 2 cross-module contracts and runtime traces (TRC-014, TRC-021)."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from fastapi.encoders import jsonable_encoder
import numpy as np

from dashboard.services.auth_service import AuthService, Role, normalize_role_value
from dashboard.services.review_gallery_coupling import get_entity_ground_truth_summary
from dashboard.services.stream_telemetry import build_stream_telemetry
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
from intelligent_tracker.video.writers import PipelineVideoWriter


class TestMilestone2ContractsAndTraces(unittest.TestCase):
    """Verify Role normalization, writer properties, ground-truth JSON encoding, and telemetry guards."""

    def test_normalize_role_value_handles_enum_and_string(self) -> None:
        self.assertEqual(normalize_role_value(Role.ADMIN), "ADMIN")
        self.assertEqual(normalize_role_value(Role.VIEW), "VIEW")
        self.assertEqual(normalize_role_value("admin"), "ADMIN")
        self.assertEqual(normalize_role_value(" view "), "VIEW")

        svc = AuthService()
        tok_enum = svc.create_session_token("alice", role=Role.ADMIN)
        tok_str = svc.create_session_token("bob", role="view")
        verified_enum = svc.verify_session_token(tok_enum)
        verified_str = svc.verify_session_token(tok_str)
        self.assertIsNotNone(verified_enum)
        self.assertIsNotNone(verified_str)
        assert verified_enum is not None and verified_str is not None
        self.assertEqual(verified_enum["role"], "ADMIN")
        self.assertEqual(verified_str["role"], "VIEW")

    def test_writer_dvr_dir_and_using_fallback_properties(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        root = Path(tmpdir.name)
        out_direct = root / "direct.mp4"
        direct = PipelineVideoWriter(out_direct, fps=10.0, resolution=(64, 48))
        self.addCleanup(direct.release)
        self.assertIsInstance(PipelineVideoWriter.using_fallback, property)
        self.assertFalse(direct.using_fallback)

        cfg = DvrRingConfig(
            dvr_id="dvr_prop_test",
            dvr_dir=root / ".dvr" / "dvr_prop_test",
            output_path=root / "dvr_out.mp4",
            fps=10.0,
            resolution=(64, 48),
            ffmpeg_bin="",
        )
        dvr_writer = RollingDvrWriter(cfg)
        self.addCleanup(dvr_writer.release)
        self.assertIsInstance(RollingDvrWriter.dvr_dir, property)
        self.assertEqual(dvr_writer.dvr_dir, cfg.dvr_dir)
        self.assertTrue(dvr_writer.using_fallback)

    def test_ground_truth_summary_strips_numpy_embeddings_for_jsonable_encoder(self) -> None:
        """TRC-021: GET /api/entities/{id}/ground-truth must not leak np.ndarray into jsonable_encoder."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = TrackerDB(db_path=str(Path(tmpdir.name) / "tracker.db"))
        self.addCleanup(db.close)
        entity_id = db.add_entity(name="Alice", category="person")
        vec = np.ones(16, dtype=np.float32)
        db.add_signature(entity_id=entity_id, embedding=vec, crop_path="", is_anchor=1)
        db.record_descriptor_version(entity_id=entity_id, embedding=vec, source="manual_enrollment", is_anchor=1)
        if hasattr(db, "add_negative_exemplar"):
            db.add_negative_exemplar(embedding=vec, entity_id=entity_id, label="Alice", source="review_dismiss")

        summary = get_entity_ground_truth_summary(db, entity_id)
        self.assertIsNotNone(summary)
        assert summary is not None
        encoded = jsonable_encoder(summary)
        self.assertEqual(encoded["counts"]["version_count"], 1)
        version_row = encoded["versions"][0]
        self.assertNotIn("embedding", version_row)
        self.assertNotIn("feature_vector", version_row)
        self.assertEqual(version_row["dim"], 16)

    def test_stream_telemetry_handles_none_homography_with_active_tracks(self) -> None:
        """TRC-014: build_stream_telemetry must guard homography=None for both calibration and tracks."""
        manager = SimpleNamespace(
            camera_id="cam_rec",
            homography=None,
            overlays={"bboxes": True},
            analytics=None,
            event_bus=None,
            is_armed=False,
        )
        track = SimpleNamespace(
            bbox=(10, 20, 50, 80),
            centroid=(30.0, 50.0),
            velocity=(1.0, 0.5),
            label="person",
            confidence=0.92,
            dwell_time=1.5,
            state="confirmed",
            missed_frames=0,
        )
        payload = build_stream_telemetry(
            manager,
            {1: track},
            curr_t=1700000000.0,
            measured_fps=15.0,
            shape=(480, 640, 3),
            frame_count=10,
        )
        self.assertFalse(payload["homography_calibrated"])
        self.assertEqual(len(payload["active_tracks"]), 1)
        self.assertEqual(payload["active_tracks"][0]["ground_pos"], [0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
