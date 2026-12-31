"""Passive & Active Stdlib UDP Vendor Camera Beacon Discovery.

Detects Hikvision SADP (37020), Dahua (37810), XMeye/HiSilicon NetIP (34569),
Tuya LAN (6666/6667), and V380/Vue990/Beken/Ingenic P2P beacons with bounded
monotonic waits and safe OSError bind fallbacks.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import re
import select
import socket
import struct
import time
from typing import Optional
import uuid
import xml.etree.ElementTree as ET

from intelligent_tracker.discovery.types import DiscoveredCamera

logger = logging.getLogger("intelligent_tracker.discovery.vendor_beacons")
_MAC_HEX_RE = re.compile(r"^[0-9a-fA-F]{12}$")


def _normalize_mac(raw: object) -> str:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", str(raw or "")).lower()
    if not _MAC_HEX_RE.match(cleaned) or cleaned in ("000000000000", "ffffffffffff"):
        return ""
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))

PacketParser = Callable[[bytes, tuple[str, int]], Optional[DiscoveredCamera]]

HIKVISION_SADP_PORT = 37020
DAHUA_DISCOVERY_PORT = 37810
XMEYE_NETIP_PORT = 34569
TUYA_PLAIN_PORT = 6666
TUYA_ENCRYPTED_PORT = 6667
V380_P2P_PORT = 9999
MULTICAST_GROUP = "239.255.255.250"

_P2P_BRIDGE_GUIDANCE = (
    "P2P-only camera detected. Enable RTSP via a go2rtc bridge "
    "(or flash OpenIPC/Thingino firmware where supported)."
)
_TUYA_MAGIC = b"\x00\x00\x55\xaa"
_TUYA_SUFFIX = b"\x00\x00\xaa\x55"
_V380_MARKERS = ("v380", "vue990", "beken", "ingenic", "nvdev", "hsipc", "macrovideo")


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml_text(root: ET.Element, name: str) -> str:
    for elem in root.iter():
        if _local_tag(elem.tag) == name and elem.text and elem.text.strip():
            return elem.text.strip()
    return ""


def _safe_json_from_bytes(data: bytes, *, skip_prefix: int = 0) -> Optional[dict[str, object]]:
    body = data[skip_prefix:] if skip_prefix and len(data) > skip_prefix else data
    start = body.find(b"{")
    end = body.rfind(b"}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(body[start : end + 1].decode("utf-8", errors="ignore"))
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_hikvision_sadp_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse Hikvision SADP XML inquiry response packet (UDP 37020)."""
    text = data.decode("utf-8", errors="ignore").strip()
    if "<" not in text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if _local_tag(root.tag) not in ("ProbeMatch", "Probe", "Device"):
        return None
    model = _xml_text(root, "DeviceDescription") or _xml_text(root, "DeviceType")
    serial, firmware = _xml_text(root, "DeviceSN"), _xml_text(root, "SoftwareVersion")
    mac = _normalize_mac(_xml_text(root, "MAC"))
    ip = _xml_text(root, "IPv4Address") or addr[0]
    details: dict[str, object] = {"vendor": "hikvision", "protocol": "sadp", "preset": "hikvision", "raw_addr": addr}
    for k, v in (("model", model), ("serial", serial), ("firmware", firmware), ("mac", mac)):
        if v:
            details[k] = v
    return DiscoveredCamera(
        id=f"hik_{ip.replace('.', '_')}",
        name=f"Hikvision {model}" if model else f"Hikvision Camera ({ip})",
        source=f"rtsp://{ip}:554/Streaming/Channels/101",
        type="onvif",
        ip=ip,
        port=554,
        details=details,
    )


