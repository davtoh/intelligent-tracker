#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""OS-specific hardware camera device enumeration helpers."""

import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import threading
from typing import Any, List

from intelligent_tracker._win_dshow_enum import enumerate_windows_devices

logger = logging.getLogger("intelligent_tracker.camera_device")

VIRTUAL_CAMERA_KEYWORDS = (
    "virtual",
    "obs",
    "gopro webcam",
    "unity",
    "vysor",
    "droidcam",
    "splitcam",
    "manycam",
    "snap camera",
    "epoccam",
    "iriun",
    "camo",
    "nvidia broadcast",
    "v4l2loopback",
)


def is_virtual_camera_entry(name: str, device_path: str = "") -> bool:
    """Classify whether a camera entry is a software/virtual loopback device."""
    name_lower = str(name or "").lower()
    path_lower = str(device_path or "").lower()
    if "@device_sw_" in path_lower or "@device:sw:" in path_lower:
        return True
    if any(k in name_lower or k in path_lower for k in VIRTUAL_CAMERA_KEYWORDS):
        return True
    return False


def _read_text_file(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _linux_is_loopback(v4l_dir: str, name: str) -> bool:
    uevent = _read_text_file(os.path.join(v4l_dir, "device", "uevent"))
    dev_link = ""
    try:
        dev_link = os.path.realpath(os.path.join(v4l_dir, "device"))
    except OSError:
        pass
    return is_virtual_camera_entry(name, f"{uevent} {dev_link}")


def enumerate_linux_devices(sysfs_root: str = "/sys/class/video4linux") -> List[dict[str, Any]]:
    """Enumerate V4L2 capture cameras in numeric /dev/video<N> order."""
    devices: List[dict[str, Any]] = []
    try:
        if not os.path.isdir(sysfs_root):
            return devices
        numbered: list[tuple[int, str]] = []
        for entry in os.listdir(sysfs_root):
            match = re.fullmatch(r"video(\d+)", entry)
            if match:
                numbered.append((int(match.group(1)), os.path.join(sysfs_root, entry)))
        for dev_num, v4l_dir in sorted(numbered, key=lambda pair: pair[0]):
            index_file = os.path.join(v4l_dir, "index")
            if os.path.isfile(index_file) and _read_text_file(index_file) != "0":
                continue
            name = _read_text_file(os.path.join(v4l_dir, "name"))
            if not name:
                continue
            devices.append({
                "index": dev_num,
                "name": name,
                "device_path": f"/dev/video{dev_num}",
                "is_virtual": _linux_is_loopback(v4l_dir, name),
                "backend": "V4L2",
            })
    except Exception as exc:
        logger.debug("Linux v4l2 device enumeration error: %s", exc)
    return devices


def enumerate_darwin_devices() -> List[dict[str, Any]]:
    """Bounded macOS AVFoundation camera enumeration preserving duplicate models."""
    devices: List[dict[str, Any]] = []
    try:
        proc = subprocess.run(
            ["system_profiler", "SPCameraDataType", "-json"],
            capture_output=True, text=True, timeout=3.0, check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return devices
        payload = json.loads(proc.stdout)
        for item in payload.get("SPCameraDataType", []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("_name") or item.get("spcamera_model-id") or "").strip()
            if not name:
                continue
            unique_id = str(item.get("spcamera_unique-id") or item.get("spcamera_model-id") or "").strip()
            devices.append({
                "index": len(devices),
                "name": name,
                "device_path": unique_id,
                "is_virtual": is_virtual_camera_entry(name, unique_id),
                "backend": "AVFoundation",
            })
    except Exception as exc:
        logger.debug("macOS SPCameraDataType enumeration error: %s", exc)
    return devices


def enumerate_camera_devices() -> List[dict[str, Any]]:
    """Enumerate structured camera device metadata for the current operating system."""
    if sys.platform.startswith("win"):
        return enumerate_windows_devices()
    if sys.platform.startswith("linux"):
        return enumerate_linux_devices()
    if sys.platform == "darwin":
        return enumerate_darwin_devices()
    return []


def get_windows_device_names() -> List[str]:
    """Enumerate DirectShow camera friendly names in cv2.CAP_DSHOW index order."""
    return [d["name"] for d in enumerate_windows_devices()]


def get_linux_device_names() -> List[str]:
    """Enumerate V4L2 camera friendly names from /sys/class/video4linux."""
    return [d["name"] for d in enumerate_linux_devices()]


def get_darwin_device_names() -> List[str]:
    """Bounded macOS camera enumeration via system_profiler SPCameraDataType."""
    return [d["name"] for d in enumerate_darwin_devices()]


def read_warmup_frame(
    cap: Any,
    validate_fn: Callable[[Any], bool],
    max_frames: int = 8,
    max_wait_s: float = 2.0,
) -> bool:
    """Drain up to max_frames black warmup frames (bounded by max_wait_s) from a USB sensor."""
    deadline = time.monotonic() + max(0.05, float(max_wait_s))
    for attempt in range(max(1, int(max_frames))):
        ret, frame = cap.read()
        if not ret:
            return False
        if validate_fn(frame):
            return True
        if attempt + 1 >= max_frames or time.monotonic() >= deadline:
            break
        time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
    return False


@contextmanager
def bounded_device_lock(lock: threading.RLock, timeout: float = 2.0) -> Iterator[bool]:
    """Acquire device COM lock with a hard timeout so a wedged driver probe cannot deadlock callers."""
    acquired = lock.acquire(timeout=max(0.05, float(timeout)))
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()
