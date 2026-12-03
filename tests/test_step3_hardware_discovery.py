#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Step 3 Milestone 1 tests: cross-platform camera discovery, virtual filtering & test parity."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dashboard.schemas import CameraTestRequest
from dashboard.services.camera_diagnostics import (
    collect_active_usb_metadata,
    probe_camera_test_request,
)
from intelligent_tracker._win_dshow_enum import (
    enumerate_windows_devices,
    parse_ffmpeg_dshow_output,
)
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.camera_device_enum import (
    enumerate_darwin_devices,
    enumerate_linux_devices,
    is_virtual_camera_entry,
)
from intelligent_tracker.camera_resolver import CameraPathResolver
from intelligent_tracker.discovery.usb import find_physical_cameras

REPO_ROOT = Path(__file__).resolve().parents[1]
HAS_NODE = shutil.which("node") is not None

_MOCK_WIN_DEVS = [
    {
        "index": 0,
        "name": "USB2.0 UVC PC Camera",
        "device_path": r"@device:pnp:\\?\usb#vid_1bcf&pid_2c99#mi_00",
        "is_virtual": False,
        "backend": "DirectShow",
    },
    {
        "index": 1,
        "name": "OBS Virtual Camera",
        "device_path": r"@device:sw:{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{A3FCE0F5}",
        "is_virtual": True,
        "backend": "DirectShow",
    },
    {
        "index": 2,
        "name": "GoPro Webcam",
        "device_path": r"@device:sw:{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{FDB60968}",
        "is_virtual": True,
        "backend": "DirectShow",
    },
]


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed ({proc.returncode}): {proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestWindowsDirectShowEnumeration(unittest.TestCase):
    """Verify DirectShow COM/ffmpeg order and moniker-based virtual classification."""

    def test_ffmpeg_dshow_parser_order_and_virtual_flags(self) -> None:
        sample = "\n".join([
            '[dshow @ 000] "USB2.0 UVC PC Camera" (video)',
            r'[dshow @ 000]   Alternative name "@device_pnp_\\?\usb#vid_1bcf&pid_2c99"',
            '[dshow @ 000] "OBS Virtual Camera" (video)',
            r'[dshow @ 000]   Alternative name "@device_sw_{860BB310}\{A3FCE0F5}"',
            '[dshow @ 000] "GoPro Webcam" (video)',
            r'[dshow @ 000]   Alternative name "@device_sw_{860BB310}\{FDB60968}"',
            '[dshow @ 000] "Microphone (USB Audio)" (audio)',
        ])
        parsed = parse_ffmpeg_dshow_output(sample)
        self.assertEqual([d["name"] for d in parsed], [
            "USB2.0 UVC PC Camera", "OBS Virtual Camera", "GoPro Webcam",
        ])
        self.assertEqual([d["index"] for d in parsed], [0, 1, 2])
        self.assertEqual([d["is_virtual"] for d in parsed], [False, True, True])
        self.assertTrue(all(d["backend"] == "DirectShow" for d in parsed))

    def test_virtual_moniker_and_keyword_classification(self) -> None:
        self.assertTrue(is_virtual_camera_entry("Unknown Cam", r"@device_sw_{123}"))
        self.assertTrue(is_virtual_camera_entry("Unknown Cam", r"@device:sw:{123}"))
        self.assertTrue(is_virtual_camera_entry("GoPro Webcam"))
        self.assertTrue(is_virtual_camera_entry("NVIDIA Broadcast"))
        self.assertFalse(is_virtual_camera_entry("USB2.0 UVC PC Camera", r"@device:pnp:\\?\usb"))

    def test_windows_enumerator_prefers_com_then_ffmpeg_fallback(self) -> None:
        with (
            patch("intelligent_tracker._win_dshow_enum.enumerate_dshow_com", return_value=None),
            patch("intelligent_tracker._win_dshow_enum.enumerate_dshow_ffmpeg", return_value=_MOCK_WIN_DEVS),
        ):
            devs = enumerate_windows_devices()
        self.assertEqual(len(devs), 3)
        self.assertEqual(devs[0]["name"], "USB2.0 UVC PC Camera")


class TestCrossPlatformParity(unittest.TestCase):
    """Verify Linux V4L2 numeric sort/metadata filter and macOS AVFoundation duplicate parity."""

    def test_linux_v4l2_numeric_sort_metadata_filter_and_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def _mk(dev: str, name: str, idx: str | None = "0", uevent: str = "") -> None:
                d = Path(tmp) / dev
                d.mkdir()
                (d / "name").write_text(name + "\n", encoding="utf-8")
                if idx is not None:
                    (d / "index").write_text(idx + "\n", encoding="utf-8")
                if uevent:
                    (d / "device").mkdir()
                    (d / "device" / "uevent").write_text(uevent, encoding="utf-8")

            _mk("video10", "Dummy Loopback", "0", "DRIVER=v4l2loopback\n")
            _mk("video2", "Logitech C920", "0", "DRIVER=uvcvideo\n")
            _mk("video1", "Integrated Camera Metadata", "1")
            _mk("video0", "Integrated Camera", "0", "DRIVER=uvcvideo\n")

            devs = enumerate_linux_devices(sysfs_root=tmp)
        self.assertEqual([d["index"] for d in devs], [0, 2, 10])
        self.assertEqual([d["name"] for d in devs], [
            "Integrated Camera", "Logitech C920", "Dummy Loopback",
        ])
        self.assertEqual([d["is_virtual"] for d in devs], [False, False, True])
        self.assertTrue(all(d["backend"] == "V4L2" for d in devs))

    def test_darwin_preserves_duplicate_models_and_avfoundation_backend(self) -> None:
        payload = {
            "SPCameraDataType": [
                {"_name": "Logitech C920", "spcamera_unique-id": "usb-1"},
                {"_name": "Logitech C920", "spcamera_unique-id": "usb-2"},
                {"_name": "OBS Virtual Camera", "spcamera_unique-id": "obs-virt"},
            ]
        }
        fake_proc = SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch("intelligent_tracker.camera_device_enum.subprocess.run", return_value=fake_proc):
            devs = enumerate_darwin_devices()
        self.assertEqual([d["name"] for d in devs], ["Logitech C920", "Logitech C920", "OBS Virtual Camera"])
        self.assertEqual([d["index"] for d in devs], [0, 1, 2])
        self.assertEqual([d["is_virtual"] for d in devs], [False, False, True])
        self.assertTrue(all(d["backend"] == "AVFoundation" for d in devs))

    def test_usb_discovery_uses_avfoundation_on_darwin_and_tags_virtual(self) -> None:
        fake_usb = [
            {"index": 0, "name": "OBS Virtual Camera", "device_path": "@device_sw_1", "is_virtual": True, "valid": True},
        ]
        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(CameraDeviceHandler, "discover_usb_cameras", return_value=fake_usb),
        ):
            cams = find_physical_cameras(max_devices=2)
        self.assertEqual(len(cams), 1)
        self.assertEqual(cams[0].type, "virtual")
        self.assertEqual(cams[0].details["backend"], "AVFoundation")
        self.assertTrue(cams[0].details["is_virtual"])


