"""Unit and API tests for Step 3 clip provenance propagation and BEV pose/bounds."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dashboard.routers.scenarios import save_homography_route
from dashboard.schemas import HomographyCalibrationRequest
from dashboard.services.alerts_query_service import query_merged_events
from dashboard.services.recording_transcode_helper import get_active_recording_provenance
from dashboard.services.stream_recording import StreamRecordingController
from intelligent_tracker.analytics import AnalyticsEngine
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.events import EventBus
from intelligent_tracker.geometry import Tripwire, ZoneROI
from intelligent_tracker.homography import GroundPlaneHomography
from intelligent_tracker.matching._gallery_signals import emit_periodic_sighting
from intelligent_tracker.pipeline import FrameProcessor, PipelineBundle, PipelineConfig
from intelligent_tracker.pipeline.post_detection_governance import publish_id_events
from intelligent_tracker.scenarios import ScenarioManager
from intelligent_tracker.tracker import Track
from intelligent_tracker.world._bridge_helpers import is_camera_calibrated
from intelligent_tracker.world.coordinates import (
    GlobalCoordinateMapper,
    derive_pose_from_homography,
    sync_homography_to_world,
)
from intelligent_tracker.world.graph import WorldGraph
from intelligent_tracker.world.minimap import WorldTacticalMinimap
from intelligent_tracker.world.nodes import CameraNode, WorldEntity
from tests.test_step3_recording_provenance_and_studio_bev import _StubWriter


class TestStep3ClipProvenance(unittest.TestCase):
    """Tests for active recording provenance propagation into alerts and sightings."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def test_get_active_recording_provenance_and_frame_processor_propagation(self) -> None:
        """Active recording provenance propagates to FrameProcessor and clears cleanly on stop."""
        self.assertEqual(get_active_recording_provenance(None), (None, None))
        ctrl = StreamRecordingController(
            camera_id="cam_live", output_dir=self.tmpdir.name,
            writer_factory=lambda p, **kw: _StubWriter(p, codec="avc1", **kw), auto_transcode=False,
        )
        self.assertEqual(get_active_recording_provenance(ctrl), (None, None))
        ctrl.start(filename="live_prov.mp4")
        fn, started_at = get_active_recording_provenance(ctrl)
        self.assertEqual(fn, "live_prov.mp4")
        self.assertIsNotNone(started_at)

        matcher = SimpleNamespace(video_filename="", current_media_offset_sec=None)
        analytics = AnalyticsEngine(camera_id="cam_live", heatmap_enabled=False)
        proc = FrameProcessor(PipelineBundle(config=PipelineConfig(camera_id="cam_live"), analytics=analytics, gallery_matcher=matcher))
        frame = np.zeros((64, 64, 3), dtype=np.uint8)
        proc.set_recording_provenance(fn, started_at)
        proc.step(frame, timestamp=float(started_at) + 12.5)
        self.assertEqual((matcher.video_filename, analytics.video_filename), ("live_prov.mp4", "live_prov.mp4"))
        self.assertAlmostEqual(matcher.current_media_offset_sec, 12.5, places=2)

        ctrl.stop()
        proc.set_recording_provenance(*get_active_recording_provenance(ctrl))
        proc.step(frame, timestamp=float(started_at) + 15.0)
        self.assertEqual((matcher.video_filename, matcher.current_media_offset_sec), ("", None))

        off_m = SimpleNamespace(video_filename="offline_clip.mp4", current_media_offset_sec=42.0)
        FrameProcessor(PipelineBundle(config=PipelineConfig(camera_id="offline_video"), gallery_matcher=off_m)).step(frame, timestamp=1700000042.0)
        self.assertEqual((off_m.video_filename, off_m.current_media_offset_sec), ("offline_clip.mp4", 42.0))

    def test_live_recording_stamps_clip_provenance_on_alerts_sightings_and_bus_fallback(self) -> None:
        """Live zone/tripwire/capacity/pet/ID/restricted alerts and sightings carry clip provenance."""
        db, bus = TrackerDB(db_path=os.path.join(self.tmpdir.name, "prov.db")), EventBus()
        bus.start()
        self.addCleanup(db.close)
        self.addCleanup(bus.stop)
        eid = db.add_entity(name="Mallory", category="restricted")
        zone = ZoneROI(name="vault", polygon=[(0, 0), (100, 0), (100, 100), (0, 100)], capacity_limit=1)
        analytics = AnalyticsEngine(
            zones=[zone], tripwires=[Tripwire(line_segment=((50, 0), (50, 100)), name="gate")],
            heatmap_enabled=False, event_bus=bus, camera_id="cam_01", pet_whitelist={"pet"},
        )
        analytics.video_filename, analytics.current_media_offset_sec = "cam_live_rec.mp4", 14.25
        frame = np.zeros((120, 120, 3), dtype=np.uint8)
        t1 = Track(track_id=1, centroid=(20.0, 50.0), bbox=(10, 40, 20, 20), label="person")
        t2 = Track(track_id=2, centroid=(30.0, 50.0), bbox=(20, 40, 20, 20), label="dog")
        setattr(t2, "entity_category", "pet")
        analytics.update({1: t1}, timestamp=1700000010.0, current_frame=frame)
        t1.centroid = (80.0, 50.0)
        analytics.update({1: t1, 2: t2}, timestamp=1700000014.25, current_frame=frame)

        matcher = SimpleNamespace(
            db=db, fts_index=None, _last_sighting_time={}, sighting_interval=5.0,
            video_filename="cam_live_rec.mp4", current_media_offset_sec=14.25, camera_id="", run_id="", crops_dir=self.tmpdir.name,
        )
        bundle = PipelineBundle(config=PipelineConfig(camera_id="cam_01"), analytics=analytics, gallery_matcher=matcher, event_bus=bus)
        id_ev = SimpleNamespace(track_id=1, entity_id=eid, name="Mallory", category="restricted", similarity=0.92, zone_id="vault")
        publish_id_events(bundle, frame, {1: t1}, [id_ev], timestamp=1700000014.25)
        self.assertTrue(emit_periodic_sighting(
            matcher, entity_id=eid, name="Mallory", category="restricted", track=t1,
            confidence=0.92, source="cam_01", zone_id="vault", timestamp=1700000014.25, frame=frame,
        ))
        s0 = db.get_sightings(entity_id=eid)[0]
        self.assertEqual((s0["video_filename"], s0["camera_id"]), ("cam_live_rec.mp4", "cam_01"))
        self.assertAlmostEqual(s0["media_offset_sec"], 14.25, places=2)
        bus_items = query_merged_events(SimpleNamespace(event_bus=bus), db=None, limit=50)
        self.assertTrue({"zone_enter", "tripwire_cross", "occupancy_threshold", "pet_activity", "entity_identified", "restricted_entity_alert"} <= {e["event_type"] for e in bus_items})
        for ev in bus_items:
            self.assertEqual((ev.get("video_filename"), round(float(ev.get("media_offset_sec") or 0.0), 2)), ("cam_live_rec.mp4", 14.25))


