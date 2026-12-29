#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Cameras & Multi-Camera VMS API Router.

Provides camera pool CRUD, hardware discovery, connection testing,
stream toggle, overlay configuration, freeze frame acquisition,
and central Enterprise Hub telemetry polling.
"""

import asyncio
import base64
import logging
from typing import Optional

import cv2
from dashboard.services.camera_pool_queries import snapshot_pool_streams
from dashboard.services.camera_secret_store import sanitize_camera_payload
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from dashboard.camera_pool import CameraPool
from dashboard.dependencies import (
    get_camera_pool,
    get_stream_manager,
    resolve_stream_manager,
)
from dashboard.schemas import (
    CameraAddRequest,
    CameraTestRequest,
    CameraUpdateRequest,
    OverlayUpdateRequest,
)
from dashboard.services.camera_diagnostics import probe_camera_test_request
from dashboard.services.camera_route_helpers import (
    add_camera_from_request,
    build_update_response,
    discover_cameras_sync,
    release_camera_handles,
    update_camera_from_request,
)
from dashboard.stream_manager import StreamManager
from intelligent_tracker.discovery import CAMERA_PRESETS

logger = logging.getLogger("intelligent_tracker.dashboard.routers.cameras")

from dashboard.routers.camera_discovery import router as camera_discovery_router
router = APIRouter(tags=["Cameras & VMS"])
router.include_router(camera_discovery_router)


@router.get("/cameras")
@router.get("/api/cameras")
async def list_cameras(
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm: Optional[StreamManager] = Depends(get_stream_manager),
):
    """List configured and active video streams."""
    if pool and pool.camera_configs:
        return pool.list_cameras()

    mgr = resolve_stream_manager(None, pool=pool, sm=sm)
    if not mgr:
        raise HTTPException(status_code=503, detail="Stream manager not initialized")

    telemetry = mgr.get_latest_telemetry()
    return [
        {
            "id": mgr.camera_id,
            "name": getattr(mgr, "name", f"Camera {mgr.camera_id.upper()}"),
            "status": telemetry.get("status", "online"),
            "fps": telemetry.get("fps", 0.0),
            "resolution": (
                f"{mgr.video_source.width}x{mgr.video_source.height}"
                if mgr.video_source
                else "640x480"
            ),
            "active_tracks_count": len(telemetry.get("active_tracks", [])),
            "source_type": (
                "synthetic"
                if mgr.video_source and mgr.video_source.is_synthetic
                else "physical"
            ),
            "armed": bool(getattr(mgr, "is_armed", False)), "is_armed": bool(getattr(mgr, "is_armed", False)),
        }
    ]


@router.post("/api/cameras")
async def add_camera(
    req: CameraAddRequest,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Dynamically register a new camera stream in the CameraPool."""
    if not pool:
        raise HTTPException(status_code=503, detail="Camera pool not initialized")

    camera = await asyncio.to_thread(add_camera_from_request, pool, req)
    return {"status": "success", "camera": camera}