class TestHardwareResolutionAndDiagnostics(unittest.TestCase):
    """Verify OBS-079, OBS-080, OBS-081, OBS-082 resolution and diagnostics contracts."""

    def test_unplugged_physical_camera_rejects_real_cam_without_virtual_fallback(self) -> None:
        virtual_only = [
            {"index": 0, "name": "OBS Virtual Camera", "device_path": "@device:sw:1", "is_virtual": True, "backend": "DirectShow"},
            {"index": 1, "name": "GoPro Webcam", "device_path": "@device:sw:2", "is_virtual": True, "backend": "DirectShow"},
        ]
        with (
            patch.object(CameraDeviceHandler, "get_device_infos", return_value=virtual_only),
            patch.object(CameraDeviceHandler, "probe_device", side_effect=lambda i: {**virtual_only[i], "valid": True} if i < 2 else None),
        ):
            src, meta = CameraPathResolver.resolve_camera_source("real")
            self.assertEqual(meta["status"], "error")
            self.assertEqual(meta["error_code"], "NO_PHYSICAL_CAMERA_AVAILABLE")
            self.assertEqual(src, "")

            res = probe_camera_test_request(CameraTestRequest(source="real"))
            self.assertFalse(res["success"])
            self.assertEqual(res["error_code"], "NO_PHYSICAL_CAMERA_AVAILABLE")

    def test_busy_active_physical_camera_returns_snapshot_or_explicit_in_use(self) -> None:
        mgr_live = SimpleNamespace(
            is_running=True, _resolved_source=0, _backend="DirectShow",
            video_source=SimpleNamespace(source=0),
            get_latest_frame_jpeg=lambda: b"\xff\xd8\xff",
            get_latest_telemetry=lambda: {"width": 1280, "height": 720, "fps": 30.0},
        )
        pool = SimpleNamespace(
            _lock=threading.RLock(),
            streams={"usb_0": mgr_live},
            camera_configs={"usb_0": {"source": "0", "name": "My Renamed Cam", "device_name": "USB2.0 UVC PC Camera"}},
            get_active_usb_indices=lambda: {0},
        )
        with patch.object(CameraDeviceHandler, "get_device_infos", return_value=_MOCK_WIN_DEVS):
            res_live = probe_camera_test_request(CameraTestRequest(source="real"), pool=pool)
            self.assertTrue(res_live["success"])
            self.assertTrue(res_live["in_use"])
            self.assertEqual(res_live["active_stream_id"], "usb_0")
            self.assertEqual(res_live["device_name"], "USB2.0 UVC PC Camera")

            mgr_live.get_latest_frame_jpeg = lambda: None
            res_warming = probe_camera_test_request(CameraTestRequest(source="0"), pool=pool)
            self.assertFalse(res_warming["success"])
            self.assertTrue(res_warming["in_use"])
            self.assertEqual(res_warming["error_code"], "DEVICE_IN_USE")

    def test_renamed_display_label_preserves_hardware_device_name_on_rescan(self) -> None:
        mgr = SimpleNamespace(is_running=True, _resolved_source=0, _backend="DirectShow", video_source=SimpleNamespace(source=0))
        pool = SimpleNamespace(
            _lock=threading.RLock(),
            streams={"usb_0": mgr},
            list_cameras=lambda: [{"id": "usb_0", "name": "Front Lobby Renamed", "source": "0", "resolution": "1280x720", "fps": 30.0}],
        )
        with patch.object(CameraDeviceHandler, "get_device_infos", return_value=_MOCK_WIN_DEVS):
            meta = collect_active_usb_metadata(pool, {0})
        self.assertEqual(meta[0]["device_name"], "USB2.0 UVC PC Camera")
        self.assertFalse(meta[0]["is_virtual"])


