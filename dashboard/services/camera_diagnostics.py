#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Central Camera Health & Diagnostics Service.

Provides:
- Thread-safe tracking of camera stream health, failure states, and stack traces.
- Diagnostic error placeholder JPEG synthesis for unopenable or hung feeds.
- Hardware probe and targeted lock release orchestration.
"""

from contextlib import nullcontext
import logging
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any, Union

import cv2
import numpy as np

from dashboard.services.logger_manager import DeduplicatingLogger
from intelligent_tracker.video.uri_redaction import redact_source_uri, redact_text_credentials

logger = logging.getLogger("intelligent_tracker.dashboard.services.camera_diagnostics")


@dataclass
class CameraHealthReport:
    """Structured health and error snapshot for an individual camera channel."""
    camera_id: str
    status: str = "online"  # online, error, degraded, reconnecting, paused, hibernating
    last_error: Optional[str] = None
    error_code: str = "OK"  # OK, FILE_NOT_FOUND, DEVICE_LOCKED, RTSP_TIMEOUT, NO_FRAMES_DECODED, CONFIG_ERROR
    traceback: Optional[str] = None
    suggested_action: Optional[str] = None
    attempted_paths: List[str] = field(default_factory=list)
    failure_count: int = 0
    fps: float = 0.0
    last_updated: float = field(default_factory=time.time)
    diagnostics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CameraHealthManager:
    """
    Singleton service managing camera channel operational telemetry,
    error tracking, failure diagnoses, and hardware release actions.
    """
    _instance = None
    _lock = threading.RLock()

    def __new__(cls, *args, **kwargs):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._reports: Dict[str, CameraHealthReport] = {}
        self._initialized = True

    def set_online(self, camera_id: str, fps: float = 0.0, diagnostics: Optional[Dict[str, Any]] = None):
        """Mark camera channel healthy and reset failure counters."""
        with self._lock:
            report = self._reports.setdefault(camera_id, CameraHealthReport(camera_id=camera_id))
            was_error = (report.status == "error")
            report.status = "online"
            report.last_error = None
            report.error_code = "OK"
            report.traceback = None
            report.suggested_action = None
            report.failure_count = 0
            report.fps = round(fps, 1)
            report.last_updated = time.time()
            if diagnostics:
                report.diagnostics.update(diagnostics)
            if was_error:
                DeduplicatingLogger().reset(f"camera_error:{camera_id}")

    def set_error(
        self, camera_id: str, error_msg: str, error_code: str = "CONFIG_ERROR",
        traceback_str: Optional[str] = None, suggested_action: Optional[str] = None,
        attempted_paths: Optional[List[str]] = None, diagnostics: Optional[Dict[str, Any]] = None,
    ):
        """Record a failure event with diagnostic metadata and remediation hints."""
        safe_msg, safe_tb = redact_text_credentials(error_msg), (redact_text_credentials(traceback_str) if traceback_str else traceback_str)
        with self._lock:
            report = self._reports.setdefault(camera_id, CameraHealthReport(camera_id=camera_id))
            report.status, report.last_error, report.error_code, report.traceback = "error", safe_msg, error_code, safe_tb
            report.suggested_action = suggested_action or self._deduce_remediation(error_code, safe_msg)
            report.failure_count, report.fps, report.last_updated = report.failure_count + 1, 0.0, time.time()
            if attempted_paths: report.attempted_paths = [redact_text_credentials(p) for p in attempted_paths]
            if diagnostics: report.diagnostics.update(diagnostics)
            DeduplicatingLogger().warning_once(f"camera_error:{camera_id}", "Camera [%s] reported error (%s): %s", camera_id, error_code, safe_msg, target_logger=logger)

    def get_health(self, camera_id: str) -> CameraHealthReport:
        """Retrieve health snapshot for a camera channel."""
        with self._lock:
            if camera_id not in self._reports:
                return CameraHealthReport(camera_id=camera_id, status="unknown")
            return self._reports[camera_id]

    def list_reports(self) -> Dict[str, Dict[str, Any]]:
        """Return all tracked camera channel health snapshots."""
        with self._lock:
            return {cid: rep.to_dict() for cid, rep in self._reports.items()}

    def _deduce_remediation(self, error_code: str, error_msg: str) -> str:
        """Produce helpful troubleshooting guidance based on error code."""
        if error_code == "FILE_NOT_FOUND":
            return "Video file missing on host. Ensure the file is placed in data/videos/ or update the path in Cameras Manager."
        if error_code == "DEVICE_UNAVAILABLE":
            return "Camera hardware index is unavailable or disconnected. Connect the camera and click Retry."
        if error_code == "DEVICE_LOCKED":
            return "Camera hardware is locked by another process. Click 'Release Blocked' or select an available device."
        if error_code == "PROBE_TIMEOUT":
            return "Hardware camera probe timed out (DirectShow/MSMF driver lock or high GPU load). Close conflicting camera apps or disable this camera and click Retry."
        if error_code == "RTSP_TIMEOUT":
            return "Network RTSP connection timed out. Verify camera IP, credentials, port 554, and RTSP stream URL."
        if error_code == "NO_FRAMES_DECODED":
            return "Video source connected but no valid frames received. Verify video codec or physical sensor connection."
        if error_code == "INIT_FAILED":
            return "Stream pipeline failed to initialize. Check model/database configuration and click Retry."
        if error_code in ("SYNTHETIC_UNAVAILABLE", "SYNTHETIC_ALIAS") or any(k in (error_msg or "").lower() for k in ("synthetic", "demo", "mock")):
            return "For simulated demo feeds, set Type to 'Synthetic' (source 'synthetic', detector 'mock') and click Save."
        return "Check camera configuration in Cameras Manager (#modal-camera-manager)."

    def create_error_placeholder_jpeg(
        self, camera_id: str, name: str = "Camera", width: int = 640, height: int = 480
    ) -> bytes:
        """Render a dark glass-styled diagnostic error frame displaying error details."""
        report = self.get_health(camera_id)
        img = np.zeros((height, width, 3), dtype=np.uint8)
        img[:] = (22, 26, 35)
        cv2.rectangle(img, (0, 0), (width, 8), (0, 70, 230), -1)

        err_code = report.error_code if report.error_code != "OK" else "OFFLINE"
        cv2.putText(img, f"[!] {err_code}", (40, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 90, 255), 2)
        cv2.putText(img, f"{name} ({camera_id})"[:45], (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (240, 240, 240), 2)

        err_msg = redact_text_credentials(report.last_error or "Source unavailable or configuration mismatch")
        cv2.putText(img, err_msg[:50], (40, 180), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (160, 175, 200), 1)
        if len(err_msg) > 50:
            cv2.putText(img, err_msg[50:100], (40, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (160, 175, 200), 1)

        hint = report.suggested_action or "Click 'Diagnose' or check Cameras Manager."
        cv2.putText(img, "Action:", (40, 280), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 215, 255), 1)
        cv2.putText(img, hint[:60], (40, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 215, 230), 1)
        if len(hint) > 60:
            cv2.putText(img, hint[60:120], (40, 335), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 215, 230), 1)
        cv2.putText(img, "Intelligent Tracker VMS Diagnostics", (40, height - 30), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (100, 115, 130), 1)

        ret, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return buf.tobytes() if ret else b""

    @classmethod
    def release_device_lock(cls, source: Union[str, int]) -> Dict[str, Any]:
        """Release DirectShow COM or process lock on a camera device."""
        from intelligent_tracker.camera_tool import release_camera_by_index

        try:
            idx = int(source)
            return release_camera_by_index(idx, force=False)
        except (ValueError, TypeError):
            # Non-numeric source (e.g. RTSP or file), return status
            return {"status": "skipped", "message": f"Source '{redact_source_uri(source)}' is not a local DirectShow index."}


def _pool_stream_matches(
    cfg: Dict[str, Any], stream_mgr: Any, target_str: str, req_str: str, device_name: Optional[str]
) -> bool:
    """Return True if a running pool stream matches source, resolved source, or device_name."""
    cfg_src = str(cfg.get("source", "")).strip()
    if cfg_src and cfg_src in (target_str, req_str):
        return True
    res_src = getattr(stream_mgr, "_resolved_source", None)
    if res_src is not None and str(res_src).strip() in (target_str, req_str):
        return True
    if device_name:
        cfg_dev = str(cfg.get("device_name") or (cfg.get("details") or {}).get("device_name") or "").strip().lower()
        if cfg_dev and cfg_dev == device_name.strip().lower():
            return True
    return False


def _telemetry_resolution(tel: Dict[str, Any]) -> tuple[int, int]:
    """Read ``source_resolution`` (``WxH`` string or pair) before width/height fallbacks (OBS-098)."""
    src = tel.get("source_resolution")
    if isinstance(src, str):
        w_s, _, h_s = src.lower().partition("x")
        if w_s.strip().isdigit() and h_s.strip().isdigit():
            return int(w_s), int(h_s)
    elif isinstance(src, (list, tuple)) and len(src) == 2 and all(isinstance(v, (int, float)) for v in src):
        return int(src[0]), int(src[1])
    return int(tel.get("width") or 640), int(tel.get("height") or 480)


def _find_active_pool_snapshot(
    pool: Any, target_source: Union[str, int], *,
    requested_source: Optional[Union[str, int]] = None, device_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Reuse snapshot and telemetry from a running pool stream matching source or device_name."""
    import base64
    from dashboard.services.camera_pool_queries import snapshot_pool_streams

    streams = snapshot_pool_streams(pool)
    if not streams:
        return None
    pool_lock = getattr(pool, "_lock", None)
    with pool_lock if pool_lock is not None else nullcontext():
        configs_snap = dict(getattr(pool, "camera_configs", None) or {})
    target_str = str(target_source).strip()
    req_str = str(requested_source).strip() if requested_source is not None else target_str
    for cam_id, stream_mgr in streams.items():
        if not stream_mgr or not stream_mgr.is_running:
            continue
        cfg = configs_snap.get(cam_id, {})
        if not _pool_stream_matches(cfg, stream_mgr, target_str, req_str, device_name):
            continue
        resolved_dev = device_name or cfg.get("device_name") or (cfg.get("details") or {}).get("device_name")
        try:
            jpeg_bytes = stream_mgr.get_latest_frame_jpeg(annotated=False)
        except TypeError:
            jpeg_bytes = stream_mgr.get_latest_frame_jpeg()
        safe_target = redact_source_uri(target_source)
        if not jpeg_bytes:
            return {"success": False, "in_use": True, "error_code": "DEVICE_IN_USE", "error": f"Camera is already in use by channel '{cam_id}' (initializing or hibernating)", "source": safe_target, "resolved_source": safe_target, "active_stream_id": cam_id, "device_name": resolved_dev}
        tel = stream_mgr.get_latest_telemetry()
        w, h = _telemetry_resolution(tel)
        return {"success": True, "in_use": True, "source": safe_target, "resolution": f"{w}x{h}", "width": w, "height": h, "fps": round(float(tel.get("fps") or 30.0), 1), "backend": "Active StreamManager", "device_name": resolved_dev, "snapshot_base64": base64.b64encode(jpeg_bytes).decode("ascii"), "resolved_source": safe_target, "active_stream_id": cam_id, "note": f"Camera is already streaming live in channel '{cam_id}'"}
    return None


