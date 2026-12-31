"""ONVIF WS-Discovery Probing Module.

Broadcasts WS-Discovery SOAP Probe messages via UDP multicast
across local IPv4 interfaces to discover ONVIF Network Video Transmitters.
"""

from collections.abc import Iterable
import logging
import re
import select
import socket
import time
from typing import Optional
from urllib.parse import unquote
import uuid
import xml.etree.ElementTree as ET

from intelligent_tracker.discovery.network import _determine_local_ip
from intelligent_tracker.discovery.types import DiscoveredCamera
from intelligent_tracker.video.uri_redaction import redact_source_uri

logger = logging.getLogger("intelligent_tracker.discovery.onvif")

WS_DISCOVERY_MULTICAST_GROUP = "239.255.255.250"
WS_DISCOVERY_PORT = 3702
WS_DISCOVERY_ACTION = "http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe"
_MAC_HEX_RE = re.compile(r"^[0-9a-fA-F]{12}$")
_VENDOR_PRESET_HINTS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("tapo", "tp-link", "tplink", "c200", "c210", "c310", "c500", "c520"), "tapo", "tapo"),
    (("hikvision", "ds-2cd", "ds-2de", "ds-76"), "hikvision", "hikvision"),
    (("dahua", "imou", "ipc-hfw", "ipc-hdw", "dh-ipc"), "dahua", "dahua"),
    (("ezviz", "cs-c", "cs-h"), "ezviz", "ezviz"),
    (("xmeye", "hisilicon", "netip"), "xmeye", "xmeye"),
    (("openipc", "majestic"), "openipc", "openipc"),
    (("thingino", "ingenic"), "thingino", "thingino"),
)


def _normalize_mac(raw: str) -> str:
    """Normalize a MAC token into lowercase colon-separated format, rejecting empty/broadcast."""
    cleaned = re.sub(r"[^0-9a-fA-F]", "", raw or "").lower()
    if not _MAC_HEX_RE.match(cleaned) or cleaned in ("000000000000", "ffffffffffff"):
        return ""
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def _infer_vendor_preset(*texts: str) -> tuple[str, str]:
    """Infer ``(vendor, preset)`` hint from ONVIF scope/name/hardware text."""
    blob = " ".join(t for t in texts if t).lower()
    for markers, vendor, preset in _VENDOR_PRESET_HINTS:
        if any(m in blob for m in markers):
            return vendor, preset
    return "", ""


def build_ws_discovery_probe_xml(message_id: Optional[str] = None) -> str:
    """Build an ONVIF WS-Discovery SOAP Probe message with a fresh UUID MessageID."""
    msg_id = message_id or f"uuid:{uuid.uuid4()}"
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<Envelope xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
        'xmlns="http://www.w3.org/2003/05/soap-envelope">'
        "<Header>"
        '<wsa:MessageID xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing">'
        f"{msg_id}</wsa:MessageID>"
        '<wsa:To xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing">'
        "urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>"
        '<wsa:Action xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing">'
        f"{WS_DISCOVERY_ACTION}</wsa:Action>"
        "</Header>"
        "<Body>"
        '<Probe xmlns="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
        '<Types xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        "dn:NetworkVideoTransmitter</Types>"
        "</Probe>"
        "</Body>"
        "</Envelope>"
    )


WS_DISCOVERY_PROBE_XML = build_ws_discovery_probe_xml(
    message_id="uuid:c8b4172a-1dd1-11b2-a083-000c299c8f00"
)


def _local_tag(tag: str) -> str:
    """Return XML local tag name without namespace URI."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _get_local_ipv4_interfaces() -> list[str]:
    """Return deduplicated local non-loopback IPv4 interface addresses."""
    ifaces: list[str] = []
    seen: set[str] = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = str(info[4][0])
        if ip and not ip.startswith("127.") and ip not in seen:
            seen.add(ip)
            ifaces.append(ip)
    primary = _determine_local_ip()
    if primary and not primary.startswith("127.") and primary not in seen:
        ifaces.append(primary)
    return ifaces


def _create_multicast_socket(timeout: float) -> socket.socket:
    """Create and configure a UDP multicast socket for WS-Discovery."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(timeout)
    except Exception:
        sock.close()
        raise
    return sock


def _send_multinic_probes(
    sock: socket.socket,
    payload: bytes,
    multicast_ip: str,
    port: int,
    interfaces: Optional[Iterable[str]] = None,
) -> int:
    """Send WS-Discovery probe on each local IPv4 NIC, falling back to default route."""
    sent = 0
    for iface_ip in (interfaces if interfaces is not None else _get_local_ipv4_interfaces()):
        try:
            sock.setsockopt(
                socket.IPPROTO_IP,
                socket.IP_MULTICAST_IF,
                socket.inet_aton(iface_ip),
            )
            sock.sendto(payload, (multicast_ip, port))
            sent += 1
        except OSError as exc:
            logger.debug("WS-Discovery probe failed on interface %s: %s", iface_ip, exc)
    if sent == 0:
        sock.sendto(payload, (multicast_ip, port))
        sent = 1
    return sent


