#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Unit tests for bounded hardware camera probe timeouts and startup resilience."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.camera_source_bootstrap import bootstrap_camera_stream, probe_source_readiness
from intelligent_tracker.camera_probe_guard import (
    CameraProbeGuard,
    CameraProbeTimeoutError,
    is_hardware_camera_source,
    reset_camera_probe_guard,
)


class TestCameraProbeGuard(unittest.TestCase):
    """Verify hardware camera probes cannot hang startup or block shutdown."""

    def tearDown(self) -> None:
        reset_camera_probe_guard()

    def test_is_hardware_camera_source_classification(self) -> None:
        for src in (0, 2, "0", "real", "AUTO", "physical", "hardware", "webcam"):
            self.assertTrue(is_hardware_camera_source(src), f"Expected hardware for {src!r}")
        for src in ("synthetic", "rtsp://127.0.0.1:554/live", "data/video.mp4", True, False):
            self.assertFalse(is_hardware_camera_source(src), f"Expected non-hardware for {src!r}")

    def test_fast_probe_returns_value_and_propagates_errors(self) -> None:
        guard = CameraProbeGuard()
        self.assertEqual(guard.run(lambda x: x * 2, 21, timeout_s=1.0, label="fast"), 42)
        with self.assertRaises(ValueError):
            guard.run(lambda: (_ for _ in ()).throw(ValueError("boom")), timeout_s=1.0, label="err")

    def test_hung_probe_times_out_and_subsequent_probes_fail_fast(self) -> None:
        guard = CameraProbeGuard()
        unblock = threading.Event()
        self.addCleanup(unblock.set)

        def _hung() -> int:
            unblock.wait(timeout=5.0)
            return 0

        with self.assertRaises(CameraProbeTimeoutError) as ctx:
            guard.run(_hung, timeout_s=0.1, label="usb_0")
        self.assertIn("timed out", str(ctx.exception))
        self.assertTrue(guard.is_wedged())

        with self.assertRaises(CameraProbeTimeoutError) as ctx2:
            guard.run(lambda: 1, timeout_s=1.0, label="usb_1")
        self.assertIn("previous driver probe", str(ctx2.exception))

        unblock.set()

    def test_cancel_check_interrupts_probe_immediately(self) -> None:
        guard = CameraProbeGuard()
        unblock = threading.Event()
        self.addCleanup(unblock.set)

        with self.assertRaises(CameraProbeTimeoutError) as ctx:
            guard.run(
                lambda: unblock.wait(timeout=5.0),
                timeout_s=5.0,
                label="usb_cancel",
                cancel_check=lambda: True,
            )
        self.assertIn("cancelled during shutdown", str(ctx.exception))

    def test_bootstrap_marks_timed_out_hardware_camera_offline_without_hanging(self) -> None:
        unblock = threading.Event()
        self.addCleanup(unblock.set)

        resolver = MagicMock()

        def _stuck_resolve(*_args, **_kwargs):
            unblock.wait(timeout=5.0)
            return 0, {"status": "ok"}

        resolver.resolve_camera_source.side_effect = _stuck_resolve

        resolved, meta = probe_source_readiness(
            "real", device_name="USB Camera 2", resolver=resolver, probe_timeout_s=0.1
        )
        self.assertEqual(resolved, "real")
        self.assertEqual(meta["status"], "error")
        self.assertEqual(meta["error_code"], "PROBE_TIMEOUT")

        coordinator = MagicMock()
        coordinator.streams = {}
        coordinator.world_graph = None
        with patch("dashboard.services.camera_source_bootstrap.capture_runtime_exception") as mock_cap:
            mgr = bootstrap_camera_stream(
                coordinator,
                "usb_timeout_test",
                {"name": "USB Camera 2", "source": "real", "enabled": True},
                start=False,
                resolver=resolver,
            )
        self.assertIsNone(mgr)
        mock_cap.assert_called_once()
        self.assertIsInstance(mock_cap.call_args.args[0], CameraProbeTimeoutError)
        report = CameraHealthManager().get_health("usb_timeout_test")
        self.assertEqual(report.status, "error")
        self.assertEqual(report.error_code, "PROBE_TIMEOUT")
        self.assertIn("DirectShow/MSMF", report.suggested_action or "")


if __name__ == "__main__":
    unittest.main()
