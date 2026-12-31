"""Multi-Protocol Camera Discovery Aggregator.

Coordinates concurrent hardware USB capture probing, ONVIF WS-Discovery,
passive/active vendor UDP beacons, and LAN RTSP port sweeping.
"""

from collections.abc import Collection
from typing import Any, Dict, List, Optional

from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.discovery.network import get_arp_table, get_local_subnet_ips
from intelligent_tracker.discovery.onvif import probe_onvif_devices
from intelligent_tracker.discovery.rtsp import discover_rtsp_devices
from intelligent_tracker.discovery.types import DiscoveredCamera
from intelligent_tracker.discovery.usb import find_physical_cameras
from intelligent_tracker.discovery.vendor_beacons import probe_vendor_beacons

_MERGE_DETAIL_KEYS = (
    "vendor", "protocol", "preset", "model", "serial", "firmware",
    "mac", "onvif_uuid", "p2p_only", "bridge_guidance",
)


def _enrich_lan_macs(results: List[DiscoveredCamera]) -> None:
    """Attach best-effort OS ARP MAC addresses to LAN cameras omitting MAC metadata."""
    needs_mac = [
        cam for cam in results
        if cam.ip and not str(cam.ip).startswith("127.") and not cam.details.get("mac")
    ]
    if not needs_mac:
        return
    arp_table = get_arp_table(timeout=1.0)
    if not arp_table:
        return
    for cam in needs_mac:
        mac = arp_table.get(str(cam.ip))
        if mac:
            cam.details["mac"] = mac


def _merge_discovered_by_ip(
    existing: List[DiscoveredCamera],
    incoming: List[DiscoveredCamera],
) -> None:
    """Merge vendor beacon metadata into IP-matched devices; append new devices."""
    by_ip: Dict[str, DiscoveredCamera] = {c.ip: c for c in existing if c.ip}
    for cam in incoming:
        if cam.ip and cam.ip in by_ip:
            target = by_ip[cam.ip]
            for key in _MERGE_DETAIL_KEYS:
                if key in cam.details and key not in target.details:
                    target.details[key] = cam.details[key]
            if cam.details.get("model") and target.name.startswith(("ONVIF Device", "ONVIF Camera")):
                target.name = cam.name
            continue
        existing.append(cam)
        if cam.ip:
            by_ip[cam.ip] = cam


def _resolve_empty_fallbacks(mock_fallback: bool) -> List[DiscoveredCamera]:
    """Generate synthetic or Docker notice fallback camera when no devices are detected."""
    if CameraDeviceHandler.is_container_environment():
        return [
            DiscoveredCamera(
                id="docker_notice",
                name="Host USB Camera Pass-through Required (Docker)",
                source="synthetic",
                type="synthetic",
                resolution="640x480",
                fps=30.0,
                details={
                    "notes": (
                        "Container has no /dev/video* devices mapped. "
                        "Run on host OS (`python main.py`) to access USB webcams."
                    )
                },
            )
        ]
    if mock_fallback:
        return [
            DiscoveredCamera(
                id="synthetic_01",
                name="Synthetic Test Feed (Simulation)",
                source="synthetic",
                type="synthetic",
                resolution="640x480",
                fps=30.0,
                details={"notes": "Synthetic fallback camera for automated testing"},
            )
        ]
    return []


def discover_all_cameras(
    include_usb: bool = True,
    include_onvif: bool = True,
    include_lan_rtsp: bool = True,
    mock_fallback: bool = False,
    active_indices: Optional[Collection[int]] = None,
    active_devices: Optional[Dict[int, Dict[str, Any]]] = None,
    include_vendor_beacons: bool = True,
) -> List[DiscoveredCamera]:
    """Scan USB webcams, ONVIF devices, vendor LAN beacons, and open RTSP LAN ports."""
    results: List[DiscoveredCamera] = []

    if include_usb:
        results.extend(
            find_physical_cameras(
                active_indices=active_indices,
                active_devices=active_devices,
            )
        )

    if include_onvif:
        results.extend(probe_onvif_devices(timeout=1.0))

    if include_vendor_beacons:
        _merge_discovered_by_ip(results, probe_vendor_beacons(timeout=0.8))

    if include_lan_rtsp:
        existing_ips = {c.ip for c in results if c.ip}
        _, subnet_ips = get_local_subnet_ips(max_hosts=32)
        filtered_ips = [ip for ip in subnet_ips if ip not in existing_ips]
        results.extend(discover_rtsp_devices(subnet_ips=filtered_ips, timeout=0.2, max_workers=24))

    if include_onvif or include_vendor_beacons or include_lan_rtsp:
        _enrich_lan_macs(results)

    if not results:
        results.extend(_resolve_empty_fallbacks(mock_fallback))

    return results