def parse_dahua_beacon_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse Dahua DHIP discovery response packet (UDP 37810)."""
    payload = _safe_json_from_bytes(data, skip_prefix=32 if len(data) > 32 else 0)
    if not payload:
        return None
    params = payload.get("params")
    info = params.get("deviceInfo") if isinstance(params, dict) else None
    if not isinstance(info, dict):
        info = payload if any(k in payload for k in ("DeviceType", "SerialNo", "MachineName")) else None
    if not isinstance(info, dict):
        return None
    raw_ipv4 = info.get("IPv4Address")
    if isinstance(raw_ipv4, dict):
        ip = str(raw_ipv4.get("IPAddress") or "").strip()
    else:
        ip = raw_ipv4.strip() if isinstance(raw_ipv4, str) else ""
    ip = ip or addr[0]
    model = str(info.get("DeviceType") or info.get("MachineName") or "").strip()
    serial = str(info.get("SerialNo") or "").strip()
    mac = _normalize_mac(info.get("Mac") or info.get("MAC"))
    fw = str(info["Version"]) if info.get("Version") else ""
    details: dict[str, object] = {"vendor": "dahua", "protocol": "dhip", "preset": "dahua", "raw_addr": addr}
    for k, v in (("model", model), ("serial", serial), ("firmware", fw), ("mac", mac)):
        if v:
            details[k] = v
    return DiscoveredCamera(
        id=f"dahua_{ip.replace('.', '_')}",
        name=f"Dahua {model}" if model else f"Dahua Camera ({ip})",
        source=f"rtsp://{ip}:554/cam/realmonitor?channel=1&subtype=0",
        type="onvif",
        ip=ip,
        port=554,
        details=details,
    )


def parse_xmeye_beacon_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse XMeye / HiSilicon NetIP UDP discovery packet (UDP 34569)."""
    payload = _safe_json_from_bytes(data, skip_prefix=20 if data[:1] == b"\xff" else 0)
    if not payload:
        return None
    net = payload.get("NetWork.NetCommon")
    node = net if isinstance(net, dict) else payload
    if not any(k in node for k in ("HostIP", "SN", "DeviceType", "DeviceName", "TCPPort")):
        return None
    ip, serial = addr[0], str(node.get("SN") or "").strip()
    model = str(node.get("DeviceName") or node.get("DeviceType") or "").strip()
    mac = _normalize_mac(node.get("MAC") or node.get("Mac"))
    details: dict[str, object] = {"vendor": "xmeye", "protocol": "netip", "preset": "xmeye", "raw_addr": addr}
    for k, v in (("model", model), ("serial", serial), ("mac", mac)):
        if v:
            details[k] = v
    return DiscoveredCamera(
        id=f"xmeye_{ip.replace('.', '_')}",
        name=f"XMeye {model}" if model else f"XMeye/HiSilicon Camera ({ip})",
        source=f"rtsp://{ip}:554/stream0",
        type="rtsp_scan",
        ip=ip,
        port=554,
        details=details,
    )


def parse_tuya_beacon_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse Tuya LAN broadcast packets on UDP 6666 (plain) or 6667 (framed)."""
    is_framed = data.startswith(_TUYA_MAGIC) or _TUYA_SUFFIX in data
    payload = _safe_json_from_bytes(data, skip_prefix=20 if is_framed else 0)
    if not payload and not is_framed:
        return None
    ip = str((payload or {}).get("ip") or addr[0]).strip()
    gw_id = str((payload or {}).get("gwId") or "").strip()
    version = str((payload or {}).get("version") or "").strip()
    if payload and not (gw_id or "productKey" in payload):
        return None
    details: dict[str, object] = {
        "vendor": "tuya",
        "protocol": "tuya_lan_6667" if is_framed else "tuya_lan_6666",
        "p2p_only": True,
        "bridge_guidance": _P2P_BRIDGE_GUIDANCE,
        "raw_addr": addr,
    }
    if gw_id:
        details["serial"] = gw_id
    if version:
        details["firmware"] = version
    if payload and payload.get("productKey"):
        details["model"] = str(payload["productKey"])
    return DiscoveredCamera(
        id=f"tuya_{ip.replace('.', '_')}",
        name=f"Tuya Camera ({ip})",
        source=f"rtsp://{ip}:554/live",
        type="p2p",
        ip=ip,
        port=554,
        details=details,
    )


def parse_v380_p2p_beacon_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse V380 / Vue990 / Beken / Ingenic P2P LAN beacon packets."""
    text = data.decode("utf-8", errors="ignore")
    lower = text.lower()
    matched_marker = next((m for m in _V380_MARKERS if m in lower), None)
    if not matched_marker:
        return None
    ip = addr[0]
    payload = _safe_json_from_bytes(data)
    model = str((payload or {}).get("model") or (payload or {}).get("chip") or matched_marker).strip()
    return DiscoveredCamera(
        id=f"p2p_{ip.replace('.', '_')}",
        name=f"{matched_marker.upper()} P2P Camera ({ip})",
        source=f"rtsp://{ip}:554/live",
        type="p2p",
        ip=ip,
        port=554,
        details={
            "vendor": matched_marker,
            "protocol": "p2p_lan_beacon",
            "model": model,
            "p2p_only": True,
            "bridge_guidance": _P2P_BRIDGE_GUIDANCE,
            "raw_addr": addr,
        },
    )


