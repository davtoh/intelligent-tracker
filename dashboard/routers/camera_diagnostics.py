#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Camera Diagnostics & Lock Management API Router.

Provides:
- Per-camera detailed diagnostic health inspection and stack trace retrieval.
- Targeted camera hardware lock release and worker process termination.
- Instant camera source probing and multi-channel system health summaries.
"""

import asyncio
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException

from dashboard.camera_pool import CameraPool
from dashboard.dependencies import get_camera_pool
from dashboard.services.camera_diagnostics import CameraHealthManager
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.video.uri_redaction import redact_source_uri, redact_text_credentials

logger = logging.getLogger("intelligent_tracker.dashboard.routers.camera_diagnostics")

router = APIRouter(prefix="/api/cameras", tags=["Camera Diagnostics"])


@router.get("/diagnostics/summary")
async def get_diagnostics_summary(
    pool: Optional[CameraPool] = Depends(get_camera_pool),
) -> Dict[str, Any]:
    """Summary of operational health across all registered camera streams."""
    cameras = pool.list_cameras() if pool else []
    total = len(cameras)
    online = sum(1 for c in cameras if c.get("status") == "online")
    errors = sum(1 for c in cameras if c.get("status") == "error")
    paused = sum(1 for c in cameras if c.get("status") == "paused")

    health_mgr = CameraHealthManager()
    reports = health_mgr.list_reports()

    return {
        "total_cameras": total,
        "online_count": online,
        "error_count": errors,
        "paused_count": paused,
        "reports": reports,
    }


@router.get("/{camera_id}/diagnostics")
async def get_camera_diagnostics(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
) -> Dict[str, Any]:
    """Fetch structured health telemetry, stack traces, and suggested fixes for a camera."""
    cfg = pool.camera_configs.get(camera_id) if pool else None

    health_mgr = CameraHealthManager()
    report = health_mgr.get_health(camera_id).to_dict()

    if cfg:
        report["name"] = cfg.get("name", camera_id)
        report["source"] = redact_source_uri(cfg.get("source"))
        report["type"] = cfg.get("type", "rtsp")
        report["device_name"] = cfg.get("device_name") or (cfg.get("details") or {}).get("device_name")
        report["enabled"] = cfg.get("enabled", True)
    elif report.get("status") == "unknown":
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found in VMS pool")

    if report.get("last_error"):
        report["last_error"] = redact_text_credentials(report["last_error"])
    if report.get("traceback"):
        report["traceback"] = redact_text_credentials(report["traceback"])
    return report


def _is_physical_only_source(source: str | int) -> bool:
    """Return True when configured source requires a non-virtual physical camera."""
    return isinstance(source, str) and source.strip().lower() in ("real", "physical", "hardware")


def _is_virtual_index(index: int) -> bool:
    """Return True if the OS device registry classifies index as a virtual camera."""
    infos = CameraDeviceHandler.get_device_infos()
    entry = next((d for d in infos if d.get("index") == index), None)
    return bool(entry and entry.get("is_virtual", False))


def _resolve_release_target(
    pool: CameraPool, camera_id: str, source: str | int, device_name: Optional[str]
) -> str | int:
    """Resolve a configured source (including 'real'/'auto') to a local hardware index when possible."""
    if isinstance(source, int) or str(source).isdigit():
        return int(source)
    physical_only = _is_physical_only_source(source)
    mgr = pool.get_stream(camera_id) if hasattr(pool, "get_stream") else None
    resolved_live = getattr(mgr, "_resolved_source", None)
    if isinstance(resolved_live, int) and (not physical_only or not _is_virtual_index(resolved_live)):
        return resolved_live
    if str(source).strip().lower() in ("real", "auto", "physical", "hardware") or device_name:
        from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError, run_bounded_camera_probe
        from intelligent_tracker.camera_resolver import CameraPathResolver

        try:
            resolved, meta = run_bounded_camera_probe(
                CameraPathResolver.resolve_camera_source,
                source,
                device_name=device_name,
                prefer_physical=physical_only or not device_name,
                label=str(device_name or source),
            )
            if isinstance(resolved, int) and (
                not physical_only
                or (meta.get("status") != "error" and not meta.get("is_virtual", False))
            ):
                return resolved
        except CameraProbeTimeoutError:
            logger.warning("Timed out resolving release target for [%s] (%s); falling back to raw source", camera_id, redact_source_uri(source))
    return source


def _resolve_probe_target(
    source: str | int, device_name: Optional[str], active_indices: Optional[set[int]] = None
) -> tuple[Any, Dict[str, Any]]:
    """Resolve a diagnostic probe target with bounded hardware timeout."""
    from intelligent_tracker.camera_probe_guard import is_hardware_camera_source, run_bounded_camera_probe
    from intelligent_tracker.camera_resolver import CameraPathResolver

    kwargs: Dict[str, Any] = {"device_name": device_name}
    if active_indices:
        kwargs["active_indices"] = active_indices
    if is_hardware_camera_source(source):
        return run_bounded_camera_probe(
            CameraPathResolver.resolve_camera_source, source, label=str(device_name or source), **kwargs
        )
    return CameraPathResolver.resolve_camera_source(source, **kwargs)


def _run_channel_probe(
    source: str | int, device_name: Optional[str], active_indices: Optional[set[int]] = None,
    *, camera_id: Optional[str] = None, secret_store: Any = None,
) -> Dict[str, Any]:
    """Resolve and probe a camera channel synchronously (intended for asyncio.to_thread)."""
    from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError, run_bounded_camera_probe

    safe_source = redact_source_uri(source) if isinstance(source, str) else source
    target_in = secret_store.resolve_camera_source(camera_id, source) if (secret_store and camera_id) else source
    try:
        resolved_source, meta = _resolve_probe_target(target_in, device_name, active_indices)
    except CameraProbeTimeoutError as exc:
        return {
            "original_source": safe_source, "resolved_source": safe_source, "operational": False,
            "metadata": {"status": "error", "error_code": "PROBE_TIMEOUT", "error": redact_text_credentials(exc)},
        }
    safe_resolved = redact_source_uri(resolved_source) if isinstance(resolved_source, str) else resolved_source
    probe_result: Dict[str, Any] = {"original_source": safe_source, "resolved_source": safe_resolved, "metadata": meta}
    if isinstance(resolved_source, int):
        try:
            dev_info = run_bounded_camera_probe(
                CameraDeviceHandler.probe_device, resolved_source, label=f"{device_name or safe_source}#{resolved_source}"
            )
        except CameraProbeTimeoutError as exc:
            probe_result["metadata"] = {"status": "error", "error_code": "PROBE_TIMEOUT", "error": redact_text_credentials(exc)}
            probe_result["hardware_probe"], probe_result["operational"] = None, False
            return probe_result
        probe_result["hardware_probe"], probe_result["operational"] = dev_info, bool(dev_info and dev_info.get("valid"))
    else:
        from intelligent_tracker.discovery import test_camera_connection
        test_res = dict(test_camera_connection(str(resolved_source)))
        if "source" in test_res:
            test_res["source"] = redact_source_uri(test_res["source"])
        if test_res.get("error"):
            test_res["error"] = redact_text_credentials(test_res["error"])
        probe_result["network_probe"], probe_result["operational"] = test_res, bool(test_res.get("success"))
    return probe_result


async def _probe_and_recover_released_device(
    pool: CameraPool,
    camera_id: str,
    source: str | int,
    device_name: Optional[str],
    release_target: str | int,
    release_result: Dict[str, Any],
    health_mgr: CameraHealthManager,
) -> Optional[Dict[str, Any]]:
    """Probe released hardware index and recover running or offline StreamManager state."""
    if not (isinstance(release_target, int) or str(release_target).isdigit()):
        return None
    from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError, run_bounded_camera_probe

    idx = int(release_target)
    try:
        dev_info = await asyncio.to_thread(
            run_bounded_camera_probe, CameraDeviceHandler.probe_device, idx, label=f"{device_name or source}#{idx}"
        )
    except CameraProbeTimeoutError as exc:
        release_result["device_status"], release_result["error"] = "TIMEOUT", str(exc)
        return None
    if not (dev_info and dev_info.get("valid", True)):
        release_result["device_status"] = "UNAVAILABLE"
        return None
    if _is_physical_only_source(source) and dev_info.get("is_virtual", False):
        release_result.update({"device_status": "VIRTUAL_REJECTED", "probe": dev_info, "error": "Resolved device is a virtual camera; physical camera required"})
        return None
    release_result["device_status"], release_result["probe"] = "AVAILABLE", dev_info
    mgr = pool.get_stream(camera_id) if hasattr(pool, "get_stream") else None
    if mgr is not None and getattr(mgr, "is_running", False):
        health_mgr.set_online(camera_id, fps=dev_info.get("fps", 30.0), diagnostics=dev_info)
        return None
    if hasattr(pool, "_coordinator") and hasattr(pool, "save_cameras"):
        from dashboard.services.camera_source_bootstrap import retry_camera_connection
        return await asyncio.to_thread(retry_camera_connection, pool, camera_id)
    return None


@router.post("/{camera_id}/release")
async def release_camera_device(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
) -> Dict[str, Any]:
    """Release DirectShow COM or worker process lock holding this camera's hardware index."""
    cfg = pool.camera_configs.get(camera_id) if pool else None
    if not cfg or pool is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found in VMS pool")

    raw_source = cfg.get("source")
    source: str | int = raw_source if isinstance(raw_source, (str, int)) else ""
    device_name = cfg.get("device_name") or (cfg.get("details") or {}).get("device_name")
    health_mgr = CameraHealthManager()
    release_target = await asyncio.to_thread(_resolve_release_target, pool, camera_id, source, device_name)
    release_result = await asyncio.to_thread(health_mgr.release_device_lock, release_target)
    retry_result = await _probe_and_recover_released_device(
        pool, camera_id, source, device_name, release_target, release_result, health_mgr,
    )
    response: Dict[str, Any] = {
        "status": "success", "camera_id": camera_id,
        "source": redact_source_uri(source) if isinstance(source, str) else source,
        "resolved_source": redact_source_uri(release_target) if isinstance(release_target, str) else release_target,
        "release_result": release_result,
    }
    if retry_result is not None:
        response["retry"] = retry_result
    return response


