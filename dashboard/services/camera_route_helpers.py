"""Thin synchronous helpers for ``dashboard/routers/cameras.py`` (run via ``asyncio.to_thread``)."""

import logging
from typing import Any

from dashboard.services.camera_diagnostics import collect_active_usb_metadata
from dashboard.services.camera_discovery_match import annotate_discovered_cameras
from dashboard.services.camera_secret_store import sanitize_camera_payload
from intelligent_tracker.discovery import discover_all_cameras

logger = logging.getLogger("intelligent_tracker.dashboard.services.camera_route_helpers")


def split_csv(value: Any) -> Any:
    """Return a list for comma-separated strings; pass lists/None through unchanged."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


def _pool_secret_store(pool: Any) -> Any:
    cfg_store = getattr(pool, "_config_store", None)
    return getattr(cfg_store, "secret_store", None)


def add_camera_from_request(pool: Any, req: Any) -> Any:
    """Register ``req`` in ``pool`` (blocking: may open capture hardware) and return its redacted config."""
    pool.add_camera(
        camera_id=req.id, name=req.name, source=req.source, cam_type=req.type or "rtsp",
        detector=req.detector, tracker=req.tracker, confidence=req.confidence,
        classes=split_csv(req.classes), tracked_categories=split_csv(req.tracked_categories),
        enabled=req.enabled if req.enabled is not None else True, autostart=True,
        details=req.details, armed=bool(req.armed), agnostic_nms=req.agnostic_nms,
        password=getattr(req, "password", None),
    )
    return sanitize_camera_payload(pool.camera_configs.get(req.id), _pool_secret_store(pool))


def update_camera_from_request(pool: Any, camera_id: str, req: Any) -> bool:
    """Apply ``req`` to an existing camera; return False when the restart failed."""
    return bool(pool.update_camera(
        camera_id=camera_id, name=req.name, source=req.source, cam_type=req.type,
        enabled=req.enabled, detector=req.detector, tracker=req.tracker,
        confidence=req.confidence, classes=split_csv(req.classes),
        tracked_categories=split_csv(req.tracked_categories), armed=req.armed,
        agnostic_nms=req.agnostic_nms, password=getattr(req, "password", None),
        details=getattr(req, "details", None),
    ))


def discover_cameras_sync(
    pool: Any,
    include_usb: bool,
    include_onvif: bool,
    include_lan_rtsp: bool,
    include_vendor_beacons: bool = True,
) -> list[dict]:
    """Run hardware/network discovery with bounded USB probing so a wedged driver never hangs Scan."""
    from intelligent_tracker.camera_probe_guard import CameraProbeTimeoutError, run_bounded_camera_probe

    active_indices = pool.get_active_usb_indices() if pool else None
    active_devices = collect_active_usb_metadata(pool, active_indices) if (pool and active_indices) else None
    usb_cams: list[Any] = []
    if include_usb:
        try:
            usb_cams = run_bounded_camera_probe(
                discover_all_cameras,
                include_usb=True,
                include_onvif=False,
                include_lan_rtsp=False,
                include_vendor_beacons=False,
                mock_fallback=False,
                active_indices=active_indices,
                active_devices=active_devices,
                label="discover-usb",
            )
        except CameraProbeTimeoutError as exc:
            logger.warning("USB camera discovery timed out or skipped due to wedged driver: %s", exc)
    net_cams = discover_all_cameras(
        include_usb=False,
        include_onvif=include_onvif,
        include_lan_rtsp=include_lan_rtsp,
        include_vendor_beacons=include_vendor_beacons,
        mock_fallback=not usb_cams,
        active_indices=active_indices,
        active_devices=active_devices,
    )
    payload = [c.to_dict() for c in [*usb_cams, *net_cams]]
    return annotate_discovered_cameras(payload, pool)


def release_camera_handles() -> dict[str, Any]:
    """Release capture handles / DirectShow graphs with a driver cooldown."""
    from intelligent_tracker.camera_device import CameraDeviceHandler

    CameraDeviceHandler.safe_release(None, settle_delay=0.3)
    return {
        "success": True,
        "message": "Camera device handles and DirectShow graphs safely released with driver cooldown.",
    }


def run_bounded_hw_call(source: Any, label: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run hardware-targeting callbacks through CameraProbeGuard; call directly for files/network."""
    from intelligent_tracker.camera_probe_guard import is_hardware_camera_source, run_bounded_camera_probe

    if is_hardware_camera_source(source):
        return run_bounded_camera_probe(fn, *args, label=label, **kwargs)
    return fn(*args, **kwargs)


def build_update_response(pool: Any, camera_id: str, success: bool) -> tuple[int, dict[str, Any]]:
    """Map ``update_camera`` outcome to (HTTP status, body); failed or missing active streams are explicit."""
    camera = sanitize_camera_payload(pool.camera_configs.get(camera_id), _pool_secret_store(pool))
    if not success:
        return 502, {
            "status": "failed",
            "degraded": True,
            "detail": f"Camera '{camera_id}' update did not complete: stream restart failed",
            "camera": camera,
        }
    streams = getattr(pool, "streams", None)
    if (
        isinstance(camera, dict)
        and camera.get("enabled", True)
        and bool(getattr(pool, "autostart", True))
        and isinstance(streams, dict)
        and streams.get(camera_id) is None
    ):
        return 502, {
            "status": "degraded",
            "degraded": True,
            "detail": f"Camera '{camera_id}' config saved, but stream failed to start (offline or probe error).",
            "camera": camera,
        }
    return 200, {"status": "success", "camera": camera}
