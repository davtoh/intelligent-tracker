#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Camera Source Pre-Flight Probe & Bootstrap Service.

Validates file existence and hardware availability before instantiating heavy
StreamManager/YOLOv8/TrackerDB pipelines, isolates initialization failures, and
provides on-demand camera retry orchestration.
"""

import logging
import traceback
from typing import Any, Callable

from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.diagnostic_bridge import capture_runtime_exception
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.camera_probe_guard import (
    CameraProbeTimeoutError,
    is_hardware_camera_source,
    run_bounded_camera_probe,
)
from intelligent_tracker.camera_resolver import CameraPathResolver
from intelligent_tracker.video.uri_redaction import (
    expand_env_tokens,
    is_network_uri,
    redact_source_uri,
    redact_text_credentials,
)

logger = logging.getLogger("intelligent_tracker.camera_source_bootstrap")


def _is_shutting_down() -> bool:
    """Lazily query process shutdown flag without creating circular imports."""
    from dashboard.dependencies import is_shutting_down

    return bool(is_shutting_down())


def _timeout_probe_meta(exc: CameraProbeTimeoutError) -> dict[str, Any]:
    """Build normalized metadata dict for a timed-out or cancelled hardware probe."""
    return {
        "resolved_by": "probe_timeout",
        "status": "error",
        "error_code": "PROBE_TIMEOUT",
        "error": str(exc),
    }


def _resolve_source_bounded(
    raw_source: Any,
    device_name: str | None,
    resolver: Any,
    probe_timeout_s: float | None,
) -> tuple[Any, dict[str, Any]]:
    """Resolve source with bounded timeout guard when targeting local hardware."""
    if not is_hardware_camera_source(raw_source):
        return resolver.resolve_camera_source(raw_source, device_name=device_name)
    try:
        return run_bounded_camera_probe(
            resolver.resolve_camera_source,
            raw_source,
            device_name=device_name,
            timeout_s=probe_timeout_s,
            label=str(device_name or raw_source),
            cancel_check=_is_shutting_down,
        )
    except CameraProbeTimeoutError as exc:
        return raw_source, _timeout_probe_meta(exc)


def probe_source_readiness(
    raw_source: Any,
    device_name: str | None = None,
    resolver: Any = CameraPathResolver,
    active_usb_indices: set[int] | None = None,
    probe_timeout_s: float | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Resolve a camera source and pre-flight check files and numeric hardware devices."""
    resolved_source, meta = _resolve_source_bounded(raw_source, device_name, resolver, probe_timeout_s)
    if meta.get("status") == "error" or not isinstance(resolved_source, int):
        return resolved_source, meta

    if meta.get("error_code") == "NO_PHYSICAL_CAMERA_AVAILABLE" or meta.get("device_in_registry") is False:
        return resolved_source, {
            **meta,
            "status": "error",
            "error_code": meta.get("error_code") or "DEVICE_UNAVAILABLE",
        }
    if active_usb_indices and resolved_source in active_usb_indices:
        return resolved_source, meta
    if meta.get("resolved_by") == "auto_detect":
        return resolved_source, meta
    try:
        dev_info = run_bounded_camera_probe(
            CameraDeviceHandler.probe_device,
            resolved_source,
            timeout_s=probe_timeout_s,
            label=f"{device_name or raw_source}#{resolved_source}",
            cancel_check=_is_shutting_down,
        )
    except CameraProbeTimeoutError as exc:
        return resolved_source, _timeout_probe_meta(exc)
    if dev_info is None:
        return resolved_source, {**meta, "status": "error", "error_code": "DEVICE_UNAVAILABLE"}
    return resolved_source, meta


def _active_usb_indices_for_other_streams(coordinator: Any, exclude_camera_id: str) -> set[int]:
    """Return numeric device indices currently held by other running streams."""
    from dashboard.services.camera_pool_queries import snapshot_pool_streams

    active: set[int] = set()
    for cid, mgr in snapshot_pool_streams(coordinator).items():
        if cid == exclude_camera_id or not getattr(mgr, "is_running", False):
            continue
        src = getattr(mgr, "_resolved_source", getattr(mgr, "source_override", None))
        if isinstance(src, int):
            active.add(src)
    return active