@router.get("/api/cameras/discover")
async def discover_cameras_route(
    include_usb: bool = True,
    include_onvif: bool = True,
    include_lan_rtsp: bool = True,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Probe physical USB webcams, ONVIF WS-Discovery, and local RTSP network cameras."""
    return await asyncio.to_thread(
        discover_cameras_sync, pool, include_usb, include_onvif, include_lan_rtsp
    )


@router.post("/api/cameras/test")
async def test_camera_route(
    req: CameraTestRequest,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Test video source connectivity and return live preview snapshot."""
    return await asyncio.to_thread(
        probe_camera_test_request, req, pool=pool, device_name=req.device_name
    )


@router.post("/api/cameras/release")
async def release_cameras_route():
    """
    Safely release video hardware capture handles and unbind COM driver graphs.
    Useful when camera feeds become blocked by ungracefully closed sessions.
    """
    return await asyncio.to_thread(release_camera_handles)


@router.get("/api/cameras/presets")
async def get_presets_route():
    """Retrieve pre-configured vendor RTSP URL templates."""
    return CAMERA_PRESETS


@router.get("/api/cameras/{camera_id}")
async def get_camera_info(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Retrieve configuration and health diagnostics for a specific camera channel."""
    if not pool or camera_id not in pool.camera_configs:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    cfg = pool.camera_configs[camera_id]
    secret_store = getattr(getattr(pool, "_config_store", None), "secret_store", None)
    safe_cfg = sanitize_camera_payload(cfg, secret_store) or {}
    mgr = snapshot_pool_streams(pool).get(camera_id)
    telemetry = mgr.get_latest_telemetry() if mgr else {}
    return {
        **safe_cfg,
        "telemetry": telemetry,
        "is_running": mgr.is_running if mgr else False,
    }


@router.get("/api/cameras/{camera_id}/telemetry")
async def get_camera_telemetry_snapshot(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm: Optional[StreamManager] = Depends(get_stream_manager),
):
    """
    Retrieve real-time telemetry snapshot (bounding boxes, tracking states, zones, tripwires)
    for central Enterprise Cloud Hub canvas overlay proxying.
    """
    mgr = None

    if pool:
        if camera_id in pool.camera_configs or camera_id in snapshot_pool_streams(pool):
            mgr = pool.get_stream(camera_id)
    if not mgr and sm and sm.camera_id == camera_id:
        mgr = sm

    if not mgr:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    telemetry = mgr.get_latest_telemetry()
    res_str = "640x480"
    if (
        mgr.video_source
        and hasattr(mgr.video_source, "width")
        and hasattr(mgr.video_source, "height")
    ):
        res_str = f"{mgr.video_source.width}x{mgr.video_source.height}"

    return {
        "camera_id": camera_id,
        "status": telemetry.get("status", "online"),
        "fps": round(float(telemetry.get("fps", 0.0)), 1),
        "resolution": res_str,
        "active_tracks": telemetry.get("active_tracks", []),
        "zones": telemetry.get("zones", []),
        "tripwires": telemetry.get("tripwires", []),
    }


@router.patch("/api/cameras/{camera_id}")
@router.put("/api/cameras/{camera_id}")
async def update_camera(
    camera_id: str,
    req: CameraUpdateRequest,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Update camera configuration dynamically without restarting server."""
    if not pool or camera_id not in pool.camera_configs:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    success = await asyncio.to_thread(update_camera_from_request, pool, camera_id, req)
    status_code, body = build_update_response(pool, camera_id, success)
    return body if status_code == 200 else JSONResponse(content=body, status_code=status_code)


@router.delete("/api/cameras/{camera_id}")
async def delete_camera(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Stop stream and delete camera from pool and persistent configuration."""
    if not pool or camera_id not in pool.camera_configs:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    await asyncio.to_thread(pool.remove_camera, camera_id)
    return {"status": "success", "deleted": camera_id}


@router.post("/api/cameras/{camera_id}/toggle")
async def toggle_camera_stream(
    camera_id: str,
    enabled: Optional[bool] = None,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
):
    """Pause or resume processing for a specific camera channel."""
    if not pool or camera_id not in pool.camera_configs:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    new_state = await asyncio.to_thread(pool.toggle_camera, camera_id, enabled)
    return {"status": "success", "camera_id": camera_id, "enabled": new_state}


@router.post("/api/cameras/{camera_id}/retry")
async def retry_camera_stream(camera_id: str, pool: Optional[CameraPool] = Depends(get_camera_pool)):
    """Re-probe an offline or failed camera source and restart its stream if ready."""
    from dashboard.services.camera_source_bootstrap import retry_camera_connection
    if not pool or camera_id not in pool.camera_configs:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    return await asyncio.to_thread(retry_camera_connection, pool, camera_id)


@router.get("/api/cameras/{camera_id}/overlays")
async def get_camera_overlays(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm: Optional[StreamManager] = Depends(get_stream_manager),
):
    """Retrieve overlay visibility flags for a camera stream."""
    mgr = resolve_stream_manager(camera_id, pool=pool, sm=sm)
    if not mgr:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    return mgr.get_overlays()


@router.post("/api/cameras/{camera_id}/overlays")
async def update_camera_overlays(
    camera_id: str,
    req: OverlayUpdateRequest,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm: Optional[StreamManager] = Depends(get_stream_manager),
):
    """Dynamically toggle bounding boxes, track IDs, dwell, velocity, zones, tripwires, heatmap, or BEV minimap."""
    mgr = resolve_stream_manager(camera_id, pool=pool, sm=sm)
    if not mgr:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    new_overlays = mgr.set_overlays(updates)
    cfg_store = getattr(pool, "_config_store", None) if pool is not None else None
    if cfg_store is not None and cfg_store.update_entry(camera_id, overlays=dict(new_overlays))[0]:
        cfg_store.save_cameras()
    return {"status": "success", "camera_id": camera_id, "overlays": new_overlays}


@router.get("/api/cameras/{camera_id}/freeze_frame")
async def get_freeze_frame(
    camera_id: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm: Optional[StreamManager] = Depends(get_stream_manager),
):
    """Retrieve raw un-annotated video frame for interactive bbox selection & enrollment."""
    mgr = resolve_stream_manager(camera_id, pool=pool, sm=sm)
    if not mgr:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    raw = None
    mgr_lock = getattr(mgr, "_lock", None)
    if mgr_lock is not None:
        with mgr_lock:
            latest_raw = getattr(mgr, "_latest_raw_frame", None)
            raw = latest_raw.copy() if latest_raw is not None else None
    else:
        latest_raw = getattr(mgr, "_latest_raw_frame", None)
        raw = latest_raw.copy() if latest_raw is not None else None

    if raw is None:
        raise HTTPException(
            status_code=503,
            detail=f"No video frame available for '{camera_id}' yet",
        )

    h, w = raw.shape[:2]
    ret, buf = cv2.imencode(".jpg", raw, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ret:
        raise HTTPException(status_code=500, detail="Failed to encode freeze frame")

    b64_str = base64.b64encode(buf.tobytes()).decode("utf-8")
    return {
        "camera_id": camera_id,
        "width": w,
        "height": h,
        "image_base64": f"data:image/jpeg;base64,{b64_str}",
    }

