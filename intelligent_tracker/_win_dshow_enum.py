#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Windows DirectShow camera enumeration in cv2.CAP_DSHOW index order."""

import ctypes
import logging
import re
import shutil
import subprocess
import sys
from typing import Any, List, Optional

logger = logging.getLogger("intelligent_tracker.camera_device")

_CLSID_SYSTEM_DEVICE_ENUM = "{62BE5D10-60EB-11d0-BD3B-00A0C911CE86}"
_IID_ICREATE_DEV_ENUM = "{29840822-5B84-11D0-BD3B-00A0C911CE86}"
_CLSID_VIDEO_INPUT_CATEGORY = "{860BB310-5D01-11D0-BD3B-00A0C911CE86}"
_IID_IPROPERTY_BAG = "{55272A00-42CB-11CE-8135-00AA004BB851}"
_CLSCTX_INPROC_SERVER = 1
_COINIT_MULTITHREADED = 0x0
_VT_BSTR = 8


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, text: str) -> "_GUID":
        parts = text.strip("{}").split("-")
        d4_hex = parts[3] + parts[4]
        d4 = (ctypes.c_ubyte * 8)(*[int(d4_hex[i:i + 2], 16) for i in range(0, 16, 2)])
        return cls(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16), d4)


class _VARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("wReserved2", ctypes.c_uint16),
        ("wReserved3", ctypes.c_uint16),
        ("val", ctypes.c_void_p),
        ("pad", ctypes.c_void_p),
    ]


def _build_entry(index: int, name: str, device_path: str = "") -> dict[str, Any]:
    """Construct a canonical Windows DirectShow camera device dictionary."""
    from intelligent_tracker.camera_device_enum import is_virtual_camera_entry

    clean_name = str(name or "").strip() or f"USB Camera {index}"
    clean_path = str(device_path or "").strip()
    return {
        "index": index,
        "name": clean_name,
        "device_path": clean_path,
        "is_virtual": is_virtual_camera_entry(clean_name, clean_path),
        "backend": "DirectShow",
    }


def _com_vtable_fn(obj_ptr: ctypes.c_void_p, slot: int, restype: Any, *argtypes: Any) -> Any:
    vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])


def _com_release(obj_ptr: ctypes.c_void_p) -> None:
    if obj_ptr and obj_ptr.value:
        _com_vtable_fn(obj_ptr, 2, ctypes.c_uint32)(obj_ptr)


def _read_prop_bstr(prop_bag: ctypes.c_void_p, oleaut32: Any, prop_name: str) -> str:
    read_fn = _com_vtable_fn(
        prop_bag, 3, ctypes.c_long,
        ctypes.c_wchar_p, ctypes.POINTER(_VARIANT), ctypes.c_void_p,
    )
    var = _VARIANT()
    if read_fn(prop_bag, prop_name, ctypes.byref(var), None) != 0:
        return ""
    try:
        return ctypes.wstring_at(var.val) if (var.vt == _VT_BSTR and var.val) else ""
    finally:
        oleaut32.VariantClear(ctypes.byref(var))


def _read_moniker_entry(moniker: ctypes.c_void_p, ole32: Any, oleaut32: Any, idx: int) -> dict[str, Any]:
    """Extract FriendlyName and moniker display/device path from an IMoniker."""
    get_disp = _com_vtable_fn(
        moniker, 20, ctypes.c_long,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p),
    )
    disp_ptr = ctypes.c_wchar_p()
    disp_name = ""
    if get_disp(moniker, None, None, ctypes.byref(disp_ptr)) == 0 and disp_ptr.value:
        disp_name = disp_ptr.value
        ole32.CoTaskMemFree(disp_ptr)

    prop_bag = ctypes.c_void_p()
    friendly, dev_path = "", ""
    try:
        bind_storage = _com_vtable_fn(
            moniker, 9, ctypes.c_long,
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
        )
        iid_bag = _GUID.from_string(_IID_IPROPERTY_BAG)
        if bind_storage(moniker, None, None, ctypes.byref(iid_bag), ctypes.byref(prop_bag)) == 0 and prop_bag.value:
            friendly = _read_prop_bstr(prop_bag, oleaut32, "FriendlyName")
            dev_path = _read_prop_bstr(prop_bag, oleaut32, "DevicePath")
    finally:
        _com_release(prop_bag)
    return _build_entry(idx, friendly, dev_path or disp_name)


def _create_video_class_enumerator(ole32: Any) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
    """Create ICreateDevEnum and its IEnumMoniker for VideoInputDeviceCategory."""
    co_create = ole32.CoCreateInstance
    co_create.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    co_create.restype = ctypes.c_long
    dev_enum = ctypes.c_void_p()
    enum_moniker = ctypes.c_void_p()
    clsid_enum = _GUID.from_string(_CLSID_SYSTEM_DEVICE_ENUM)
    iid_enum = _GUID.from_string(_IID_ICREATE_DEV_ENUM)
    if co_create(ctypes.byref(clsid_enum), None, _CLSCTX_INPROC_SERVER, ctypes.byref(iid_enum), ctypes.byref(dev_enum)) != 0 or not dev_enum.value:
        return dev_enum, enum_moniker
    create_cls = _com_vtable_fn(
        dev_enum, 3, ctypes.c_long,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
    )
    clsid_cat = _GUID.from_string(_CLSID_VIDEO_INPUT_CATEGORY)
    create_cls(dev_enum, ctypes.byref(clsid_cat), ctypes.byref(enum_moniker), 0)
    return dev_enum, enum_moniker


