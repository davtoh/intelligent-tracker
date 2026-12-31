"""Unit, TestClient, and Node VM tests for Session 10 Milestone 2: IP rebind & scoped probe guard."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.camera_pool import CameraPool
from dashboard.dependencies import bind_app_state, clear_app_state
from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.camera_discovery_match import annotate_discovered_cameras, merge_camera_identity_details
from dashboard.services.camera_rebind_service import (
    discover_rebind_candidates,
    rebind_camera_ip,
    rewrite_uri_host_port,
    validate_rebind_host,
)
from intelligent_tracker.camera_probe_guard import (
    CameraProbeGuard,
    CameraProbeTimeoutError,
    reset_camera_probe_guard,
)
from intelligent_tracker.discovery.network import get_arp_table
from intelligent_tracker.discovery.onvif import _parse_onvif_packet
from intelligent_tracker.discovery.scanner import _merge_discovered_by_ip, discover_all_cameras
from intelligent_tracker.discovery.types import DiscoveredCamera
from intelligent_tracker.discovery.usb import find_physical_cameras
from intelligent_tracker.discovery.vendor_beacons import (
    parse_dahua_beacon_packet,
    parse_hikvision_sadp_packet,
    parse_xmeye_beacon_packet,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"
HAS_NODE = shutil.which("node") is not None


def _run_node(script: str) -> dict:
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _make_pool(tmp: str, configs: dict[str, dict] | None = None) -> CameraPool:
    pool = CameraPool(config_file=os.path.join(tmp, "cameras.json"), autostart=False)
    if configs:
        pool.camera_configs.update(configs)
    return pool


class TestDiscoveryIdentityAndArp(unittest.TestCase):
    """Verify ONVIF UUID/MAC/preset extraction, vendor MAC parsing, and ARP enrichment."""

    def test_onvif_extracts_epr_uuid_mac_and_tapo_hint(self) -> None:
        xml = (
            b'<Envelope xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing">'
            b"<Body><ProbeMatches><ProbeMatch>"
            b"<a:EndpointReference><a:Address>urn:uuid:ABCDEF12-3456-7890</a:Address></a:EndpointReference>"
            b"<XAddrs>http://192.168.1.44:2020/onvif/device_service</XAddrs>"
            b"<Scopes>onvif://www.onvif.org/hardware/Tapo_C200 onvif://www.onvif.org/MAC/AA-BB-CC-11-22-33</Scopes>"
            b"</ProbeMatch></ProbeMatches></Body></Envelope>"
        )
        cam = _parse_onvif_packet(xml, ("192.168.1.44", 3702))
        self.assertIsNotNone(cam)
        assert cam is not None
        self.assertEqual(cam.details["onvif_uuid"], "urn:uuid:abcdef12-3456-7890")
        self.assertEqual(cam.details["mac"], "aa:bb:cc:11:22:33")
        self.assertEqual((cam.details["vendor"], cam.details["preset"]), ("tapo", "tapo"))

    def test_vendor_beacons_extract_normalized_mac(self) -> None:
        hik = parse_hikvision_sadp_packet(
            b"<ProbeMatch><DeviceDescription>DS-2CD2043</DeviceDescription><MAC>11-22-33-44-55-AA</MAC><IPv4Address>192.168.1.70</IPv4Address></ProbeMatch>",
            ("192.168.1.70", 37020),
        )
        dahua = parse_dahua_beacon_packet(
            b"\x00" * 32 + json.dumps({"params": {"deviceInfo": {"DeviceType": "IPC-HFW", "Mac": "AA:BB:CC:DD:EE:01"}}}).encode(),
            ("192.168.1.71", 37810),
        )
        xm = parse_xmeye_beacon_packet(
            json.dumps({"SN": "XM-9", "MAC": "00-11-22-33-44-55"}).encode(),
            ("192.168.1.72", 34569),
        )
        assert hik is not None and dahua is not None and xm is not None
        self.assertEqual(hik.details["mac"], "11:22:33:44:55:aa")
        self.assertEqual(dahua.details["mac"], "aa:bb:cc:dd:ee:01")
        self.assertEqual(xm.details["mac"], "00:11:22:33:44:55")

    def test_arp_lookup_and_scanner_merge_keys(self) -> None:
        sample = "  192.168.1.44   aa-bb-cc-dd-ee-ff   dynamic\n  192.168.1.99   ff-ff-ff-ff-ff-ff   static\n"
        with patch("intelligent_tracker.discovery.network.os.name", "nt"), \
             patch("intelligent_tracker.discovery.network.subprocess.run", return_value=SimpleNamespace(stdout=sample)):
            table = get_arp_table(timeout=0.5)
        self.assertEqual(table, {"192.168.1.44": "aa:bb:cc:dd:ee:ff"})
        existing = [DiscoveredCamera(id="c1", name="ONVIF Device (192.168.1.44)", source="rtsp://192.168.1.44/live", type="onvif", ip="192.168.1.44", details={})]
        incoming = [DiscoveredCamera(id="c2", name="Tapo", source="rtsp://192.168.1.44/stream1", type="onvif", ip="192.168.1.44", details={"mac": "aa:bb:cc:dd:ee:ff", "onvif_uuid": "urn:uuid:123"})]
        _merge_discovered_by_ip(existing, incoming)
        self.assertEqual(existing[0].details["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(existing[0].details["onvif_uuid"], "urn:uuid:123")
        with patch("intelligent_tracker.discovery.scanner.probe_onvif_devices", return_value=[DiscoveredCamera(id="o1", name="Tapo", source="rtsp://192.168.1.44/live", type="onvif", ip="192.168.1.44")]), \
             patch("intelligent_tracker.discovery.scanner.get_arp_table", return_value={"192.168.1.44": "de:ad:be:ef:00:01"}):
            res = discover_all_cameras(include_usb=False, include_onvif=True, include_vendor_beacons=False, include_lan_rtsp=False)
        self.assertEqual(res[0].details["mac"], "de:ad:be:ef:00:01")


class TestRebindMatchingAndService(unittest.TestCase):
    """Verify details persistence, Tier 1/2 scoring, URI rewrite/SSRF checks, and atomic rebind."""

    def test_config_store_merges_safe_identity_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CameraConfigStore(config_file=os.path.join(tmp, "cameras.json"))
            store.build_and_store_entry("cam_1", "Tapo", "rtsp://admin:pw@192.168.1.10/stream1", details={"mac": "AA-BB-CC-11-22-33", "vendor": "tapo"})
            store.update_entry("cam_1", details={"onvif_uuid": "URN:UUID:ABC", "evil": "ignored"})
            det = store.camera_configs["cam_1"]["details"]
            self.assertEqual(det["mac"], "aa:bb:cc:11:22:33")
            self.assertEqual(det["onvif_uuid"], "urn:uuid:abc")
            self.assertEqual(det["vendor"], "tapo")
            self.assertNotIn("evil", det)
            merged = merge_camera_identity_details(det, {"mac": "00:00:00:00:00:00"})
            self.assertEqual(merged["mac"], "aa:bb:cc:11:22:33")

    def test_tier1_and_tier2_rebind_candidate_scoring(self) -> None:
        CameraHealthManager().set_error("cam_t1", "timeout", "RTSP_TIMEOUT")
        CameraHealthManager().set_error("cam_t2", "timeout", "RTSP_TIMEOUT")
        self.addCleanup(CameraHealthManager()._reports.pop, "cam_t1", None)
        self.addCleanup(CameraHealthManager()._reports.pop, "cam_t2", None)
        pool = SimpleNamespace(_lock=threading.RLock(), streams={}, camera_configs={
            "cam_t1": {"name": "Porch", "source": "rtsp://admin:****@192.168.1.20:554/stream1", "details": {"mac": "aa:bb:cc:11:22:33"}},
            "cam_t2": {"name": "Gate", "source": "rtsp://admin:****@192.168.1.30:554/Streaming/Channels/101", "details": {"vendor": "hikvision", "preset": "hikvision"}},
        })
        devs = [
            {"id": "d1", "name": "Moved Porch", "source": "rtsp://192.168.1.55:554/live", "type": "onvif", "details": {"mac": "aa:bb:cc:11:22:33"}},
            {"id": "d2", "name": "Moved Gate", "source": "rtsp://192.168.1.60:554/Streaming/Channels/101", "type": "onvif", "details": {"vendor": "hikvision"}},
        ]
        out = annotate_discovered_cameras(devs, pool)
        self.assertEqual((out[0]["rebind_candidate"]["camera_id"], out[0]["rebind_candidate"]["tier"]), ("cam_t1", 1))
        self.assertEqual(out[0]["rebind_candidate"]["reason"], "mac_match")
        self.assertEqual((out[1]["rebind_candidate"]["camera_id"], out[1]["rebind_candidate"]["tier"]), ("cam_t2", 2))
        self.assertEqual(out[0]["rebind_candidate"]["suggested_source"], "rtsp://admin:****@192.168.1.55:554/stream1")

    def test_uri_rewrite_preserves_parts_and_blocks_ssrf_and_userinfo(self) -> None:
        self.assertEqual(
            rewrite_uri_host_port("rtsp://admin:****@192.168.1.10:8554/cam/realmonitor?channel=1&subtype=0#main", "192.168.1.99"),
            "rtsp://admin:****@192.168.1.99:8554/cam/realmonitor?channel=1&subtype=0#main",
        )
        self.assertEqual(rewrite_uri_host_port("rtsp://admin:${CAM_PW}@192.168.1.10/stream1", "192.168.1.99", 554), "rtsp://admin:${CAM_PW}@192.168.1.99:554/stream1")
        for bad in ("127.0.0.1", "localhost", "169.254.169.254", "224.0.0.1", "0.0.0.0", "user@192.168.1.20", "192.168.1.20/evil"):
            with self.assertRaises(ValueError, msg=f"Expected rejection for {bad!r}"):
                validate_rebind_host(bad)

    def test_discover_rebind_active_verify_and_atomic_rebind_preserve_secret_and_hubs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool = _make_pool(tmp)
            self.addCleanup(pool.stop_all)
            pool._config_store.build_and_store_entry(
                "cam_tapo", "Tapo Living", "rtsp://admin:SuperSecret@192.168.1.10:554/stream1",
                details={"mac": "aa:bb:cc:11:22:33"}, hubs={"h1": {"x": 0.2, "y": 0.3}},
            )
            CameraHealthManager().set_error("cam_tapo", "timeout", "RTSP_TIMEOUT")
            self.addCleanup(CameraHealthManager()._reports.pop, "cam_tapo", None)
            def _mock_disc(**_kw):
                return [DiscoveredCamera(id="o1", name="Tapo", source="rtsp://192.168.1.44:554/stream1", type="onvif", ip="192.168.1.44", details={"mac": "aa:bb:cc:11:22:33"})]
            probed: list[str] = []
            def _probe(uri: str) -> dict:
                probed.append(uri)
                return {"success": "192.168.1.44" in uri and "SuperSecret" in uri, "resolution": "1920x1080", "fps": 15.0}
            with patch("dashboard.services.camera_rebind_service.check_port_open", return_value=False):
                st, body = discover_rebind_candidates(pool, "cam_tapo", active_verify=True, max_hosts=2, discover_fn=_mock_disc, probe_fn=_probe)
            self.assertEqual(st, 200)
            self.assertTrue(body["candidates"][0]["verified"])
            self.assertNotIn("SuperSecret", json.dumps(body))
            self.assertTrue(any("SuperSecret@192.168.1.44" in u for u in probed))
            with patch.object(pool._coordinator, "restart_stream"):
                rst, rbody = rebind_camera_ip(pool, "cam_tapo", "192.168.1.44", details={"onvif_uuid": "urn:uuid:tapo-1"})
            self.assertEqual((rst, rbody["secret_preserved"], rbody["new_ip"]), (200, True, "192.168.1.44"))
            self.assertEqual(pool.camera_configs["cam_tapo"]["hubs"], {"h1": {"x": 0.2, "y": 0.3}})
            self.assertEqual(pool._config_store.secret_store.get_camera_secret("cam_tapo")["password"], "SuperSecret")
            self.assertEqual(pool._config_store.secret_store.get_camera_secret("cam_tapo")["host"], "192.168.1.44:554")

    def test_api_rebind_routes_via_testclient(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool = _make_pool(tmp)
            self.addCleanup(pool.stop_all)
            pool._config_store.build_and_store_entry("cam_api", "Cam API", "rtsp://admin:pw1@192.168.1.10/stream1")
            bind_app_state(app, camera_pool=pool)
            self.addCleanup(clear_app_state, app)
            with patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False), \
                 patch.object(pool._coordinator, "restart_stream"):
                bad = TestClient(app).post("/api/cameras/cam_api/rebind-ip", json={"new_ip": "127.0.0.1"})
                ok = TestClient(app).post("/api/cameras/cam_api/rebind-ip", json={"new_ip": "192.168.1.77", "new_port": 554})
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["new_source"], "rtsp://admin:****@192.168.1.77:554/stream1")


class TestScopedCameraProbeGuard(unittest.TestCase):
    """Verify scoped wedged buckets isolate USB discovery from channel probes and recover."""

    def tearDown(self) -> None:
        reset_camera_probe_guard()

    def test_discover_usb_wedge_does_not_block_other_channel_scope(self) -> None:
        guard = CameraProbeGuard(recovery_cooldown_s=5.0)
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        with self.assertRaises(CameraProbeTimeoutError):
            guard.run(lambda: unblock.wait(timeout=5.0), timeout_s=0.08, label="discover-usb")
        self.assertTrue(guard.is_wedged("discover-usb"))
        self.assertFalse(guard.is_wedged("channel:cam_live"))
        self.assertEqual(guard.run(lambda: "ok", timeout_s=0.5, label="cam_live"), "ok")
        unblock.set()

    def test_wedged_bucket_clears_after_thread_exit_or_cooldown(self) -> None:
        guard = CameraProbeGuard(recovery_cooldown_s=0.12)
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        with self.assertRaises(CameraProbeTimeoutError):
            guard.run(lambda: unblock.wait(timeout=5.0), timeout_s=0.06, label="usb_slow", scope="channel:usb_slow")
        self.assertTrue(guard.is_wedged("channel:usb_slow"))
        threading.Event().wait(0.16)
        self.assertFalse(guard.is_wedged("channel:usb_slow"))
        self.assertEqual(guard.run(lambda: 7, timeout_s=0.5, label="usb_slow", scope="channel:usb_slow"), 7)
        unblock.set()

    def test_usb_discovery_uses_discover_usb_scope(self) -> None:
        with patch("intelligent_tracker.discovery.usb.run_bounded_camera_probe", return_value=[]) as mock_guard:
            find_physical_cameras()
        mock_guard.assert_called_once()
        self.assertEqual(mock_guard.call_args.kwargs["scope"], "discover-usb")
        self.assertEqual(mock_guard.call_args.kwargs["label"], "discover-usb")


@unittest.skipUnless(HAS_NODE, "Node.js required for camera_rebind UI VM tests")
class TestCameraRebindUI(unittest.TestCase):
    """Verify Node VM rendering for Discovery rebind buttons and Diagnostics rebind panel."""

    def test_discovery_renders_rebind_badge_and_button_preserving_details(self) -> None:
        rebind_js = (JS_DIR / "camera_rebind.js").read_text(encoding="utf-8")
        disc_js = (JS_DIR / "camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const listEl = {{ innerHTML: '', querySelectorAll: () => [] }};
const devices = [{{
  id: 'onvif_44', name: 'Tapo C200', source: 'rtsp://192.168.1.44:554/stream1', type: 'onvif',
  details: {{ mac: 'aa:bb:cc:11:22:33', vendor: 'tapo' }},
  rebind_candidate: {{ camera_id: 'cam_tapo', camera_name: 'Living Room', old_ip: '192.168.1.10', new_ip: '192.168.1.44', port: 554, reason: 'mac_match' }},
}}];
const sandbox = {{ window: {{}}, console, document: {{ getElementById: (id) => (id === 'discovered-devices-list' ? listEl : (id === 'btn-scan-devices' ? {{}} : null)) }}, fetch: async () => ({{ json: async () => devices }}) }};
vm.createContext(sandbox);
vm.runInContext({json.dumps(rebind_js)}, sandbox);
vm.runInContext({json.dumps(disc_js)}, sandbox);
(async () => {{ await sandbox.window.CameraDiscovery.scanDevices(); console.log(JSON.stringify({{ html: listEl.innerHTML }})); }})();
"""
        html = _run_node(script)["html"]
        self.assertIn("badge-rebind-candidate", html)
        self.assertIn("btn-rebind-discovered", html)
        self.assertIn("Rebind Living Room", html)
        self.assertIn("aa:bb:cc:11:22:33", html)

    def test_diagnostics_panel_surfaces_network_probe_error_and_button(self) -> None:
        rebind_js = (JS_DIR / "camera_rebind.js").read_text(encoding="utf-8")
        diag_js = (JS_DIR / "camera_diagnostics_ui.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const trace = {{ textContent: '' }};
const panel = {{ id: 'diag-rebind-panel', style: {{ display: 'none' }}, innerHTML: '', querySelector: () => null }};
const modal = {{ style: {{}}, querySelector: () => null }};
const els = {{ 'modal-camera-diagnostics': modal, 'diag-traceback-box': trace, 'diag-rebind-panel': panel }};
const data = {{ camera_id: 'cam_tapo', status: 'error', source: 'rtsp://admin:****@192.168.1.10/stream1', diagnostics: {{ network_probe: {{ error: 'connect timed out rtsp://admin:SECRET@192.168.1.10/stream1' }} }} }};
const sandbox = {{ window: {{}}, console, setInterval: () => 0, document: {{ addEventListener() {{}}, getElementById: (id) => els[id] || null }}, fetch: async () => ({{ ok: true, json: async () => data }}) }};
vm.createContext(sandbox);
vm.runInContext({json.dumps(rebind_js)}, sandbox);
vm.runInContext({json.dumps(diag_js)}, sandbox);
(async () => {{ await sandbox.window.CameraDiagnosticsUI.openDiagnosticModal('cam_tapo'); console.log(JSON.stringify({{ trace: trace.textContent, panel: panel.innerHTML, display: panel.style.display }})); }})();
"""
        out = _run_node(script)
        self.assertIn("NETWORK PROBE ERROR", out["trace"])
        self.assertNotIn("SECRET", out["trace"])
        self.assertEqual(out["display"], "block")
        self.assertIn("btn-diag-find-rebind", out["panel"])


if __name__ == "__main__":
    unittest.main()