def _collect_udp(sock: socket.socket, timeout: float, parser: PacketParser) -> list[DiscoveredCamera]:
    found: list[DiscoveredCamera] = []
    seen: set[str] = set()
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready = select.select([sock], [], [], min(0.2, remaining))
        if not ready[0]:
            continue
        try:
            data, addr = sock.recvfrom(65535)
        except OSError:
            break
        cam = parser(data, addr)
        if cam is not None and (cam.ip or cam.id) not in seen:
            seen.add(cam.ip or cam.id)
            found.append(cam)
    return found


def _run_udp_probe(
    port: int,
    timeout: float,
    parser: PacketParser,
    *,
    target_ip: Optional[str] = None,
    payload: Optional[bytes] = None,
) -> list[DiscoveredCamera]:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError as exc:
        logger.debug("UDP socket open failed for port %d: %s", port, exc)
        return []
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(max(0.1, float(timeout)))
        if payload and target_ip:
            sock.sendto(payload, (target_ip, port))
        else:
            sock.bind(("", port))
        return _collect_udp(sock, timeout, parser)
    except OSError as exc:
        logger.debug("UDP vendor beacon probe skipped on port %d: %s", port, exc)
        return []
    finally:
        sock.close()


def _build_sadp_probe() -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f"<Probe><Uuid>{uuid.uuid4()}</Uuid><Types>inquiry</Types></Probe>"
    ).encode("utf-8")


def _build_dahua_probe() -> bytes:
    body = json.dumps({"method": "DHDiscover.search", "params": {"mac": "", "uni": 1}}).encode("utf-8")
    return struct.pack("<IIIIII", 0x20000000, 0x44484950, 0, 0, len(body), 0) + b"\x00" * 8 + body


def _build_xmeye_probe() -> bytes:
    return struct.pack("<BBHIIII", 0xFF, 0x00, 0x00, 0, 0, 0x05FA, 0)


def probe_vendor_beacons(timeout: float = 0.8) -> list[DiscoveredCamera]:
    """Run bounded active/passive UDP probes for Hikvision, Dahua, XMeye, Tuya & P2P cameras."""
    jobs: list[tuple[int, PacketParser, Optional[str], Optional[bytes]]] = [
        (HIKVISION_SADP_PORT, parse_hikvision_sadp_packet, MULTICAST_GROUP, _build_sadp_probe()),
        (DAHUA_DISCOVERY_PORT, parse_dahua_beacon_packet, MULTICAST_GROUP, _build_dahua_probe()),
        (XMEYE_NETIP_PORT, parse_xmeye_beacon_packet, "255.255.255.255", _build_xmeye_probe()),
        (TUYA_PLAIN_PORT, parse_tuya_beacon_packet, None, None),
        (TUYA_ENCRYPTED_PORT, parse_tuya_beacon_packet, None, None),
        (V380_P2P_PORT, parse_v380_p2p_beacon_packet, None, None),
    ]
    results: list[DiscoveredCamera] = []
    seen: set[tuple[str, str]] = set()
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futs = [pool.submit(_run_udp_probe, port, timeout, parser, target_ip=tip, payload=pl) for port, parser, tip, pl in jobs]
        for fut in futs:
            try:
                for cam in fut.result():
                    key = (str(cam.details.get("vendor") or cam.type), cam.ip or cam.id)
                    if key not in seen:
                        seen.add(key)
                        results.append(cam)
            except Exception as exc:
                logger.debug("Vendor beacon worker failed: %s", exc)
    return results
