#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Sturdy Hardware Camera Device Handler.

Provides centralized, thread-safe camera hardware acquisition, device discovery,
multi-backend fallback (DirectShow -> Media Foundation -> V4L2 -> AVFoundation),
and safe release with driver cooldowns to prevent COM unbind collisions on Windows.
"""

import logging
import os
import sys
import threading
import time
from collections.abc import Collection
from typing import Any, Dict, List, Optional, Tuple, Union

import cv2
import numpy as np

from intelligent_tracker.camera_device_enum import (
    bounded_device_lock,
    enumerate_camera_devices,
    get_darwin_device_names,
    get_linux_device_names,
    get_windows_device_names,
    is_virtual_camera_entry,
    read_warmup_frame,
)

logger = logging.getLogger("intelligent_tracker.camera_device")


def _default_backend_name() -> str:
    if sys.platform.startswith("win"):
        return "DirectShow"
    return "AVFoundation" if sys.platform == "darwin" else "V4L2"


def _lookup_device_info(infos: List[Dict[str, Any]], index: int) -> Optional[Dict[str, Any]]:
    for info in infos:
        if info.get("index") == index:
            return info
    return infos[index] if 0 <= index < len(infos) else None


def _configure_capture_resolution(
    cap: cv2.VideoCapture, width: Optional[int], height: Optional[int]
) -> None:
    """Apply target frame dimensions to capture device if requested."""
    if width and height and cap and cap.isOpened():
        try:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
        except Exception:
            pass


def _open_string_source(
    source: str, width: Optional[int], height: Optional[int], release_fn: Any
) -> Tuple[Optional[cv2.VideoCapture], str]:
    """Open a file path or network stream source."""
    is_net = source.lower().startswith(("rtsp://", "rtsps://", "http://", "https://"))
    backend = cv2.CAP_FFMPEG if is_net else 0
    cap = cv2.VideoCapture(source, backend) if backend else cv2.VideoCapture(source)
    if cap and cap.isOpened():
        _configure_capture_resolution(cap, width, height)
        return cap, "FFMPEG" if backend else "DEFAULT"
    release_fn(cap, settle_delay=0.05)
    return None, "FAILED"


def _is_container_environment() -> bool:
    """Return True if executing inside a Docker or OCI container."""
    return (
        os.path.exists("/.dockerenv")
        or os.environ.get("CONTAINER") == "docker"
        or os.path.exists("/run/.containerenv")
    )


class CameraDeviceHandler:
    """Centralized, thread-safe hardware video capture manager."""

    # Process-wide lock to prevent concurrent device acquisition collisions on Windows COM
    _device_lock = threading.RLock()
    is_container_environment = staticmethod(_is_container_environment)

    @classmethod
    def get_preferred_backends(cls) -> List[int]:
        """Return prioritized list of OpenCV VideoCapture backend APIs for current OS."""
        if sys.platform.startswith("win"):
            # DirectShow first for predictable low-latency frame polling, then Media Foundation, then ANY
            return [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
        elif sys.platform.startswith("linux"):
            backend_v4l2 = getattr(cv2, "CAP_V4L2", 0)
            return [backend_v4l2, cv2.CAP_ANY] if backend_v4l2 else [cv2.CAP_ANY]
        elif sys.platform == "darwin":
            backend_av = getattr(cv2, "CAP_AVFOUNDATION", 0)
            return [backend_av, cv2.CAP_ANY] if backend_av else [cv2.CAP_ANY]
        return [cv2.CAP_ANY]

    @classmethod
    def safe_release(cls, cap: Optional[cv2.VideoCapture], settle_delay: float = 0.25) -> None:
        """
        Safely release a cv2.VideoCapture instance and wait for OS driver graph unbind.
        DirectShow COM on Windows requires ~0.25s to teardown before a device can be re-opened.
        """
        acquired = cls._device_lock.acquire(timeout=2.0)
        try:
            if cap is None:
                return
            try:
                if hasattr(cap, "isOpened") and cap.isOpened():
                    cap.release()
                elif hasattr(cap, "release"):
                    cap.release()
            except Exception as e:
                logger.debug("Exception while releasing capture: %s", e)
            finally:
                if sys.platform.startswith("win") and settle_delay > 0:
                    time.sleep(settle_delay)
        finally:
            if acquired:
                cls._device_lock.release()

    @classmethod
    def validate_frame(cls, frame: Optional[np.ndarray], min_std: float = 0.5) -> bool:
        """
        Validate that a captured frame contains real, decoded image data
        rather than an empty buffer, uninitialized array, or pitch-black sensor fault.
        """
        if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
            return False
        if frame.ndim >= 2:
            try:
                # Fast variance check: active physical sensors have non-zero lighting variance
                return bool(frame.std() >= min_std or frame.max() > 5)
            except Exception:
                return True
        return True

    @classmethod
    def open_camera(
        cls,
        source: Union[int, str],
        preferred_backend: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        test_read: bool = True,
        require_physical: bool = False,
    ) -> Tuple[Optional[cv2.VideoCapture], str]:
        """Open video capture device with automatic backend fallback and dimension configuration."""
        if isinstance(source, str) and source.isdigit():
            source = int(source)
        if isinstance(source, str):
            return _open_string_source(source, width, height, cls.safe_release)
        with bounded_device_lock(cls._device_lock) as acquired:
            if not acquired:
                logger.warning("Device lock busy (wedged hardware probe); refusing open for device #%s", source)
                return None, "DEVICE_LOCKED"
            if require_physical:
                entry = _lookup_device_info(cls.get_device_infos(), source)
                if entry is not None and entry.get("is_virtual", False):
                    return None, "VIRTUAL_REJECTED"
            backends = [preferred_backend] if preferred_backend is not None else cls.get_preferred_backends()
            for b in backends:
                try:
                    cap = cv2.VideoCapture(source, b) if b != cv2.CAP_ANY else cv2.VideoCapture(source)
                    if cap and cap.isOpened():
                        if not test_read or read_warmup_frame(cap, cls.validate_frame):
                            _configure_capture_resolution(cap, width, height)
                            return cap, getattr(cap, "getBackendName", lambda: str(b))()
                        cls.safe_release(cap, settle_delay=0.15)
                    else:
                        cls.safe_release(cap, settle_delay=0.05)
                except Exception as e:
                    logger.debug("Backend %s failed for device #%s: %s", b, source, e)
                    cls.safe_release(None, settle_delay=0.05)
            return None, "FAILED"

    @classmethod
    def get_device_infos(cls) -> List[Dict[str, Any]]:
        """Enumerate structured camera device metadata for the current OS."""
        if getattr(cls.get_device_names, "__func__", None) is not _ORIG_GET_DEVICE_NAMES:
            return [
                {
                    "index": i,
                    "name": n,
                    "device_path": "",
                    "is_virtual": cls.is_virtual_device(n),
                    "backend": _default_backend_name(),
                }
                for i, n in enumerate(cls.get_device_names())
            ]
        return enumerate_camera_devices()

    @classmethod
    def get_device_names(cls) -> List[str]:
        """Enumerate friendly hardware names of connected video devices for current OS."""
        if sys.platform.startswith("win"):
            return get_windows_device_names()
        if sys.platform.startswith("linux"):
            return get_linux_device_names()
        if sys.platform == "darwin":
            return get_darwin_device_names()
        return []

    @classmethod
    def get_friendly_name(cls, index: int) -> str:
        """Return the friendly device name at index, or fallback to 'USB Camera {index}'."""
        infos = cls.get_device_infos()
        for info in infos:
            if info.get("index") == index and info.get("name"):
                return str(info["name"])
        if 0 <= index < len(infos) and infos[index].get("name"):
            return str(infos[index]["name"])
        return f"USB Camera {index}"

    @classmethod
    def is_virtual_device(cls, name: str, device_path: str = "") -> bool:
        """Return True if device name or moniker path corresponds to a virtual camera."""
        return is_virtual_camera_entry(name, device_path)

    @classmethod
    def probe_device(cls, index: int) -> Optional[Dict[str, Any]]:
        """Probe a single camera index safely without driver locking."""
        with bounded_device_lock(cls._device_lock) as acquired:
            if not acquired:
                return None
            cap, backend_name = cls.open_camera(index, test_read=True)
            if not cap or not cap.isOpened():
                return None
            try:
                w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 480)
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                fps = 30.0 if (fps <= 0.0 or np.isnan(fps)) else fps
                entry = _lookup_device_info(cls.get_device_infos(), index)
                friendly_name = str(entry["name"]) if entry and entry.get("name") else cls.get_friendly_name(index)
                device_path = str(entry.get("device_path", "")) if entry else ""
                is_virt = bool(entry["is_virtual"]) if (entry and "is_virtual" in entry) else cls.is_virtual_device(friendly_name, device_path)
                return {
                    "index": index, "name": friendly_name, "device_name": friendly_name, "device_path": device_path,
                    "resolution": f"{w}x{h}", "width": w, "height": h, "fps": round(fps, 1),
                    "backend": backend_name, "valid": True, "is_virtual": is_virt,
                }
            finally:
                cls.safe_release(cap, settle_delay=0.25)

    @classmethod
    def discover_usb_cameras(
        cls,
        max_devices: int = 6,
        active_indices: Optional[Collection[int]] = None,
        active_devices: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Probe USB/local cameras sequentially, skipping active indices to avoid COM contention."""
        skip = set(active_indices or ())
        if active_devices:
            skip.update(active_devices.keys())
        backend_default = _default_backend_name()
        infos = cls.get_device_infos()
        with bounded_device_lock(cls._device_lock) as acquired:
            discovered = []
            for idx in range(max_devices):
                if idx in skip:
                    meta = dict((active_devices or {}).get(idx) or {})
                    entry = _lookup_device_info(infos, idx)
                    name = meta.get("device_name") or meta.get("name") or cls.get_friendly_name(idx)
                    dev_path = meta.get("device_path") or (entry.get("device_path", "") if entry else "")
                    is_virt = meta["is_virtual"] if "is_virtual" in meta else (
                        bool(entry["is_virtual"]) if (entry and "is_virtual" in entry) else cls.is_virtual_device(name, dev_path)
                    )
                    discovered.append({
                        "index": idx, "name": name, "device_name": meta.get("device_name") or name,
                        "device_path": dev_path,
                        "resolution": meta.get("resolution", "640x480"), "width": meta.get("width", 640),
                        "height": meta.get("height", 480), "fps": meta.get("fps", 30.0),
                        "backend": meta.get("backend", backend_default),
                        "valid": True, "in_use": True, "is_virtual": is_virt,
                    })
                    continue
                if not acquired:
                    continue
                dev_info = cls.probe_device(idx)
                if dev_info:
                    discovered.append(dev_info)
                if sys.platform.startswith("win"):
                    time.sleep(0.1)
            return discovered

    @classmethod
    def find_first_working_camera(
        cls,
        max_devices: int = 6,
        prefer_physical: bool = True,
        active_indices: Optional[Collection[int]] = None,
        candidate_indices: Optional[Collection[int]] = None,
    ) -> Optional[int]:
        """Find first working camera index; never falls through to virtual when prefer_physical=True."""
        skip = set(active_indices or ())
        infos = cls.get_device_infos()
        if candidate_indices is not None:
            candidates = list(dict.fromkeys(int(i) for i in candidate_indices))
        else:
            physical_first = (
                [int(d["index"]) for d in infos if 0 <= int(d["index"]) < max_devices and not d.get("is_virtual", False)]
                if (prefer_physical and infos)
                else []
            )
            candidates = list(dict.fromkeys([*physical_first, *range(max_devices)]))
        with bounded_device_lock(cls._device_lock) as acquired:
            if not acquired:
                return None
            for pos, idx in enumerate(candidates):
                if idx in skip:
                    entry = _lookup_device_info(infos, idx)
                    if entry is not None and (not prefer_physical or not entry.get("is_virtual", False)):
                        logger.info("Selected camera #%d (%s)", idx, entry.get("name", ""))
                        return idx
                    continue
                dev_info = cls.probe_device(idx)
                if dev_info and (not prefer_physical or not dev_info.get("is_virtual", False)):
                    logger.info("Selected camera #%d (%s)", dev_info.get("index"), dev_info.get("name"))
                    return dev_info.get("index")
                if sys.platform.startswith("win") and pos + 1 < len(candidates):
                    time.sleep(0.1)
            return None

    @classmethod
    def resolve_source(
        cls,
        source: Union[int, str],
        device_name: Optional[str] = None,
        prefer_physical: bool = True,
    ) -> Union[int, str]:
        """Resolve source identifier by delegating to canonical CameraPathResolver."""
        from intelligent_tracker.camera_resolver import CameraPathResolver

        resolved, _ = CameraPathResolver.resolve_camera_source(
            source, device_name=device_name, prefer_physical=prefer_physical
        )
        return resolved


_ORIG_GET_DEVICE_NAMES = getattr(CameraDeviceHandler.get_device_names, "__func__", None)