@router.post("/{camera_id}/probe")
async def probe_camera_channel(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
) -> Dict[str, Any]:
    """Perform real-time hardware or network probe on a registered camera channel."""
    cfg = pool.camera_configs.get(camera_id) if pool else None
    if not cfg or pool is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found in VMS pool")

    raw_source = cfg.get("source")
    source: str | int = raw_source if isinstance(raw_source, (str, int)) else ""
    device_name = cfg.get("device_name") or (cfg.get("details") or {}).get("device_name")
    active_indices = pool.get_active_usb_indices() if hasattr(pool, "get_active_usb_indices") else None
    secret_store = getattr(getattr(pool, "_config_store", None), "secret_store", None)
    probe_result = await asyncio.to_thread(
        _run_channel_probe, source, device_name, active_indices, camera_id=camera_id, secret_store=secret_store
    )

    response: Dict[str, Any] = {"status": "success", "camera_id": camera_id, "probe": probe_result}
    if probe_result.get("operational"):
        mgr = pool.get_stream(camera_id) if hasattr(pool, "get_stream") else None
        health = CameraHealthManager().get_health(camera_id)
        if mgr is None or not getattr(mgr, "is_running", False) or health.status == "error":
            from dashboard.services.camera_source_bootstrap import retry_camera_connection
            response["retry"] = await asyncio.to_thread(retry_camera_connection, pool, camera_id)
    return response


@router.get("/diagnostics/traces/recent")
async def get_recent_crash_traces(limit: int = 10) -> Dict[str, Any]:
    """Retrieve recent crash events and runtime trace issues from trace catalog."""
    from dashboard.services.diagnostic_bridge import get_recent_traces

    traces = get_recent_traces(limit=limit)
    return {
        "status": "success",
        "total": len(traces),
        "traces": traces,
    }

