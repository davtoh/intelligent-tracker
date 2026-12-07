"""Regression tests for hardware camera index shift, warmup drain, and hotplug recovery."""

import asyncio
import os
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from dashboard.routers.camera_diagnostics import (
    _probe_and_recover_released_device,
    _resolve_release_target,
    release_camera_device,
)
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.hardware_watcher import WATCHED_ERROR_CODES, HardwareWatcher
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.camera_probe_guard import (
    DEFAULT_CAMERA_PROBE_TIMEOUT_S,
    get_camera_probe_timeout_s,
)
from intelligent_tracker.video.source import VideoSource


class TestVideoSourcePhysicalBinding(unittest.TestCase):
    """Covers VideoSource logical source preservation and virtual index-shift rejection."""

    def test_reconnect_refuses_virtual_camera_at_shifted_index_zero(self) -> None:
        """When a 'real' webcam index 0 shifts to OBS Virtual Camera, _open_capture fails offline."""
        vs = VideoSource(source=0, logical_source="real", device_name="Logitech C920")
        infos = [{"index": 0, "name": "OBS Virtual Camera", "device_path": "", "is_virtual": True}]
        no_phys = ("real", {"status": "error", "error_code": "NO_PHYSICAL_CAMERA_AVAILABLE"})
        with (
            patch.object(CameraDeviceHandler, "get_device_infos", return_value=infos),
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=no_phys),
            patch.object(CameraDeviceHandler, "open_camera") as mock_open,
        ):
            opened = vs._open_capture()
        self.assertFalse(opened)
        self.assertFalse(vs.is_connected)
        mock_open.assert_not_called()

    def test_reconnect_reresolves_physical_camera_when_index_shifts(self) -> None:
        """When index 0 shifts to OBS Virtual Camera and physical cam moves to index 1, re-resolve."""
        vs = VideoSource(source=0, logical_source="real", device_name="Logitech C920")
        infos = [
            {"index": 0, "name": "OBS Virtual Camera", "device_path": "", "is_virtual": True},
            {"index": 1, "name": "Logitech C920", "device_path": "usb#1", "is_virtual": False},
        ]
        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        mock_cap.get.return_value = 0.0
        with (
            patch.object(CameraDeviceHandler, "get_device_infos", return_value=infos),
            patch(
                "intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source",
                return_value=(1, {"status": "ok", "is_virtual": False}),
            ),
            patch.object(CameraDeviceHandler, "open_camera", return_value=(mock_cap, "DSHOW")) as mock_open,
        ):
            opened = vs._open_capture()
        self.assertTrue(opened)
        self.assertEqual(vs.source, 1)
        mock_open.assert_called_once_with(1, width=None, height=None, test_read=False, require_physical=True)


class TestCameraDeviceWarmupAndGuard(unittest.TestCase):
    """Covers warmup black-frame draining, virtual rejection, and 15s probe timeout."""

    def test_open_camera_drains_black_warmup_frames_without_discarding_backend(self) -> None:
        """open_camera(test_read=True) drains black USB warmup frames before failing backend."""
        black = np.zeros((480, 640, 3), dtype=np.uint8)
        valid = np.full((480, 640, 3), 120, dtype=np.uint8)
        valid[10:60, 10:60] = 220

        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        mock_cap.getBackendName.return_value = "DSHOW"
        mock_cap.read.side_effect = [(True, black)] * 4 + [(True, valid)]

        with (
            patch("cv2.VideoCapture", return_value=mock_cap) as mock_vc,
            patch.object(CameraDeviceHandler, "get_preferred_backends", return_value=[cv2.CAP_DSHOW, cv2.CAP_MSMF]),
        ):
            cap, backend = CameraDeviceHandler.open_camera(0, test_read=True)

        self.assertIs(cap, mock_cap)
        self.assertEqual(backend, "DSHOW")
        self.assertEqual(mock_vc.call_count, 1)
        self.assertEqual(mock_cap.read.call_count, 5)

    def test_open_camera_require_physical_rejects_virtual_index(self) -> None:
        """open_camera(require_physical=True) never opens a virtual camera index."""
        infos = [{"index": 0, "name": "OBS Virtual Camera", "device_path": "", "is_virtual": True}]
        with (
            patch.object(CameraDeviceHandler, "get_device_infos", return_value=infos),
            patch("cv2.VideoCapture") as mock_vc,
        ):
            cap, backend = CameraDeviceHandler.open_camera(0, test_read=False, require_physical=True)
        self.assertIsNone(cap)
        self.assertEqual(backend, "VIRTUAL_REJECTED")
        mock_vc.assert_not_called()

    def test_default_camera_probe_timeout_raised_to_15s_and_overridable(self) -> None:
        """DEFAULT_CAMERA_PROBE_TIMEOUT_S is 15.0s and respects IT_CAMERA_PROBE_TIMEOUT_S."""
        self.assertEqual(DEFAULT_CAMERA_PROBE_TIMEOUT_S, 15.0)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IT_CAMERA_PROBE_TIMEOUT_S", None)
            self.assertEqual(get_camera_probe_timeout_s(), 15.0)
        with patch.dict(os.environ, {"IT_CAMERA_PROBE_TIMEOUT_S": "22.5"}):
            self.assertEqual(get_camera_probe_timeout_s(), 22.5)