def _resolve_test_target(
    target_source: Union[str, int], requested_source: Union[str, int], req_device: Optional[str], pool: Any
) -> tuple[Union[str, int], Optional[str], Optional[Dict[str, Any]]]:
    """Resolve non-network test sources via CameraPathResolver with active pool indices."""
    from dashboard.services.camera_route_helpers import run_bounded_hw_call
    from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError
    from intelligent_tracker.camera_resolver import CameraPathResolver

    is_net_or_synth = isinstance(target_source, str) and (
        target_source.strip().lower() in ("synthetic", "mock", "test", "demo")
        or target_source.lower().startswith(("rtsp://", "rtsps://", "http://", "https://"))
    )
    if is_net_or_synth:
        return target_source, req_device, None
    active_indices = pool.get_active_usb_indices() if (pool and hasattr(pool, "get_active_usb_indices")) else None
    kwargs: Dict[str, Any] = {"device_name": req_device, **({"active_indices": active_indices} if active_indices else {})}
    try:
        resolved_src, meta = run_bounded_hw_call(target_source, str(req_device or target_source), CameraPathResolver.resolve_camera_source, target_source, **kwargs)
    except CameraProbeTimeoutError as exc:
        return target_source, req_device, {"success": False, "source": redact_source_uri(requested_source), "resolved_source": redact_source_uri(target_source), "error": redact_text_credentials(exc), "error_code": "PROBE_TIMEOUT"}
    if meta.get("status") == "error":
        return resolved_src, req_device, {"success": False, "source": redact_source_uri(requested_source), "resolved_source": redact_source_uri(resolved_src), "error": redact_text_credentials(meta.get("error") or meta.get("error_code") or "Camera source unavailable"), "error_code": meta.get("error_code") or "SOURCE_UNAVAILABLE"}
    return resolved_src, meta.get("device_name") or req_device, None


