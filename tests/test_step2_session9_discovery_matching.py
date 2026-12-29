"""Unit, TestClient, and Node VM tests for Session 9 Step 2 Milestone 1 discovery matching."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.camera_pool import CameraPool
from dashboard.dependencies import bind_app_state, clear_app_state
from dashboard.services.camera_discovery_match import (
    annotate_discovered_cameras,
    extract_normalized_endpoint,
)
from intelligent_tracker.discovery.types import DiscoveredCamera

REPO_ROOT = Path(__file__).resolve().parent.parent
CSS_DIR = REPO_ROOT / "dashboard" / "static" / "css"
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"
HAS_NODE = shutil.which("node") is not None


def _run_node(js_body: str) -> dict:
    proc = subprocess.run(
        ["node", "-"],
        input=js_body,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _make_pool_stub(configs: dict, streams: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        _lock=threading.RLock(),
        camera_configs=configs,
        streams=streams or {},
    )


class TestExtractNormalizedEndpoint(unittest.TestCase):
    """Verify normalized (host, port) parsing across schemes, credentials, paths, and IPv6."""

    def test_ignores_credentials_paths_and_normalizes_default_ports(self) -> None:
        self.assertEqual(
            extract_normalized_endpoint("rtsp://admin:s3cr3t@192.168.1.10/Streaming/Channels/101"),
            ("192.168.1.10", 554),
        )
        self.assertEqual(
            extract_normalized_endpoint("RTSP://viewer:p@ss:1@192.168.1.10:554/stream2?foo=1"),
            ("192.168.1.10", 554),
        )
        self.assertEqual(
            extract_normalized_endpoint("rtsp://CAM.LOCAL:8554/live"),
            ("cam.local", 8554),
        )

    def test_supports_all_schemes_and_ipv6_brackets(self) -> None:
        self.assertEqual(extract_normalized_endpoint("rtsps://10.0.0.1/s"), ("10.0.0.1", 322))
        self.assertEqual(extract_normalized_endpoint("http://u:p@10.0.0.2/mjpg"), ("10.0.0.2", 80))
        self.assertEqual(extract_normalized_endpoint("https://10.0.0.3/cam"), ("10.0.0.3", 443))
        self.assertEqual(extract_normalized_endpoint("rtmp://10.0.0.4/app"), ("10.0.0.4", 1935))
        self.assertEqual(extract_normalized_endpoint("rtmps://10.0.0.5/app"), ("10.0.0.5", 443))
        self.assertEqual(extract_normalized_endpoint("rtsp://[FE80::1]/live"), ("fe80::1", 554))
        self.assertEqual(extract_normalized_endpoint("rtsp://admin:pw@[::1]:8554/s1"), ("::1", 8554))

    def test_rejects_non_network_and_malformed_sources(self) -> None:
        for bad in (None, 0, True, "", "real", "synthetic", "ftp://10.0.0.1/x", "rtsp://host:notaport/s"):
            self.assertIsNone(extract_normalized_endpoint(bad), f"Expected None for {bad!r}")


class TestAnnotateDiscoveredCameras(unittest.TestCase):
    """Verify matching by endpoint, USB index, _resolved_source, device_name, and synthetic."""

    def test_matches_rtsp_by_normalized_host_and_port_only(self) -> None:
        pool = _make_pool_stub({
            "cam_gate": {
                "name": "Front Gate",
                "source": "rtsp://admin:secret@192.168.1.25/Streaming/Channels/101",
                "type": "rtsp",
            },
            "cam_alt": {"name": "Alt Port", "source": "rtsp://[::1]:8554/main", "type": "rtsp"},
        })
        devices = [
            {"id": "onvif_1", "name": "Gate ONVIF", "source": "rtsp://192.168.1.25:554/stream2", "type": "onvif"},
            {"id": "onvif_2", "name": "IPv6 Cam", "source": "rtsp://user:pw@[::1]:8554/sub", "type": "onvif"},
            {"id": "onvif_3", "name": "Different Port", "source": "rtsp://192.168.1.25:8554/live", "type": "onvif"},
        ]
        res = annotate_discovered_cameras(devices, pool)
        self.assertEqual((res[0]["already_added"], res[0]["matched_camera_id"], res[0]["matched_camera_name"]), (True, "cam_gate", "Front Gate"))
        self.assertEqual((res[1]["already_added"], res[1]["matched_camera_id"]), (True, "cam_alt"))
        self.assertEqual((res[2]["already_added"], res[2]["matched_camera_id"], res[2]["matched_camera_name"]), (False, None, None))

    def test_matches_usb_index_resolved_real_source_and_device_name(self) -> None:
        real_mgr = SimpleNamespace(_resolved_source=1, source_override="real", video_source=None)
        pool = _make_pool_stub(
            {
                "cam_zero": {"name": "Desk Cam", "source": 0, "type": "usb"},
                "cam_real": {"name": "Real Webcam", "source": "real", "type": "usb"},
                "cam_shifted": {"name": "Named Cam", "source": "9", "type": "usb", "device_name": "Logitech C920"},
            },
            streams={"cam_real": real_mgr},
        )
        devices = [
            {"id": "usb_0", "name": "USB 0", "source": 0, "type": "usb"},
            {"id": "usb_1", "name": "USB 1", "source": 1, "type": "usb"},
            {"id": "usb_2", "name": "Shifted", "source": 2, "type": "usb", "details": {"device_name": "logitech c920"}},
            {"id": "usb_3", "name": "New USB", "source": 3, "type": "usb", "details": {"device_name": "Other"}},
        ]
        res = annotate_discovered_cameras(devices, pool)
        self.assertEqual([r["matched_camera_id"] for r in res], ["cam_zero", "cam_real", "cam_shifted", None])
        self.assertEqual([r["already_added"] for r in res], [True, True, True, False])

    def test_matches_synthetic_and_handles_none_pool_or_bool_source(self) -> None:
        pool = _make_pool_stub({"cam_syn": {"name": "Sim Feed", "source": "synthetic", "type": "synthetic"}})
        devices: list[dict[str, Any]] = [
            {"id": "syn", "name": "Synthetic", "source": "synthetic", "type": "synthetic"},
            {"id": "bool_dev", "name": "Bool", "source": True, "type": "usb"},
            {"id": "docker_notice", "name": "Docker Notice", "source": "synthetic", "type": "synthetic"},
        ]
        res = annotate_discovered_cameras(devices, pool)
        self.assertEqual((res[0]["already_added"], res[0]["matched_camera_id"]), (True, "cam_syn"))
        self.assertFalse(res[1]["already_added"])
        self.assertEqual((res[2]["already_added"], res[2]["matched_camera_id"]), (False, None))
        unmatched = annotate_discovered_cameras(devices[:1], None)
        self.assertEqual((unmatched[0]["already_added"], unmatched[0]["matched_camera_id"], unmatched[0]["matched_camera_name"]), (False, None, None))

    def test_rejects_shifted_usb_index_when_device_name_conflicts(self) -> None:
        pool = _make_pool_stub({
            "cam_logi": {"name": "Logi Desk", "source": 0, "type": "usb", "device_name": "Logitech C920"},
        })
        devices = [
            {"id": "usb_0", "name": "Built-in", "source": 0, "type": "usb", "details": {"device_name": "Integrated Webcam"}},
            {"id": "usb_1", "name": "Logitech", "source": 1, "type": "usb", "details": {"device_name": "Logitech C920"}},
            {"id": "usb_0_anon", "name": "USB 0", "source": 0, "type": "usb"},
        ]
        res = annotate_discovered_cameras(devices, pool)
        self.assertEqual([r["matched_camera_id"] for r in res], [None, "cam_logi", "cam_logi"])
        self.assertEqual([r["already_added"] for r in res], [False, True, True])

    def test_api_discover_route_annotates_already_added_metadata(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        pool = CameraPool(config_file=os.path.join(tmpdir.name, "cameras.json"), autostart=False)
        self.addCleanup(pool.stop_all)
        pool.camera_configs = {
            "cam_lan": {"name": "Lobby RTSP", "source": "rtsp://admin:pw@192.168.1.40/live", "type": "rtsp"},
        }
        bind_app_state(app, camera_pool=pool)
        self.addCleanup(clear_app_state, app)
        discovered = [
            DiscoveredCamera(id="lan_40", name="Lobby ONVIF", source="rtsp://192.168.1.40:554/sub", type="onvif"),
            DiscoveredCamera(id="lan_41", name="Porch", source="rtsp://192.168.1.41:554/live", type="onvif"),
        ]
        with patch("dashboard.services.camera_route_helpers.discover_all_cameras", return_value=discovered):
            resp = TestClient(app).get("/api/cameras/discover?include_usb=false&include_onvif=true&include_lan_rtsp=false")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual((data[0]["already_added"], data[0]["matched_camera_id"], data[0]["matched_camera_name"]), (True, "cam_lan", "Lobby RTSP"))
        self.assertEqual((data[1]["already_added"], data[1]["matched_camera_id"]), (False, None))


@unittest.skipUnless(HAS_NODE, "Node.js required for camera_discovery.js badge tests")
class TestDiscoveryAlreadyAddedBadgeUI(unittest.TestCase):
    """Verify Already Added badge rendering, action attributes, and badges.css rules."""

    def test_renders_already_added_badge_while_preserving_card_actions(self) -> None:
        js_src = (JS_DIR / "camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const listEl = {{ innerHTML: '', querySelectorAll: () => [] }};
const devices = [
  {{ id: 'onvif_1', name: 'Gate Cam', source: 'rtsp://192.168.1.25:554/s2', type: 'onvif', already_added: true, matched_camera_id: 'cam_gate', matched_camera_name: 'Front <Gate>' }},
  {{ id: 'usb_1', name: 'Desk USB', source: 1, type: 'usb', already_added: false, matched_camera_id: null, matched_camera_name: null }},
];
const sandbox = {{
  window: {{}}, console,
  document: {{ getElementById: (id) => (id === 'discovered-devices-list' ? listEl : (id === 'btn-scan-devices' ? {{}} : null)) }},
  fetch: async () => ({{ json: async () => devices }}),
}};
vm.createContext(sandbox);
vm.runInContext({json.dumps(js_src)}, sandbox);
(async () => {{
  await sandbox.window.CameraDiscovery.scanDevices();
  console.log(JSON.stringify({{ html: listEl.innerHTML }}));
}})();
"""
        out = _run_node(script)
        html = out["html"]
        self.assertEqual(html.count("badge-already-added"), 1)
        self.assertIn("Already Added (Front &lt;Gate&gt;)", html)
        self.assertEqual(html.count("btn-test-discovered"), 2)
        self.assertEqual(html.count("btn-add-discovered"), 2)
        self.assertIn('data-id="onvif_1"', html)
        self.assertIn('data-source="rtsp://192.168.1.25:554/s2"', html)
        self.assertIn('data-device-name="Desk USB"', html)

    def test_badges_css_defines_already_added_and_p2p_without_important(self) -> None:
        css = (CSS_DIR / "badges.css").read_text(encoding="utf-8")
        self.assertIn(".badge-already-added", css)
        self.assertIn(".badge-p2p", css)
        self.assertNotIn("!important", css)

    def test_modals_css_wraps_dev_sub_and_constrains_dev_info(self) -> None:
        css = (CSS_DIR / "modals.css").read_text(encoding="utf-8")
        dev_info = re.search(r"\.dev-info\s*\{([^}]*)\}", css)
        dev_sub = re.search(r"\.dev-sub\s*\{([^}]*)\}", css)
        self.assertIsNotNone(dev_info)
        self.assertIsNotNone(dev_sub)
        assert dev_info is not None and dev_sub is not None
        self.assertRegex(dev_info.group(1), r"min-width\s*:\s*0\b")
        self.assertRegex(dev_sub.group(1), r"flex-wrap\s*:\s*wrap\b")
        self.assertNotIn("!important", css)

    def test_renders_escaped_dev_fps_in_discovery_cards(self) -> None:
        js_src = (JS_DIR / "camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const listEl = {{ innerHTML: '', querySelectorAll: () => [] }};
const devices = [
  {{ id: 'd1', name: 'Cam 1', source: 'rtsp://192.168.1.50/live', type: 'onvif', fps: '30<img src=x onerror=alert(1)>' }},
  {{ id: 'd2', name: 'Cam 2', source: 0, type: 'usb', fps: 25 }},
];
const sandbox = {{
  window: {{}}, console,
  document: {{ getElementById: (id) => (id === 'discovered-devices-list' ? listEl : (id === 'btn-scan-devices' ? {{}} : null)) }},
  fetch: async () => ({{ json: async () => devices }}),
}};
vm.createContext(sandbox);
vm.runInContext({json.dumps(js_src)}, sandbox);
(async () => {{
  await sandbox.window.CameraDiscovery.scanDevices();
  console.log(JSON.stringify({{ html: listEl.innerHTML }}));
}})();
"""
        html = _run_node(script)["html"]
        self.assertNotIn("<img src=x", html)
        self.assertIn("30&lt;img src=x onerror=alert(1)&gt; FPS", html)
        self.assertIn("25 FPS", html)


if __name__ == "__main__":
    unittest.main()