class TestReleaseVirtualRejection(unittest.TestCase):
    """Covers POST /release rejecting virtual cameras on 'real'/'physical' channels."""

    def setUp(self) -> None:
        CameraHealthManager()._reports.clear()
        self.addCleanup(CameraHealthManager()._reports.clear)

    def test_resolve_release_target_skips_stale_virtual_live_index(self) -> None:
        """_resolve_release_target rejects stale _resolved_source=0 when index 0 is now virtual."""
        mgr = SimpleNamespace(_resolved_source=0, is_running=False)
        pool: Any = SimpleNamespace(get_stream=lambda _cid: mgr)
        infos = [{"index": 0, "name": "OBS Virtual Camera", "device_path": "", "is_virtual": True}]
        no_phys = ("real", {"status": "error", "error_code": "NO_PHYSICAL_CAMERA_AVAILABLE"})
        with (
            patch.object(CameraDeviceHandler, "get_device_infos", return_value=infos),
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=no_phys),
        ):
            target = _resolve_release_target(pool, "cam_real", "real", None)
        self.assertEqual(target, "real")

    def test_probe_and_recover_rejects_virtual_device_on_real_source(self) -> None:
        """_probe_and_recover_released_device never marks OBS Virtual Camera online for 'real'."""
        CameraHealthManager().set_error("cam_real", "Offline", error_code="NO_PHYSICAL_CAMERA_AVAILABLE")
        mgr = SimpleNamespace(is_running=True)
        pool: Any = SimpleNamespace(
            camera_configs={"cam_real": {"id": "cam_real", "source": "real", "enabled": True}},
            get_stream=lambda _cid: mgr,
            _coordinator=object(),
            save_cameras=lambda: None,
        )
        release_result: dict = {}
        virt_probe = {"index": 0, "name": "OBS Virtual Camera", "valid": True, "is_virtual": True, "fps": 30.0}
        with (
            patch("dashboard.routers.camera_diagnostics.CameraDeviceHandler.probe_device", return_value=virt_probe),
            patch("dashboard.services.camera_source_bootstrap.retry_camera_connection") as mock_retry,
        ):
            retry_res = asyncio.run(
                _probe_and_recover_released_device(
                    pool, "cam_real", "real", None, 0, release_result, CameraHealthManager()
                )
            )
        self.assertIsNone(retry_res)
        self.assertEqual(release_result["device_status"], "VIRTUAL_REJECTED")
        self.assertEqual(CameraHealthManager().get_health("cam_real").status, "error")
        mock_retry.assert_not_called()

    def test_release_endpoint_never_binds_virtual_camera_for_physical_source(self) -> None:
        """End-to-end POST /release on 'physical' skips virtual index 0 and keeps camera offline."""
        CameraHealthManager().set_error("cam_phys", "Offline", error_code="PROBE_TIMEOUT")
        pool: Any = SimpleNamespace(
            camera_configs={"cam_phys": {"id": "cam_phys", "source": "physical", "enabled": True}},
            get_stream=lambda _cid: None,
        )
        virt_meta = {"status": "ok", "is_virtual": True, "device_name": "OBS Virtual Camera"}
        with (
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=(0, virt_meta)),
            patch("intelligent_tracker.camera_tool.release_camera_by_index") as mock_release,
        ):
            res = asyncio.run(release_camera_device("cam_phys", pool=pool))
        self.assertEqual(res["resolved_source"], "physical")
        mock_release.assert_not_called()


class TestHardwareWatcherTimeoutAndBackoff(unittest.TestCase):
    """Covers PROBE_TIMEOUT watching and bounded retry backoff on warming-up hotplugs."""

    def setUp(self) -> None:
        self.pool = MagicMock()
        self.pool._lock = threading.RLock()
        self.pool.camera_configs = {"c1": {"enabled": True}}
        self.addCleanup(CameraHealthManager().set_online, "c1")

    def test_probe_timeout_is_watched_and_retries_with_backoff_until_online(self) -> None:
        """PROBE_TIMEOUT triggers attach retry and retries again after backoff if still warming up."""
        self.assertIn("PROBE_TIMEOUT", WATCHED_ERROR_CODES)
        CameraHealthManager().set_error("c1", "Warmup timeout", error_code="PROBE_TIMEOUT")
        devices = [{"name": "OBS Virtual Camera", "device_path": "obs"}]
        now = [100.0]
        attempts = [0]

        def retry_fn(_pool, cam_id: str) -> None:
            attempts[0] += 1
            if attempts[0] >= 2:
                CameraHealthManager().set_online(cam_id)

        watcher = HardwareWatcher(
            self.pool,
            poll_s=0.05,
            device_provider=lambda: list(devices),
            retry_fn=retry_fn,
            settle_delay_s=0.0,
            max_attach_retries=3,
            retry_backoff_s=5.0,
            clock=lambda: now[0],
        )
        self.assertEqual(watcher.tick(), [])  # baseline established
        devices.append({"name": "Logitech C920", "device_path": "usb#1"})
        self.assertEqual(watcher.tick(), ["c1"])  # first attach retry (still warming up -> stays PROBE_TIMEOUT)
        self.assertEqual(attempts[0], 1)

        now[0] = 102.0
        self.assertEqual(watcher.tick(), [])  # before backoff expires

        now[0] = 105.0
        self.assertEqual(watcher.tick(), ["c1"])  # backoff retry succeeds and marks online
        self.assertEqual(attempts[0], 2)

        now[0] = 200.0
        self.assertEqual(watcher.tick(), [])  # camera is online, watcher is idle


