"""Backend unit tests for Session 6 Step 2: Studio P0 vision, World Map tripwires, and primed host CPU%."""

import unittest
from unittest.mock import MagicMock, patch

from dashboard.services.processing_mode_service import ProcessingModeService
from intelligent_tracker.homography import GroundPlaneHomography
from intelligent_tracker.lifecycle import StreamLifecycleManager
from intelligent_tracker.pipeline.analytics_scheduler import AnalyticsScheduler, PriorityTier
from intelligent_tracker.world.coordinates import GlobalCoordinateMapper
from intelligent_tracker.world.graph import WorldGraph
from intelligent_tracker.world.minimap import WorldTacticalMinimap
from intelligent_tracker.world.nodes import CameraNode, TripwireNode


class TestStep2Session6BackendContracts(unittest.TestCase):
    """Verify Studio vision/P0 scheduling, World Map tripwires, and primed psutil CPU%."""

    def test_studio_tab_keeps_focused_camera_awake_vision_and_p0(self) -> None:
        svc = ProcessingModeService(mode="focus_only", focused_camera_id="cam_1", active_tab="studio")
        self.assertFalse(svc.should_hibernate_camera("cam_1", subscriber_count=0))
        self.assertTrue(svc.should_hibernate_camera("cam_2", subscriber_count=0))
        self.assertTrue(svc.should_run_vision_step("cam_1"))
        self.assertFalse(svc.should_run_vision_step("cam_2"))

        sched = AnalyticsScheduler()
        res = sched.should_schedule_frame(
            "cam_1", mode="focus_only", is_focused=True, is_recording=False,
            is_armed=False, active_tab="studio", now=1.0,
        )
        self.assertTrue(res.should_run)
        self.assertEqual(res.priority_tier, PriorityTier.P0)
        self.assertGreaterEqual(res.target_fps, 8.0)

    def test_world_minimap_emits_projected_tripwires_and_renders(self) -> None:
        wg = WorldGraph()
        homo = GroundPlaneHomography(
            src_points=[(0.0, 0.0), (640.0, 0.0), (640.0, 480.0), (0.0, 480.0)],
            metric_width=10.0, metric_height=8.0,
        )
        mapper = GlobalCoordinateMapper()
        mapper.register_camera("cam_1", homography=homo)
        wg.register_camera(CameraNode(camera_id="cam_1", world_pose=(0.0, 0.0, 0.0)))
        wg.register_tripwire(
            TripwireNode(
                tripwire_id="gate_line", camera_id="cam_1", name="Gate Line",
                pt1=(100.0, 200.0), pt2=(500.0, 200.0), direction="in", crossing_count=3,
            )
        )
        mm = WorldTacticalMinimap(wg, coordinate_mapper=mapper)
        tel = mm.build_world_minimap_telemetry()
        self.assertEqual(tel["counts"]["tripwires"], 1)
        self.assertEqual(len(tel["tripwires"]), 1)
        self.assertEqual(tel["tripwires"][0]["name"], "Gate Line")
        self.assertEqual(len(tel["tripwires"][0]["global_line"]), 2)
        canvas = mm.render_world_minimap(canvas_size=(320, 240))
        self.assertEqual(canvas.shape, (240, 320, 3))

    def test_lifecycle_manager_primes_and_reuses_psutil_process(self) -> None:
        fake_proc = MagicMock()
        fake_proc.memory_info.return_value = MagicMock(rss=128 * 1024 * 1024)
        fake_proc.num_threads.return_value = 6
        fake_proc.cpu_percent.side_effect = [0.0, 23.4, 31.2]

        with patch("intelligent_tracker.lifecycle.psutil.Process", return_value=fake_proc) as ctor:
            mgr = StreamLifecycleManager(db=None, autostart_sampler=False)
            diag1 = mgr.get_diagnostics()
            diag2 = mgr.get_diagnostics()

        self.assertEqual(ctor.call_count, 1)
        self.assertAlmostEqual(diag1["cpu_percent"], 23.4)
        self.assertAlmostEqual(diag2["cpu_percent"], 31.2)


if __name__ == "__main__":
    unittest.main()
