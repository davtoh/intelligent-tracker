"""Physical Hardware & USB Webcam Discovery Module.

Probes local video capture indices across OS-specific backends
(DirectShow on Windows, V4L2 on Linux, AVFoundation on macOS).
"""

import sys
from collections.abc import Collection
from typing import Any, Dict, List, Optional

from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError, run_bounded_camera_probe
from intelligent_tracker.discovery.types import DiscoveredCamera


def find_physical_cameras(
    max_devices: int = 6,
    active_indices: Optional[Collection[int]] = None,
    active_devices: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[DiscoveredCamera]:
    """Probe physical USB webcams under the isolated ``discover-usb`` guard scope."""
    discovered: List[DiscoveredCamera] = []
    try:
        usb_devs = run_bounded_camera_probe(
            CameraDeviceHandler.discover_usb_cameras,
            max_devices=max_devices,
            active_indices=active_indices,
            active_devices=active_devices,
            label="discover-usb",
            scope="discover-usb",
        )
    except CameraProbeTimeoutError:
        return []
    backend_default = "DirectShow" if sys.platform.startswith("win") else ("AVFoundation" if sys.platform == "darwin" else "V4L2")
    for dev in usb_devs:
        idx = dev["index"]
        in_use = bool(dev.get("in_use", False))
        is_virtual = bool(dev.get("is_virtual", False))
        dev_name = dev.get("device_name") or dev.get("name") or f"USB Camera {idx}"
        discovered.append(DiscoveredCamera(
            id=f"usb_{idx}", name=dev.get("name") or f"USB Camera {idx}", source=idx,
            type="virtual" if is_virtual else "usb",
            resolution=dev.get("resolution", "640x480"), fps=dev.get("fps", 30.0),
            status="in_use" if in_use else "available",
            details={
                "index": idx, "device_name": dev_name, "device_path": dev.get("device_path", ""),
                "backend": dev.get("backend", backend_default), "is_virtual": is_virtual, "in_use": in_use,
            },
        ))
    return discovered