class TestWedgedDeviceLockAndBoundedScanTest(unittest.TestCase):
    """Covers wedged _device_lock deadlock immunity and bounded Scan/Test probes."""

    def test_video_file_open_bypasses_wedged_device_lock_and_hw_fails_fast(self) -> None:
        """Video files open without _device_lock; hardware open/probe fail fast when lock is wedged."""
        held = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with CameraDeviceHandler._device_lock:
                held.set()
                release.wait(timeout=5.0)

        t = threading.Thread(target=hold_lock, daemon=True)
        t.start()
        self.addCleanup(release.set)
        self.assertTrue(held.wait(timeout=2.0))

        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        with (
            patch("cv2.VideoCapture", return_value=mock_cap),
            patch("intelligent_tracker.camera_device_enum.bounded_device_lock.__defaults__", (0.05,)),
        ):
            cap, backend = CameraDeviceHandler.open_camera("data/videos/sample.mp4", test_read=False)
            self.assertIs(cap, mock_cap)
            self.assertEqual(backend, "DEFAULT")

            hw_cap, hw_backend = CameraDeviceHandler.open_camera(0, test_read=False)
            self.assertIsNone(hw_cap)
            self.assertEqual(hw_backend, "DEVICE_LOCKED")
            self.assertIsNone(CameraDeviceHandler.probe_device(0))

        release.set()
        t.join(timeout=2.0)

    def test_discover_and_test_camera_handle_probe_timeout_without_hanging(self) -> None:
        """Scan (/api/cameras/discover) and Test (/api/cameras/test) degrade cleanly on PROBE_TIMEOUT."""
        from dashboard.services.camera_diagnostics import probe_camera_test_request
        from dashboard.services.camera_route_helpers import discover_cameras_sync
        from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError

        with (
            patch("intelligent_tracker.camera_probe_guard.run_bounded_camera_probe", side_effect=CameraProbeTimeoutError("wedged")),
            patch("dashboard.services.camera_route_helpers.discover_all_cameras", return_value=[]),
        ):
            self.assertEqual(discover_cameras_sync(None, True, False, False), [])
            req = SimpleNamespace(source="real", preset=None, ip=None, device_name=None)
            res = probe_camera_test_request(req, pool=None)
            self.assertFalse(res["success"])
            self.assertEqual(res["error_code"], "PROBE_TIMEOUT")

    def test_open_camera_retries_dshow_and_rejects_unreadable_msmf_fallback(self) -> None:
        """DSHOW retries once after settle; unreadable MSMF fallback is rejected even when test_read=False."""
        dshow_fail, dshow_ok = MagicMock(), MagicMock()
        dshow_fail.isOpened.return_value = False
        dshow_ok.isOpened.return_value = True
        dshow_ok.getBackendName.return_value = "DSHOW"
        msmf_empty = MagicMock()
        msmf_empty.isOpened.return_value = True
        msmf_empty.read.return_value = (False, None)
        with (
            patch("intelligent_tracker.camera_device_enum.sys.platform", "win32"),
            patch.object(CameraDeviceHandler, "get_preferred_backends", return_value=[cv2.CAP_DSHOW, cv2.CAP_MSMF]),
            patch.object(CameraDeviceHandler, "safe_release"),
        ):
            with patch("cv2.VideoCapture", side_effect=[dshow_fail, dshow_ok]):
                cap, backend = CameraDeviceHandler.open_camera(0, test_read=False)
                self.assertIs(cap, dshow_ok)
                self.assertEqual(backend, "DSHOW")
            with patch("cv2.VideoCapture", side_effect=[dshow_fail, dshow_fail, msmf_empty]):
                cap2, backend2 = CameraDeviceHandler.open_camera(0, test_read=False)
                self.assertIsNone(cap2)
                self.assertEqual(backend2, "FAILED")
                msmf_empty.read.assert_called()

    def test_probe_source_readiness_skips_redundant_probe_after_auto_detect(self) -> None:
        """auto_detect already validated the frame; probe_source_readiness skips a second probe_device."""
        from dashboard.services.camera_source_bootstrap import probe_source_readiness

        auto_meta = {"resolved_by": "auto_detect", "device_name": "USB2.0 UVC PC Camera", "status": "ok"}
        with (
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=(0, auto_meta)),
            patch.object(CameraDeviceHandler, "probe_device") as mock_probe,
        ):
            resolved, meta = probe_source_readiness("real")
        self.assertEqual(resolved, 0)
        self.assertEqual(meta["device_name"], "USB2.0 UVC PC Camera")
        mock_probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