def _record_probe_error(
    camera_id: str, name: str, raw_source: Any, resolved_source: Any,
    meta: dict[str, Any], coordinator: Any = None, enabled: bool = True,
) -> None:
    """Persist pre-flight probe failure into CameraHealthManager and WorldGraph."""
    err_code = meta.get("error_code", "FILE_NOT_FOUND")
    safe_raw = redact_source_uri(raw_source)
    safe_res = redact_source_uri(resolved_source)
    if err_code == "NO_PHYSICAL_CAMERA_AVAILABLE":
        err_msg = redact_text_credentials(meta.get("error") or f"No physical hardware camera available ({safe_raw})")
    elif err_code == "PROBE_TIMEOUT":
        err_msg = redact_text_credentials(meta.get("error") or f"Hardware camera probe timed out ({safe_raw})")
    elif err_code == "DEVICE_UNAVAILABLE":
        err_msg = f"Camera device #{safe_res} unavailable: {safe_raw}"
    else:
        err_msg = redact_text_credentials(meta.get("error") or f"Source not found: {safe_raw}")
    CameraHealthManager().set_error(
        camera_id, err_msg, error_code=err_code, attempted_paths=meta.get("attempted_paths"),
    )
    wg = getattr(coordinator, "world_graph", None) if coordinator is not None else None
    if wg is not None:
        from intelligent_tracker.world.nodes import CameraNode

        wg.register_camera(CameraNode(
            camera_id=camera_id, name=name, source=safe_raw,
            enabled=enabled, extra={"status": "offline", "error_code": err_code},
        ))
    if err_code == "PROBE_TIMEOUT":
        is_shutdown = _is_shutting_down() or "cancelled during shutdown" in err_msg.lower()
        if is_shutdown:
            logger.debug("Camera stream [%s] '%s' probe cancelled during shutdown.", camera_id, name)
        else:
            capture_runtime_exception(
                CameraProbeTimeoutError(err_msg),
                context={"camera_id": camera_id, "source": safe_raw, "error_code": err_code},
            )
    else:
        logger.warning("Camera stream [%s] '%s' registered offline (%s): %s", camera_id, name, err_code, safe_raw)


def _construct_manager_safely(
    coordinator: Any, camera_id: str, name: str, raw_source: Any, resolved_source: Any,
    custom_cfg: dict[str, Any] | None, stream_manager_cls: Any,
) -> Any | None:
    """Instantiate StreamManager inside try/except so broken configs do not crash startup."""
    try:
        return stream_manager_cls(
            config_path=coordinator.base_config_path, db_path=coordinator.db_path,
            camera_id=camera_id, name=name, source_override=resolved_source,
            custom_cfg=custom_cfg, world_graph=coordinator.world_graph,
            event_bus=getattr(coordinator, "event_bus", None),
            confidence_engine=getattr(coordinator, "confidence_engine", None),
            event_fts_index=getattr(coordinator, "event_fts_index", None),
        )
    except Exception as exc:
        safe_exc = redact_text_credentials(exc)
        safe_tb = redact_text_credentials(traceback.format_exc())
        logged_exc: BaseException = exc if safe_exc == str(exc) else RuntimeError(safe_exc).with_traceback(exc.__traceback__)
        capture_runtime_exception(logged_exc, context={"camera_id": camera_id, "source": redact_source_uri(raw_source)})
        CameraHealthManager().set_error(
            camera_id, f"Stream initialization failed: {safe_exc}",
            error_code="INIT_FAILED", traceback_str=safe_tb,
        )
        logger.error("Failed to initialize StreamManager for [%s] '%s': %s", camera_id, name, safe_exc)
        return None


def _resolve_connect_source(coordinator: Any, camera_id: str, raw_source: Any) -> tuple[Any, Any]:
    """Return ``(connect_source, safe_logical_source)`` with secrets resolved strictly internally."""
    if not (isinstance(raw_source, str) and is_network_uri(raw_source)):
        return raw_source, raw_source
    secret_store = getattr(coordinator, "secret_store", None)
    connect_source = (
        secret_store.resolve_camera_source(camera_id, raw_source)
        if secret_store is not None
        else expand_env_tokens(raw_source)
    )
    return connect_source, redact_source_uri(raw_source)