def probe_camera_test_request(
    req: Any, pool: Any = None, device_name: Optional[str] = None
) -> Dict[str, Any]:
    """Probe a candidate camera source or reuse an active pool stream snapshot."""
    from dashboard.services.camera_route_helpers import run_bounded_hw_call
    from dashboard.services.camera_secret_store import resolve_preset_or_source, resolve_test_source
    from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError
    from intelligent_tracker.discovery import build_preset_rtsp_url, test_camera_connection

    req_device = device_name if device_name is not None else getattr(req, "device_name", None)
    requested_source = resolve_preset_or_source(req, build_preset_rtsp_url)
    sec_store = getattr(getattr(pool, "_config_store", None), "secret_store", None)
    target_source = resolve_test_source(sec_store, getattr(req, "camera_id", None), requested_source, getattr(pool, "camera_configs", None))
    if isinstance(target_source, str) and target_source.isdigit():
        target_source = int(target_source)
    target_source, resolved_device_name, err_resp = _resolve_test_target(target_source, requested_source, req_device, pool)
    if err_resp is not None:
        return err_resp
    active = _find_active_pool_snapshot(pool, target_source, requested_source=requested_source, device_name=resolved_device_name)
    if active is not None:
        return active
    try:
        res = run_bounded_hw_call(target_source, str(resolved_device_name or target_source), test_camera_connection, target_source)
    except CameraProbeTimeoutError as exc:
        return {"success": False, "source": redact_source_uri(requested_source), "resolved_source": redact_source_uri(target_source), "error": redact_text_credentials(exc), "error_code": "PROBE_TIMEOUT"}
    res["source"], res["resolved_source"] = redact_source_uri(res.get("source", requested_source)), redact_source_uri(target_source)
    if res.get("error"): res["error"] = redact_text_credentials(res["error"])
    if resolved_device_name:
        res["device_name"] = resolved_device_name
    return res