class TestCameraDiscoveryUiBadges(unittest.TestCase):
    """Verify camera_discovery.js renders VIRTUAL badge (not USB) and clean error states."""

    @unittest.skipUnless(HAS_NODE, "Node.js required for camera_discovery.js test")
    def test_virtual_badge_replaces_usb_and_preview_handles_in_use_and_no_physical(self) -> None:
        js_src = (REPO_ROOT / "dashboard/static/js/camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const listEl = {{ innerHTML: '', querySelectorAll: () => [] }};
const imgEl = {{ src: '', style: {{ display: '' }} }}, metaEl = {{ innerHTML: '', textContent: '' }}, srcEl = {{ value: 'real', dataset: {{}} }};
let nextResp = {{ success: false, error_code: 'NO_PHYSICAL_CAMERA_AVAILABLE', error: 'No physical hardware camera available' }};
const byId = {{ 'discovered-devices-list': listEl, 'btn-scan-devices': {{}}, 'test-preview-img': imgEl, 'test-preview-meta': metaEl, 'cam-source-input': srcEl }};
const sandbox = {{
  window: {{}}, console, document: {{ getElementById: (id) => byId[id] || null }},
  fetch: async (url) => url === '/api/cameras/discover'
    ? {{ json: async () => [
        {{ id: 'usb_0', name: 'OBS Virtual Camera', source: 0, type: 'virtual', details: {{ is_virtual: true, device_name: 'OBS Virtual Camera' }} }},
        {{ id: 'usb_1', name: 'USB2.0 UVC PC Camera', source: 1, type: 'usb', details: {{ is_virtual: false, device_name: 'USB2.0 UVC PC Camera' }} }},
      ] }}
    : {{ json: async () => nextResp }},
}};
vm.createContext(sandbox);
vm.runInContext({json.dumps(js_src)}, sandbox);
(async () => {{
  await sandbox.window.CameraDiscovery.scanDevices();
  const cardsHtml = listEl.innerHTML;
  await sandbox.window.CameraDiscovery.testConnection();
  const noPhysHtml = metaEl.innerHTML;
  nextResp = {{ success: false, in_use: true, error_code: 'DEVICE_IN_USE', error: 'Camera busy on usb_0' }};
  await sandbox.window.CameraDiscovery.testConnection();
  console.log(JSON.stringify({{ cardsHtml, noPhysHtml, inUseHtml: metaEl.innerHTML }}));
}})();
"""
        out = _run_node(script)
        self.assertIn("VIRTUAL", out["cardsHtml"])
        self.assertEqual(out["cardsHtml"].count("badge-usb"), 1)
        self.assertIn("No Physical Camera", out["noPhysHtml"])
        self.assertIn("In Use", out["inUseHtml"])


if __name__ == "__main__":
    unittest.main()
