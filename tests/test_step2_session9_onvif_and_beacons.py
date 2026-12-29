"""Mocked protocol, API, and Node VM tests for Session 9 Step 2 Milestone 3."""

import base64
import hashlib
import json
import pathlib
import shutil
import struct
import subprocess
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient

from dashboard.app import app
from intelligent_tracker.discovery import (
    CAMERA_PRESETS,
    DiscoveredCamera,
    WS_DISCOVERY_ACTION,
    WS_DISCOVERY_PROBE_XML,
    build_preset_rtsp_url,
    build_ws_discovery_probe_xml,
    discover_all_cameras,
)
from intelligent_tracker.discovery.onvif import (
    _collect_onvif_responses,
    _create_multicast_socket,
    _parse_onvif_packet,
    _send_multinic_probes,
)
from intelligent_tracker.discovery.onvif_soap import (
    build_ws_security_header,
    probe_onvif_device_details,
    validate_onvif_url,
)
from intelligent_tracker.discovery.vendor_beacons import (
    parse_dahua_beacon_packet,
    parse_hikvision_sadp_packet,
    parse_tuya_beacon_packet,
    parse_v380_p2p_beacon_packet,
    parse_xmeye_beacon_packet,
    probe_vendor_beacons,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"
HAS_NODE = shutil.which("node") is not None

_DEV_INFO_XML = (
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><s:Body>'
    "<tds:GetDeviceInformationResponse>"
    "<tds:Manufacturer>AcmeCam</tds:Manufacturer><tds:Model>AC-400</tds:Model>"
    "<tds:FirmwareVersion>2.1.0</tds:FirmwareVersion><tds:SerialNumber>SN1234</tds:SerialNumber>"
    "<tds:HardwareId>HW9</tds:HardwareId>"
    "</tds:GetDeviceInformationResponse></s:Body></s:Envelope>"
)
_CAP_XML = (
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
    "<s:Body><tds:GetCapabilitiesResponse><tds:Capabilities><tt:Media>"
    "<tt:XAddr>{media_url}</tt:XAddr>"
    "</tt:Media></tds:Capabilities></tds:GetCapabilitiesResponse></s:Body></s:Envelope>"
)
_PROFILES_XML = (
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
    "<s:Body><trt:GetProfilesResponse>"
    '<trt:Profiles token="main_p"><tt:Name>Main</tt:Name><tt:VideoEncoderConfiguration>'
    "<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>"
    "</tt:VideoEncoderConfiguration></trt:Profiles>"
    '<trt:Profiles token="sub_p"><tt:Name>Sub</tt:Name><tt:VideoEncoderConfiguration>'
    "<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:Resolution>"
    "</tt:VideoEncoderConfiguration></trt:Profiles>"
    "</trt:GetProfilesResponse></s:Body></s:Envelope>"
)


def _stream_uri_xml(uri: str) -> str:
    return (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
        f"<s:Body><trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{uri}</tt:Uri>"
        "</trt:MediaUri></trt:GetStreamUriResponse></s:Body></s:Envelope>"
    )


def _run_node(script: str) -> dict:
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestOnvifWsDiscovery(unittest.TestCase):
    def test_probe_xml_action_and_fresh_message_id(self) -> None:
        self.assertIn("http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe", WS_DISCOVERY_PROBE_XML)
        self.assertNotIn("2005:04/discovery/Probe", WS_DISCOVERY_PROBE_XML)
        self.assertEqual(WS_DISCOVERY_ACTION, "http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe")
        p1, p2 = build_ws_discovery_probe_xml(), build_ws_discovery_probe_xml()
        r1, r2 = ET.fromstring(p1), ET.fromstring(p2)
        id1 = next(e.text for e in r1.iter() if e.tag.endswith("MessageID"))
        id2 = next(e.text for e in r2.iter() if e.tag.endswith("MessageID"))
        self.assertNotEqual(id1, id2)

    def test_create_multicast_socket_closes_on_setsockopt_error(self) -> None:
        sock = MagicMock()
        sock.setsockopt.side_effect = OSError("setsockopt denied")
        with patch("intelligent_tracker.discovery.onvif.socket.socket", return_value=sock):
            with self.assertRaises(OSError):
                _create_multicast_socket(1.0)
        sock.close.assert_called_once()

    def test_multinic_probes_fallback_on_oserror(self) -> None:
        sock = MagicMock()
        sock.setsockopt.side_effect = [OSError("bad nic"), None]
        sent = _send_multinic_probes(sock, b"probe", "239.255.255.250", 3702, interfaces=["10.0.0.2", "192.168.1.5"])
        self.assertEqual(sent, 1)
        sock.sendto.assert_called_once_with(b"probe", ("239.255.255.250", 3702))
        sock_all_fail = MagicMock()
        sock_all_fail.setsockopt.side_effect = OSError("no multicast_if")
        self.assertEqual(_send_multinic_probes(sock_all_fail, b"p", "239.255.255.250", 3702, interfaces=["10.0.0.2"]), 1)

    def test_collect_onvif_responses_uses_monotonic_clock(self) -> None:
        ticks = iter([10.0, 10.0, 10.5, 11.2])
        sock = MagicMock()
        xml = (
            '<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><env:Body><d:ProbeMatches>'
            "<d:ProbeMatch><d:XAddrs>http://192.168.1.20/onvif/device_service</d:XAddrs>"
            "<d:Scopes>onvif://www.onvif.org/name/Front_Door onvif://www.onvif.org/hardware/IPC-200</d:Scopes>"
            "</d:ProbeMatch></d:ProbeMatches></env:Body></env:Envelope>"
        ).encode("utf-8")
        sock.recvfrom.return_value = (xml, ("192.168.1.20", 3702))
        with patch("intelligent_tracker.discovery.onvif.time.monotonic", side_effect=lambda: next(ticks)), \
             patch("intelligent_tracker.discovery.onvif.select.select", return_value=([sock], [], [])):
            cams = _collect_onvif_responses(sock, timeout=1.0)
        self.assertEqual(len(cams), 1)
        self.assertEqual(cams[0].name, "Front Door")
        self.assertEqual(cams[0].details["model"], "IPC-200")
        self.assertIsNone(_parse_onvif_packet(b"not xml at all", ("192.168.1.99", 3702)))

    def test_parse_onvif_packet_requires_probe_match_or_xaddrs(self) -> None:
        addr = ("192.168.1.99", 3702)
        for noise in (
            b"<foo><bar>hello</bar></foo>",
            b'<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope"><env:Body><Probe/></env:Body></env:Envelope>',
            b'<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope"><env:Body><Fault/></env:Body></env:Envelope>',
            b'<env:Envelope xmlns:env="http://www.w3.org/2003/05/soap-envelope"><env:Body><XAddrs>   </XAddrs></env:Body></env:Envelope>',
        ):
            with self.subTest(payload=noise[:40]):
                self.assertIsNone(_parse_onvif_packet(noise, addr))

        probe_only = b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Body><d:ProbeMatch/></s:Body></s:Envelope>'
        cam_pm = _parse_onvif_packet(probe_only, addr)
        assert cam_pm is not None
        self.assertEqual(cam_pm.details["onvif_service"], "http://192.168.1.99/onvif/device_service")

        xaddr_only = b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Body><d:ResolveMatch><d:XAddrs>http://192.168.1.99/onvif/device_service</d:XAddrs></d:ResolveMatch></s:Body></s:Envelope>'
        cam_xa = _parse_onvif_packet(xaddr_only, addr)
        assert cam_xa is not None
        self.assertEqual(cam_xa.details["xaddr"], "http://192.168.1.99/onvif/device_service")


class TestOnvifSoapClient(unittest.TestCase):
    def test_ssrf_url_validation(self) -> None:
        self.assertEqual(validate_onvif_url("http://192.168.1.50/onvif/device_service"), "http://192.168.1.50/onvif/device_service")
        for bad in ("file:///etc/passwd", "ftp://192.168.1.50/x", "http://169.254.169.254/latest/meta-data", "http://metadata.goog/", "http://metadata.google" + ".internal/", "http://instance-data/", "http://0.0.0.0/x", "http://127.0.0.1/onvif"):
            with self.assertRaises(ValueError, msg=bad):
                validate_onvif_url(bad)
        self.assertEqual(validate_onvif_url("http://127.0.0.1:8080/onvif", allow_loopback=True), "http://127.0.0.1:8080/onvif")

    def test_ws_security_sha1_digest_header(self) -> None:
        nonce = b"0123456789abcdef"
        created = "2026-01-01T00:00:00Z"
        pw = "TopSecretPw!"
        hdr = build_ws_security_header("admin", pw, nonce_bytes=nonce, created=created)
        expected = base64.b64encode(hashlib.sha1(nonce + created.encode() + pw.encode()).digest()).decode()
        self.assertIn(expected, hdr)
        self.assertNotIn(pw, hdr)

    def test_probe_device_details_ws_security_and_redaction(self) -> None:
        pw = "MyOnvifSecret99"
        calls: list[str] = []

        def fake_transport(url: str, data: bytes, headers: dict[str, str], _timeout: float):
            text = data.decode("utf-8")
            calls.append(url)
            if "GetDeviceInformation" in text:
                return 200, {}, _DEV_INFO_XML.encode()
            if "GetCapabilities" in text:
                return 200, {}, _CAP_XML.format(media_url="http://192.168.1.50/onvif/media").encode()
            if "GetProfiles" in text:
                return 200, {}, _PROFILES_XML.encode()
            token = "main_p" if "main_p" in text else "sub_p"
            return 200, {}, _stream_uri_xml(f"rtsp://admin:{pw}@192.168.1.50:554/{token}").encode()

        res = probe_onvif_device_details("http://192.168.1.50/onvif/device_service", username="admin", password=pw, transport=fake_transport)
        self.assertTrue(res["success"])
        self.assertEqual(res["auth_method"], "ws_security")
        self.assertEqual(res["device_info"]["model"], "AC-400")
        self.assertEqual(len(res["streams"]), 2)
        self.assertTrue(res["streams"][0]["has_credentials"])
        self.assertNotIn(pw, json.dumps(res))
        self.assertIn("****", res["streams"][0]["uri"])
        self.assertIn("http://192.168.1.50/onvif/media", calls)

    def test_probe_device_details_http_digest_fallback_and_media_ssrf_block(self) -> None:
        pw = "DigestPw#42"
        auth_seen: list[str] = []

        def digest_transport(_url: str, data: bytes, headers: dict[str, str], _timeout: float):
            if "Authorization" not in headers:
                return 401, {"WWW-Authenticate": 'Digest realm="CAM", nonce="abc123", qop="auth"'}, b""
            auth_seen.append(headers["Authorization"])
            text = data.decode("utf-8")
            if "GetDeviceInformation" in text:
                return 200, {}, _DEV_INFO_XML.encode()
            if "GetCapabilities" in text:
                return 200, {}, _CAP_XML.format(media_url="http://169.254.169.254/latest").encode()
            return 404, {}, b""

        res = probe_onvif_device_details("http://192.168.1.51/onvif/device_service", username="admin", password=pw, transport=digest_transport)
        self.assertFalse(res["success"])
        self.assertTrue(auth_seen and auth_seen[0].startswith("Digest "))
        self.assertNotIn(pw, json.dumps(res))
        self.assertIn("SSRF", res["error"])

    def test_onvif_probe_api_route_never_echoes_password(self) -> None:
        fake = {"success": True, "xaddr": "http://192.168.1.60/onvif/device_service", "device_info": {"model": "X1"}, "profiles": [], "streams": [], "error": None}
        with patch("dashboard.routers.camera_discovery.probe_onvif_device_details", return_value=fake) as mock_probe:
            resp = TestClient(app).post("/api/cameras/onvif/probe", json={"xaddr": "http://192.168.1.60/onvif/device_service", "username": "u", "password": "ApiSecretPassword!"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("ApiSecretPassword!", resp.text)
        self.assertEqual(mock_probe.call_args.kwargs["password"], "ApiSecretPassword!")


class TestVendorBeaconsAndPresets(unittest.TestCase):
    def test_vendor_beacon_parsers(self) -> None:
        hik_xml = b"<ProbeMatch><DeviceDescription>DS-2CD2143</DeviceDescription><DeviceSN>HIK123</DeviceSN><IPv4Address>192.168.1.70</IPv4Address></ProbeMatch>"
        hik = parse_hikvision_sadp_packet(hik_xml, ("192.168.1.70", 37020))
        assert hik is not None
        self.assertEqual((hik.details["vendor"], hik.details["model"]), ("hikvision", "DS-2CD2143"))

        dahua_body = json.dumps({"params": {"deviceInfo": {"DeviceType": "IPC-HDW", "SerialNo": "DH99", "IPv4Address": {"IPAddress": "192.168.1.71"}}}}).encode()
        dahua = parse_dahua_beacon_packet(b"\x00" * 32 + dahua_body, ("192.168.1.71", 37810))
        assert dahua is not None
        self.assertEqual((dahua.details["vendor"], dahua.details["preset"]), ("dahua", "dahua"))
        self.assertEqual(dahua.ip, "192.168.1.71")

        xm_hdr = struct.pack("<BBHIIII", 0xFF, 0x00, 0x00, 0, 0, 0, 0)
        xm = parse_xmeye_beacon_packet(xm_hdr + json.dumps({"NetWork.NetCommon": {"SN": "XM77", "DeviceName": "HI3516"}}).encode(), ("192.168.1.72", 34569))
        assert xm is not None
        self.assertEqual((xm.details["vendor"], xm.source), ("xmeye", "rtsp://192.168.1.72:554/stream0"))

        tuya_plain = parse_tuya_beacon_packet(json.dumps({"ip": "192.168.1.73", "gwId": "bf123", "productKey": "pk1", "version": "3.3"}).encode(), ("192.168.1.73", 6666))
        assert tuya_plain is not None
        self.assertTrue(tuya_plain.details["p2p_only"])
        self.assertIn("go2rtc", tuya_plain.details["bridge_guidance"])
        tuya_framed = parse_tuya_beacon_packet(b"\x00\x00\x55\xaa" + b"\x00" * 16 + b"encrypted\x00\x00\xaa\x55", ("192.168.1.74", 6667))
        assert tuya_framed is not None
        self.assertEqual(tuya_framed.details["protocol"], "tuya_lan_6667")

        v380 = parse_v380_p2p_beacon_packet(b"V380 NVDEV chip=ingenic", ("192.168.1.75", 9999))
        assert v380 is not None
        self.assertTrue(v380.details["p2p_only"])
        self.assertIn("OpenIPC", v380.details["bridge_guidance"])

    def test_dahua_beacon_ipv4_address_fallbacks(self) -> None:
        fallback_cases: list[tuple[str, dict[str, object]]] = [
            ("missing", {"DeviceType": "IPC-HDW"}),
            ("none", {"DeviceType": "IPC-HDW", "IPv4Address": None}),
            ("empty_str", {"DeviceType": "IPC-HDW", "IPv4Address": ""}),
            ("whitespace_str", {"DeviceType": "IPC-HDW", "IPv4Address": "   "}),
            ("empty_dict", {"DeviceType": "IPC-HDW", "IPv4Address": {}}),
            ("dict_none_ip", {"DeviceType": "IPC-HDW", "IPv4Address": {"IPAddress": None}}),
            ("non_str_value", {"DeviceType": "IPC-HDW", "IPv4Address": 12345}),
        ]
        for label, info in fallback_cases:
            with self.subTest(case=label):
                body = json.dumps({"params": {"deviceInfo": info}}).encode("utf-8")
                cam = parse_dahua_beacon_packet(b"\x00" * 32 + body, ("192.168.1.88", 37810))
                assert cam is not None
                self.assertEqual(cam.ip, "192.168.1.88")
                self.assertEqual(cam.id, "dahua_192_168_1_88")
                self.assertNotIn("{}", cam.source)
                self.assertIn("rtsp://192.168.1.88:554/", cam.source)

        str_body = json.dumps({"params": {"deviceInfo": {"DeviceType": "IPC-HDW", "IPv4Address": " 192.168.1.91 "}}}).encode("utf-8")
        str_cam = parse_dahua_beacon_packet(b"\x00" * 32 + str_body, ("192.168.1.88", 37810))
        assert str_cam is not None
        self.assertEqual(str_cam.ip, "192.168.1.91")

    def test_probe_vendor_beacons_handles_oserror_and_scanner_merges_by_ip(self) -> None:
        with patch("intelligent_tracker.discovery.vendor_beacons.socket.socket", side_effect=OSError("port blocked")):
            self.assertEqual(probe_vendor_beacons(timeout=0.1), [])
        onvif_cam = DiscoveredCamera(id="onvif_1", name="ONVIF Device (192.168.1.70)", source="rtsp://192.168.1.70:554/live", type="onvif", ip="192.168.1.70", port=554)
        hik_cam = DiscoveredCamera(id="hik_1", name="Hikvision DS-2CD", source="rtsp://192.168.1.70:554/Streaming/Channels/101", type="onvif", ip="192.168.1.70", port=554, details={"vendor": "hikvision", "model": "DS-2CD"})
        p2p_cam = DiscoveredCamera(id="tuya_1", name="Tuya Camera", source="rtsp://192.168.1.73:554/live", type="p2p", ip="192.168.1.73", port=554, details={"vendor": "tuya", "p2p_only": True, "bridge_guidance": "go2rtc"})
        with patch("intelligent_tracker.discovery.scanner.probe_onvif_devices", return_value=[onvif_cam]), \
             patch("intelligent_tracker.discovery.scanner.probe_vendor_beacons", return_value=[hik_cam, p2p_cam]), \
             patch("intelligent_tracker.discovery.scanner.get_local_subnet_ips", return_value=("192.168.1.1", ["192.168.1.70", "192.168.1.73"])), \
             patch("intelligent_tracker.discovery.scanner.discover_rtsp_devices", return_value=[]) as mock_rtsp:
            cams = discover_all_cameras(include_usb=False, include_onvif=True, include_lan_rtsp=True, include_vendor_beacons=True)
        self.assertEqual(len(cams), 2)
        self.assertEqual(cams[0].details["vendor"], "hikvision")
        self.assertEqual(cams[0].name, "Hikvision DS-2CD")
        mock_rtsp.assert_called_once_with(subnet_ips=[], timeout=0.2, max_workers=24)

    def test_new_presets_python_and_node_vm_parity(self) -> None:
        ids = {p["id"] for p in CAMERA_PRESETS}
        self.assertTrue({"xmeye", "openipc", "thingino"}.issubset(ids))
        self.assertEqual(build_preset_rtsp_url("xmeye", "10.0.0.5", username="admin", password="pw", stream="sub"), "rtsp://admin:pw@10.0.0.5/stream1")
        self.assertEqual(build_preset_rtsp_url("openipc", "10.0.0.5", username="root", password="pw", stream="main"), "rtsp://root:pw@10.0.0.5/stream=0")
        self.assertEqual(build_preset_rtsp_url("thingino", "10.0.0.5", username="root", password="pw", stream="sub"), "rtsp://root:pw@10.0.0.5/ch1")
        if not HAS_NODE:
            self.skipTest("Node.js not available")
        helpers_src = (JS_DIR / "camera_form_helpers.js").read_text(encoding="utf-8")
        disc_src = (JS_DIR / "camera_discovery.js").read_text(encoding="utf-8")
        script = f"""
const vm = require('vm');
const listEl = {{ innerHTML: '', querySelectorAll: () => [] }};
const ctx = {{ window: {{}}, console, document: {{ getElementById: (id) => id === 'discovered-devices-list' ? listEl : (id === 'btn-scan-devices' ? {{}} : null) }},
  fetch: async () => ({{ json: async () => [
    {{ id: 'o1', name: 'Cam', source: 'rtsp://192.168.1.9/live', type: 'onvif', details: {{ model: 'AC-400', streams: [{{ role: 'main' }}, {{ role: 'sub' }}] }} }},
    {{ id: 't1', name: 'Tuya', source: 'rtsp://192.168.1.8/live', type: 'p2p', details: {{ p2p_only: true, bridge_guidance: 'Use go2rtc bridge' }} }},
  ] }}) }};
vm.createContext(ctx);
vm.runInContext({json.dumps(helpers_src)}, ctx);
vm.runInContext({json.dumps(disc_src)}, ctx);
(async () => {{
  await ctx.window.CameraDiscovery.scanDevices();
  console.log(JSON.stringify({{
    xm: ctx.window.CameraFormHelpers.buildMaskedPreviewUri({{ preset: 'xmeye', ip: '10.0.0.5', user: 'admin', pass: 'pw', stream: 'sub' }}),
    oi: ctx.window.CameraFormHelpers.buildMaskedPreviewUri({{ preset: 'openipc', ip: '10.0.0.5', user: 'root', pass: 'pw', stream: 'main' }}),
    th: ctx.window.CameraFormHelpers.buildMaskedPreviewUri({{ preset: 'thingino', ip: '10.0.0.5', user: 'root', pass: 'pw', stream: 'sub' }}),
    html: listEl.innerHTML,
  }}));
}})();
"""
        out = _run_node(script)
        self.assertEqual(out["xm"], "rtsp://admin:****@10.0.0.5/stream1")
        self.assertEqual(out["oi"], "rtsp://root:****@10.0.0.5/stream=0")
        self.assertEqual(out["th"], "rtsp://root:****@10.0.0.5/ch1")
        self.assertIn("AC-400", out["html"])
        self.assertIn("2 Streams", out["html"])
        self.assertIn("badge-p2p", out["html"])
        self.assertIn("Use go2rtc bridge", out["html"])


if __name__ == "__main__":
    unittest.main()