class TestStep3Milestone3BevPoseAndBounds(unittest.TestCase):
    """Verify OBS-025/026 staggered cameras, entity calibrated bounds, and derived poses."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory(prefix="step3_m3_bev_")
        self.addCleanup(self.tmpdir.cleanup)

    def test_stagger_uncalibrated_cameras_and_exclude_raw_pixel_entities(self) -> None:
        """Uncalibrated cameras stagger into non-overlapping slots and raw-pixel entities skip bounds."""
        wg = WorldGraph()
        wg.register_camera(CameraNode(camera_id="cam_a", name="Cam A"))
        wg.register_camera(CameraNode(camera_id="cam_b", name="Cam B"))
        wg.upsert_entity(WorldEntity(
            world_entity_id="session:cam_a:1", name="RawPx",
            camera_tracks={"cam_a": 1}, global_xy=(960.0, 540.0),
        ))
        telemetry = WorldTacticalMinimap(wg).build_world_minimap_telemetry()
        cams = {c["camera_id"]: c for c in telemetry["cameras"]}
        pa, pb = cams["cam_a"]["world_pose"], cams["cam_b"]["world_pose"]
        self.assertNotEqual((pa["origin_x"], pa["origin_y"]), (pb["origin_x"], pb["origin_y"]))
        self.assertGreaterEqual(abs(pb["origin_x"] - pa["origin_x"]) + abs(pb["origin_y"] - pa["origin_y"]), 4.0)
        self.assertFalse(telemetry["entities"][0]["calibrated"])
        self.assertLess(telemetry["bounds"]["width_m"], 100.0)
        self.assertLess(telemetry["bounds"]["height_m"], 100.0)

    def test_derive_pose_from_homography_and_preserve_custom_pose(self) -> None:
        """sync_homography_to_world derives a default pose only when no custom pose exists."""
        mapper = GlobalCoordinateMapper()
        wg = WorldGraph(coordinate_mapper=mapper)
        homo = GroundPlaneHomography(
            src_points=[(0, 0), (100, 0), (100, 80), (0, 80)],
            metric_width=10.0, metric_height=8.0, camera_id="cam_cal",
        )
        derived = derive_pose_from_homography("cam_cal", homo)
        self.assertEqual((derived.origin_x, derived.origin_y, derived.yaw_deg), (5.0, 8.0, -90.0))

        sync_homography_to_world(wg, mapper, "cam_cal", homo)
        self.assertTrue(is_camera_calibrated("cam_cal", coordinate_mapper=mapper, world_graph=wg))
        pose_cal = mapper.get_pose("cam_cal")
        self.assertIsNotNone(pose_cal)
        self.assertEqual((pose_cal.origin_x, pose_cal.origin_y, pose_cal.yaw_deg), (5.0, 8.0, -90.0))

        wg.register_camera(CameraNode(camera_id="cam_custom", name="Custom", world_pose=(12.0, 4.0, 45.0)))
        sync_homography_to_world(wg, mapper, "cam_custom", homo)
        custom_node = wg.get_node("cam_custom", node_type="camera")
        self.assertEqual(tuple(custom_node.world_pose), (12.0, 4.0, 45.0))

    def test_post_homography_route_persists_derived_pose_only_when_missing(self) -> None:
        """POST /api/scenarios/homography persists derived CameraWorldPose without clobbering custom pose."""
        db = TrackerDB(db_path=os.path.join(self.tmpdir.name, "homo_pose.db"))
        self.addCleanup(db.close)
        sm = ScenarioManager(config_path=os.path.join(self.tmpdir.name, "scen.yaml"), db=db)
        req = HomographyCalibrationRequest(
            camera_id="cam_api",
            src_points=[[0, 0], [100, 0], [100, 80], [0, 80]],
            metric_width=10.0, metric_height=8.0,
        )
        fake_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        with patch("dashboard.routers.scenarios.get_active_stream_manager", return_value=None):
            res = asyncio.run(save_homography_route(req, fake_request, sm))
        self.assertEqual(res["status"], "success")
        saved = db.get_world_pose("cam_api")
        self.assertIsNotNone(saved)
        self.assertEqual((saved["origin_x"], saved["origin_y"], saved["yaw_deg"]), (5.0, 8.0, -90.0))

        db.save_world_pose("cam_api", 20.0, 30.0, 15.0, 1.0)
        with patch("dashboard.routers.scenarios.get_active_stream_manager", return_value=None):
            asyncio.run(save_homography_route(req, fake_request, sm))
        kept = db.get_world_pose("cam_api")
        self.assertEqual((kept["origin_x"], kept["origin_y"], kept["yaw_deg"]), (20.0, 30.0, 15.0))


if __name__ == "__main__":
    unittest.main()