def _match_active_index(row: dict[str, Any], mgr: Any, active_indices: set[int]) -> Optional[int]:
    """Return the first active USB index matching a camera row or resolved stream source."""
    vs = getattr(mgr, "video_source", None) if mgr is not None else None
    for cand in (row.get("source"), getattr(mgr, "_resolved_source", None) if mgr else None, getattr(vs, "source", None) if vs else None):
        if isinstance(cand, int) and not isinstance(cand, bool) and cand in active_indices:
            return cand
        if isinstance(cand, str) and cand.strip().isdigit() and int(cand.strip()) in active_indices:
            return int(cand.strip())
    return None


def collect_active_usb_metadata(pool: Any, active_indices: set[int]) -> dict[int, dict[str, Any]]:
    """Build USB discovery metadata from active pool streams without probing hardware."""
    from dashboard.services.camera_pool_queries import snapshot_pool_streams
    from intelligent_tracker.camera_device import CameraDeviceHandler

    meta: dict[int, dict[str, Any]] = {}
    streams = snapshot_pool_streams(pool)
    infos_by_idx = {d["index"]: d for d in CameraDeviceHandler.get_device_infos()}
    for row in pool.list_cameras():
        mgr = streams.get(row.get("id"))
        matched_idx = _match_active_index(row, mgr, active_indices)
        if matched_idx is None:
            continue
        res = row.get("resolution", "640x480")
        w, _, h = str(res).partition("x")
        hw_info = infos_by_idx.get(matched_idx)
        hw_name = str(hw_info["name"]) if hw_info and hw_info.get("name") else CameraDeviceHandler.get_friendly_name(matched_idx)
        dev_name = row.get("device_name") or hw_name
        dev_path = str(hw_info.get("device_path", "")) if hw_info else ""
        is_virt = bool(hw_info["is_virtual"]) if (hw_info and "is_virtual" in hw_info) else CameraDeviceHandler.is_virtual_device(dev_name, dev_path)
        backend = (
            getattr(mgr, "_backend", None)
            or getattr(getattr(mgr, "video_source", None), "backend_name", None)
            or row.get("backend")
        )
        entry: dict[str, Any] = {
            "index": matched_idx, "name": dev_name, "device_name": dev_name, "device_path": dev_path,
            "resolution": res, "width": int(w) if w.isdigit() else 640,
            "height": int(h) if h.isdigit() else 480, "fps": float(row.get("fps") or 30.0),
            "is_virtual": is_virt, "in_use": True,
        }
        if backend:
            entry["backend"] = backend
        meta[matched_idx] = entry
    return meta