def _iter_monikers(enum_moniker: ctypes.c_void_p, ole32: Any, oleaut32: Any) -> List[dict[str, Any]]:
    """Iterate an IEnumMoniker and collect DirectShow camera entries in order."""
    next_fn = _com_vtable_fn(
        enum_moniker, 3, ctypes.c_long,
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
    )
    devices: List[dict[str, Any]] = []
    while True:
        moniker, fetched = ctypes.c_void_p(), ctypes.c_uint32(0)
        if next_fn(enum_moniker, 1, ctypes.byref(moniker), ctypes.byref(fetched)) != 0 or fetched.value == 0 or not moniker.value:
            break
        try:
            devices.append(_read_moniker_entry(moniker, ole32, oleaut32, len(devices)))
        finally:
            _com_release(moniker)
    return devices


def enumerate_dshow_com() -> Optional[List[dict[str, Any]]]:
    """Enumerate Windows DirectShow video capture devices via COM ICreateDevEnum."""
    if not sys.platform.startswith("win"):
        return None
    try:
        ole32, oleaut32 = ctypes.windll.ole32, ctypes.windll.oleaut32
        oleaut32.VariantClear.argtypes = [ctypes.POINTER(_VARIANT)]
        oleaut32.VariantClear.restype = ctypes.c_long
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole32.CoInitializeEx.restype = ctypes.c_long
        need_uninit = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED) in (0, 1)
    except Exception as exc:
        logger.debug("DirectShow COM init unavailable: %s", exc)
        return None

    dev_enum, enum_moniker = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        dev_enum, enum_moniker = _create_video_class_enumerator(ole32)
        if not dev_enum.value:
            return None
        return _iter_monikers(enum_moniker, ole32, oleaut32) if enum_moniker.value else []
    except Exception as exc:
        logger.debug("DirectShow COM enumeration error: %s", exc)
        return None
    finally:
        _com_release(enum_moniker)
        _com_release(dev_enum)
        if need_uninit:
            ole32.CoUninitialize()


def parse_ffmpeg_dshow_output(output: str) -> List[dict[str, Any]]:
    """Parse ffmpeg -list_devices true -f dshow -i dummy output into structured entries."""
    devices: List[dict[str, Any]] = []
    in_video_section = False
    for line in str(output or "").splitlines():
        if "DirectShow video devices" in line:
            in_video_section = True
            continue
        if "DirectShow audio devices" in line:
            in_video_section = False
            continue
        if "(video)" in line:
            match = re.search(r'"([^"]+)"\s*\(video\)', line)
            if match:
                devices.append(_build_entry(len(devices), match.group(1), ""))
        elif "Alternative name" in line and devices:
            match = re.search(r'"([^"]+)"', line)
            if match and not devices[-1]["device_path"]:
                devices[-1] = _build_entry(devices[-1]["index"], devices[-1]["name"], match.group(1))
        elif in_video_section and "(audio)" not in line:
            match = re.search(r'"([^"]+)"', line)
            if match:
                devices.append(_build_entry(len(devices), match.group(1), ""))
    return devices


def enumerate_dshow_ffmpeg(timeout: float = 1.5) -> Optional[List[dict[str, Any]]]:
    """Bounded ffmpeg -f dshow fallback when DirectShow COM is unavailable."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
        return parse_ffmpeg_dshow_output((proc.stderr or "") + "\n" + (proc.stdout or ""))
    except Exception as exc:
        logger.debug("DirectShow ffmpeg fallback error: %s", exc)
        return None


def enumerate_dshow_registry() -> List[dict[str, Any]]:
    """Last-resort DirectShow enumeration via Windows Registry CLSID Instance keys."""
    devices: List[dict[str, Any]] = []
    clsid = r"CLSID\{860BB310-5D01-11D0-BD3B-00A0C911CE86}\Instance"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, clsid) as key:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                    with winreg.OpenKey(key, sub) as subkey:
                        try:
                            fname, _ = winreg.QueryValueEx(subkey, "FriendlyName")
                            if fname:
                                devices.append(_build_entry(len(devices), str(fname), sub))
                        except OSError:
                            pass
                    i += 1
                except OSError:
                    break
    except Exception as exc:
        logger.debug("Windows DirectShow registry enumeration error: %s", exc)
    return devices


def enumerate_windows_devices() -> List[dict[str, Any]]:
    """Enumerate Windows DirectShow cameras via COM, ffmpeg fallback, or registry."""
    com_devices = enumerate_dshow_com()
    if com_devices is not None:
        return com_devices
    ff_devices = enumerate_dshow_ffmpeg()
    if ff_devices is not None:
        return ff_devices
    return enumerate_dshow_registry()
