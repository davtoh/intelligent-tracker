#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Unit Tests for Deep Hibernation & Leased Subscriber Registry.
Verifies zero-load hibernation, self-healing leased subscriber eviction,
and VideoSource pause/resume lifecycle without deadlocks.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import unittest
from unittest.mock import MagicMock, AsyncMock

from dashboard.services.stream_subscribers import StreamSubscriberRegistry
from intelligent_tracker.video import VideoSource
from dashboard.stream_manager import StreamManager


class TestVideoSourceHibernation(unittest.TestCase):
    """Verifies VideoSource pause/resume behavior."""

    def test_pause_and_resume_lifecycle(self):
        vs = VideoSource(source="synthetic", fps_limit=30, buffer_size=1)
        vs.start(wait_for_ready=True)

        self.assertFalse(vs.is_paused)

        # Pause capture
        vs.pause()
        self.assertTrue(vs.is_paused)

        # Resume capture
        vs.resume()
        self.assertFalse(vs.is_paused)

        # Verify frames continue flowing
        ret, frame = vs.read(timeout=2.0)
        self.assertTrue(ret)
        self.assertIsNotNone(frame)

        vs.stop()

    def test_stop_while_paused_does_not_deadlock(self):
        vs = VideoSource(source="synthetic", fps_limit=30, buffer_size=1)
        vs.start(wait_for_ready=True)

        vs.pause()
        self.assertTrue(vs.is_paused)

        # Stopping while paused should cleanly unblock worker and join
        vs.stop()
        self.assertFalse(vs.is_paused)

    def test_resume_clears_last_frame_time_preventing_fps_dip(self):
        """Resuming VideoSource from pause/hibernation clears _last_frame_time so measured_fps does not dip."""
        vs = VideoSource(source="synthetic", fps_limit=30)
        try:
            vs._record_fps_telemetry(100.0)
            vs._record_fps_telemetry(100.0 + 1.0 / 30.0)
            self.assertAlmostEqual(vs.measured_fps, 30.0, delta=0.5)
            vs.pause()
            vs.resume()
            self.assertIsNone(vs._last_frame_time)
            vs._record_fps_telemetry(250.0)
            vs._record_fps_telemetry(250.0 + 1.0 / 30.0)
            self.assertAlmostEqual(vs.measured_fps, 30.0, delta=0.5)
        finally:
            vs.stop()


class TestStreamManagerLeasedSubscribers(unittest.TestCase):
    """Verifies StreamManager leased subscriber registry and auto-pruning."""

    def setUp(self):
        self.sm = StreamManager(
            camera_id="test_cam",
            source_override="synthetic",
            custom_cfg={"detector": {"model": "mock"}, "tracker": {"type": "centroid"}},
        )

    def tearDown(self):
        if self.sm.is_running:
            self.sm.stop()

    def test_add_and_remove_subscriber(self):
        self.assertEqual(self.sm.subscriber_count, 0)

        token = self.sm.add_subscriber("client_abc")
        self.assertEqual(token, "client_abc")
        self.assertEqual(self.sm.subscriber_count, 1)

        self.sm.heartbeat_subscriber("client_abc")
        self.assertEqual(self.sm.subscriber_count, 1)

        rem = self.sm.remove_subscriber("client_abc")
        self.assertEqual(rem, 0)
        self.assertEqual(self.sm.subscriber_count, 0)

    def test_stale_subscriber_auto_pruning(self):
        self.sm.add_subscriber("stale_client")
        self.assertEqual(self.sm.subscriber_count, 1)

        # Artificially age the subscriber lease beyond 3.0s
        with self.sm._subscriber_lock:
            self.sm._subscribers["stale_client"] = time.monotonic() - 5.0

        # subscriber_count property must automatically prune expired lease
        count = self.sm.subscriber_count
        self.assertEqual(count, 0)
        with self.sm._subscriber_lock:
            self.assertNotIn("stale_client", self.sm._subscribers)

    def test_hibernation_state_transitions(self):
        self.sm.start()
        time.sleep(0.3)

        # Initially no subscribers -> should transition to hibernating
        # Let worker run one cycle
        time.sleep(0.5)
        self.assertTrue(self.sm.is_hibernating)
        if self.sm.video_source:
            self.assertTrue(self.sm.video_source.is_paused)

        # Client connects -> wakes up immediately
        token = self.sm.add_subscriber("active_viewer")
        time.sleep(0.4)
        self.assertFalse(self.sm.is_hibernating)
        if self.sm.video_source:
            self.assertFalse(self.sm.video_source.is_paused)

        # Client disconnects -> returns to hibernation
        self.sm.remove_subscriber(token)
        time.sleep(0.5)
        self.assertTrue(self.sm.is_hibernating)

    def test_stream_manager_dimensions_and_error_placeholder(self):
        """StreamManager must expose width and height properties and generate placeholder without AttributeError."""
        from dashboard.services.camera_diagnostics import CameraHealthManager

        self.assertEqual(self.sm.width, 640)
        self.assertEqual(self.sm.height, 480)

        # Generating error placeholder should succeed using stream dimensions
        CameraHealthManager().set_error(self.sm.camera_id, "Test file not found", error_code="FILE_NOT_FOUND")
        jpeg = CameraHealthManager().create_error_placeholder_jpeg(
            self.sm.camera_id, name=self.sm.name, width=self.sm.width, height=self.sm.height
        )
        self.assertIsInstance(jpeg, bytes)
        self.assertGreater(len(jpeg), 100)


class TestStreamSubscriberConcurrency(unittest.TestCase):
    """Verify thread-safe is_hibernating access across worker threads and asyncio."""

    def test_concurrent_hibernation_transitions_no_deadlock(self) -> None:
        resumes = 0
        resume_lock = threading.Lock()

        def _on_resume() -> None:
            nonlocal resumes
            with resume_lock:
                resumes += 1
            _ = registry.is_hibernating

        registry = StreamSubscriberRegistry(resume_callback=_on_resume, lease_ttl=0.05)

        def _worker(idx: int) -> None:
            for step in range(40):
                registry.is_hibernating = (step % 2 == 0)
                tok = registry.add_subscriber(f"sub_{idx}_{step}")
                _ = registry.is_hibernating
                _ = registry.subscriber_count
                registry.remove_subscriber(tok)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_worker, i) for i in range(6)]
            for fut in futures:
                fut.result(timeout=5.0)
        self.assertGreater(resumes, 0)
        self.assertIsInstance(registry.is_hibernating, bool)

    def test_concurrent_stream_worker_and_asyncio_hibernation_access(self) -> None:
        sm = StreamManager(
            camera_id="concurrent_hib_cam",
            source_override="synthetic",
            custom_cfg={"detector": {"model": "mock"}, "tracker": {"type": "centroid"}},
        )
        self.addCleanup(sm.stop)
        sm.start()

        async def _probe_async() -> list[bool]:
            seen = []
            for i in range(20):
                tok = sm.add_subscriber(f"async_sub_{i}")
                seen.append(sm.is_hibernating)
                await asyncio.sleep(0.01)
                sm.remove_subscriber(tok)
            return seen

        seen = asyncio.run(_probe_async())
        self.assertEqual(len(seen), 20)


if __name__ == "__main__":
    unittest.main()