def _parse_scopes(scopes_text: str) -> tuple[list[str], dict[str, str]]:
    """Extract raw scope tokens and key ONVIF metadata fields (name/hardware/location/mac)."""
    scopes = [s.strip() for s in scopes_text.split() if s.strip()]
    meta: dict[str, str] = {}
    for scope in scopes:
        lower = scope.lower()
        for key in ("name", "hardware", "location"):
            marker = f"onvif://www.onvif.org/{key}/"
            if lower.startswith(marker):
                meta[key] = unquote(scope[len(marker):]).replace("_", " ").strip()
        if lower.startswith("onvif://www.onvif.org/mac/"):
            mac = _normalize_mac(unquote(scope[len("onvif://www.onvif.org/mac/"):]))
            if mac:
                meta["mac"] = mac
        elif lower.startswith("mac:") and "mac" not in meta:
            mac = _normalize_mac(scope[4:])
            if mac:
                meta["mac"] = mac
    return scopes, meta


def _extract_probe_fields(root: ET.Element) -> tuple[list[str], str, str]:
    """Collect XAddrs tokens, concatenated Scopes text, and EndpointReference Address UUID."""
    xaddrs: list[str] = []
    scopes_raw = ""
    epr_uuid = ""
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        text = (elem.text or "").strip()
        if tag == "XAddrs" and text:
            xaddrs.extend(tok for tok in text.split() if tok)
        elif tag == "Scopes" and text:
            scopes_raw = f"{scopes_raw} {text}".strip()
        elif tag == "EndpointReference" and not epr_uuid:
            for child in elem.iter():
                if _local_tag(child.tag) == "Address" and child.text and child.text.strip():
                    epr_uuid = child.text.strip().lower()
                    break
    return xaddrs, scopes_raw, epr_uuid


def _parse_onvif_packet(data: bytes, addr: tuple[str, int]) -> Optional[DiscoveredCamera]:
    """Parse raw WS-Discovery SOAP UDP response bytes via namespace-aware ElementTree."""
    ip = addr[0]
    try:
        root = ET.fromstring(data.decode("utf-8", errors="ignore").strip())
    except ET.ParseError:
        return None
    xaddrs, scopes_raw, onvif_uuid = _extract_probe_fields(root)
    has_probe_match = any(_local_tag(elem.tag) == "ProbeMatch" for elem in root.iter())
    if not has_probe_match and not xaddrs:
        return None
    safe_xaddrs = [redact_source_uri(u) for u in xaddrs]
    xaddr = safe_xaddrs[0] if safe_xaddrs else ""
    scopes, scope_meta = _parse_scopes(scopes_raw)
    name = scope_meta.get("name") or (
        f"ONVIF Camera ({ip})" if "onvif" in xaddr.lower() else f"ONVIF Device ({ip})"
    )
    details: dict[str, object] = {
        "xaddr": xaddr, "xaddrs": safe_xaddrs, "scopes": scopes,
        "raw_addr": addr, "onvif_service": xaddr or f"http://{ip}/onvif/device_service",
    }
    if onvif_uuid:
        details["onvif_uuid"] = onvif_uuid
    if scope_meta.get("mac"):
        details["mac"] = scope_meta["mac"]
    if scope_meta.get("hardware"):
        details["model"] = scope_meta["hardware"]
    if scope_meta.get("location"):
        details["location"] = scope_meta["location"]
    vendor, preset = _infer_vendor_preset(name, scope_meta.get("hardware", ""), scopes_raw)
    if vendor:
        details["vendor"] = vendor
    if preset:
        details["preset"] = preset
    return DiscoveredCamera(
        id=f"onvif_{ip.replace('.', '_')}", name=name,
        source=f"rtsp://{ip}:554/live", type="onvif", ip=ip, port=554, details=details,
    )


def _collect_onvif_responses(sock: socket.socket, timeout: float) -> list[DiscoveredCamera]:
    """Listen for UDP WS-Discovery response packets using monotonic timeout tracking."""
    discovered: list[DiscoveredCamera] = []
    seen_ips: set[str] = set()
    deadline = time.monotonic() + max(0.0, float(timeout))

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready = select.select([sock], [], [], min(0.3, remaining))
        if not ready[0]:
            continue
        try:
            data, addr = sock.recvfrom(65535)
        except TimeoutError:
            break
        except OSError as exc:
            logger.debug("Error receiving ONVIF packet: %s", exc)
            break
        ip = addr[0]
        if ip in seen_ips:
            continue
        cam = _parse_onvif_packet(data, addr)
        if cam is not None:
            seen_ips.add(ip)
            discovered.append(cam)

    return discovered


def probe_onvif_devices(
    timeout: float = 1.5,
    multicast_ip: str = WS_DISCOVERY_MULTICAST_GROUP,
    port: int = WS_DISCOVERY_PORT,
) -> list[DiscoveredCamera]:
    """Broadcast ONVIF WS-Discovery SOAP Probes over UDP and collect NVT responses."""
    sock = _create_multicast_socket(timeout)
    try:
        payload = build_ws_discovery_probe_xml().encode("utf-8")
        _send_multinic_probes(sock, payload, multicast_ip, port)
        return _collect_onvif_responses(sock, timeout)
    except OSError as exc:
        logger.debug("ONVIF WS-Discovery probe failed: %s", exc)
        return []
    finally:
        sock.close()