def bootstrap_camera_stream(
    coordinator: Any, camera_id: str, cfg: dict[str, Any], *,
    start: bool = True, resolver: Any = CameraPathResolver, stream_manager_cls: Any = None,
    custom_cfg_builder: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    start_stream_fn: Callable[[Any, str, str, Any], None] | None = None,
) -> Any | None:
    """Probe source readiness and safely construct/register a StreamManager."""
    connect_source, safe_logical = _resolve_connect_source(coordinator, camera_id, cfg.get("source", "synthetic"))
    device_name = cfg.get("device_name") or (cfg.get("details") or {}).get("device_name")
    name = cfg.get("name", f"Camera {camera_id.upper()}")
    active_indices = _active_usb_indices_for_other_streams(coordinator, camera_id)

    resolved_source, meta = probe_source_readiness(
        connect_source, device_name=device_name, resolver=resolver, active_usb_indices=active_indices,
    )
    if meta.get("status") == "error":
        _record_probe_error(camera_id, name, safe_logical, resolved_source, meta, coordinator, bool(cfg.get("enabled", True)))
        return None
    mgr = _construct_manager_safely(
        coordinator, camera_id, name, safe_logical, resolved_source,
        custom_cfg_builder(cfg) if custom_cfg_builder else None, stream_manager_cls,
    )
    if mgr is None:
        return None
    effective_dev_name = device_name or meta.get("device_name")
    mgr._resolved_source, mgr._source_error = resolved_source, False
    mgr._logical_source, mgr._device_name = safe_logical, effective_dev_name
    vs = getattr(mgr, "video_source", None)
    if vs is not None:
        vs.logical_source, vs.device_name = safe_logical, effective_dev_name
    mgr._processing_mode_service, mgr._in_camera_pool = coordinator.processing_mode_service, True
    mgr.is_armed = bool(cfg.get("armed", False))
    if isinstance(cfg.get("overlays"), dict) and hasattr(mgr, "set_overlays"):
        mgr.set_overlays(cfg["overlays"])
    with coordinator._lock:
        coordinator.streams[camera_id] = mgr
    if CameraHealthManager().get_health(camera_id).status == "error":
        CameraHealthManager().set_online(camera_id)
    if start and start_stream_fn is not None:
        start_stream_fn(mgr, camera_id, name, safe_logical)
    return mgr


def reapply_stream_scenario(coordinator: Any, old_mgr: Any, new_mgr: Any) -> None:
    """Re-apply ScenarioManager zones, tripwires, and homography onto a new StreamManager."""
    if new_mgr is None:
        return
    scen = getattr(coordinator, "scenario_manager", None) or (
        getattr(old_mgr, "_scenario_manager", None) if old_mgr is not None else None
    )
    if scen is not None and hasattr(scen, "apply_to_stream_manager"):
        scen.apply_to_stream_manager(new_mgr)


def register_disabled_world_node(coordinator: Any, camera_id: str, cfg: dict[str, Any]) -> None:
    """Register a disabled camera configuration as a CameraNode in coordinator.world_graph."""
    wg = getattr(coordinator, "world_graph", None)
    if wg is None:
        return
    from intelligent_tracker.world.nodes import CameraNode

    wg.register_camera(CameraNode(
        camera_id=camera_id,
        name=cfg.get("name", camera_id),
        source=redact_source_uri(cfg.get("source", "")),
        enabled=False,
    ))


def _is_source_healthy_or_rewinding(stream_mgr: Any) -> bool:
    """Return True when ``stream_mgr`` is running with a healthy or looping video source."""
    if stream_mgr is None or not getattr(stream_mgr, "is_running", False):
        return False
    vs = getattr(stream_mgr, "video_source", None)
    if vs is None:
        return True
    is_looping_file = bool(getattr(vs, "is_file", False) and getattr(vs, "loop_video", False))
    if is_looping_file:
        return True
    read_guard = getattr(vs, "read_guard", None)
    guard_healthy = bool(getattr(read_guard, "is_healthy", True)) if read_guard is not None else True
    return bool(getattr(vs, "is_connected", False)) and guard_healthy


def needs_recovery_restart(
    camera_id: str,
    cfg: dict[str, Any],
    source: Any | None,
    stream_mgr: Any,
    *,
    armed_only: bool = False,
) -> bool:
    """Return True when an enabled camera is errored/offline and should restart on re-save."""
    if not cfg.get("enabled", True):
        return False
    if armed_only and _is_source_healthy_or_rewinding(stream_mgr):
        return False
    health_status = CameraHealthManager().get_health(camera_id).status
    stream_inactive = stream_mgr is None or not getattr(stream_mgr, "is_running", False)
    return health_status in ("error", "offline") or (source is not None and stream_inactive)


def retry_camera_connection(pool: Any, camera_id: str) -> dict[str, Any]:
    """Re-probe a configured camera and restart its stream pipeline if available."""
    with pool._lock:
        cfg = dict(pool.camera_configs.get(camera_id) or {})
    if not cfg:
        raise KeyError(camera_id)

    cfg["enabled"] = True
    with pool._lock:
        pool.camera_configs[camera_id]["enabled"] = True
    pool.save_cameras()

    pool._coordinator.restart_stream(camera_id, cfg)
    mgr = pool.get_stream(camera_id)
    health = CameraHealthManager().get_health(camera_id)
    return {
        "status": "online" if mgr is not None and health.status != "error" else "error",
        "camera_id": camera_id,
        "stream_active": bool(mgr is not None and mgr.is_running),
        "health": health.to_dict(),
    }
