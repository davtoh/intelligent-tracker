#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Scenarios, Zones, Tripwires & Homography API Router.

Provides endpoints for spatial scenario configuration, polygonal zones,
directional tripwires, 4-point homography calibration, and Bird's-Eye-View (BEV) minimap rendering.
"""

import asyncio
import io
import logging
from typing import Optional

import cv2
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from dashboard.dependencies import get_active_stream_manager, get_scenario_mgr
from dashboard.schemas import (
    HomographyCalibrationRequest,
    TripwireCreateRequest,
    ZoneCreateRequest,
)
from dashboard.schemas_scenarios import TripwireUpdateRequest, ZoneUpdateRequest
from intelligent_tracker.repositories.spatial_edit_helpers import (
    ScenarioConflictError,
    ScenarioNotFoundError,
)
from intelligent_tracker.scenario_edits import (
    _UNSET,
    update_tripwire_in_place,
    update_zone_in_place,
)
from intelligent_tracker.scenarios import GroundPlaneHomography, ScenarioManager

logger = logging.getLogger("intelligent_tracker.dashboard.routers.scenarios")

router = APIRouter(tags=["Scenarios & Spatial Awareness"])


@router.get("/zones")
async def list_zones(request: Request, camera_id: Optional[str] = None):
    """List configured zones and their real-time occupancy counts."""
    mgr = get_active_stream_manager(camera_id, conn=request)
    if not mgr or not mgr.analytics:
        return []
    zones = []
    for z in mgr.analytics.zones.values():
        zones.append({
            "name": z.name,
            "occupancy": z.occupancy,
            "capacity_limit": getattr(z, "capacity_limit", None),
            "dwell_threshold": z.dwell_threshold,
            "is_breached": getattr(z, "_threshold_breached", False),
            "color": z.color,
            "polygon": (
                z.polygon.tolist() if hasattr(z.polygon, "tolist") else list(z.polygon)
            ),
        })
    return zones


def _format_camera_scenario(c_data: dict) -> dict:
    """Format camera zones, tripwires, and homography into dictionary representation."""
    return {
        "zones": [
            {
                "name": z.name,
                "polygon": z.polygon.tolist() if hasattr(z.polygon, "tolist") else list(z.polygon),
                "dwell_threshold": z.dwell_threshold,
                "capacity_limit": getattr(z, "capacity_limit", None),
                "category_filter": getattr(z, "category_filter", ""),
                "color": list(z.color),
                "active": bool(getattr(z, "active", True)),
            }
            for z in c_data["zones"].values()
        ],
        "tripwires": [
            {
                "name": tw.name,
                "line_segment": [list(tw.line_segment[0]), list(tw.line_segment[1])],
                "bidirectional": tw.bidirectional,
                "color": list(tw.color),
                "active": bool(getattr(tw, "active", True)),
            }
            for tw in c_data["tripwires"].values()
        ],
        "homography": c_data["homography"].to_dict(),
    }


@router.get("/api/scenarios")
async def get_all_scenarios(sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Retrieve full scenario configuration across all cameras (zones, tripwires, homography, transitions)."""
    return {
        "version": "1.0",
        "cameras": {
            cam_id: _format_camera_scenario(c_data)
            for cam_id, c_data in sm.cameras.items()
        },
        "spatial_transitions": [
            link.to_dict()
            for link in sm.topology.list_links()
            if not link.link_id.endswith("_rev")
        ],
    }


_VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".m3u8")


def _is_video_filename(camera_id: str) -> bool:
    low = (camera_id or "").strip().lower()
    return low.endswith(_VIDEO_EXTS) or low.startswith("video:")


def _reject_video_filename(camera_id: str) -> None:
    if _is_video_filename(camera_id):
        raise HTTPException(status_code=400, detail=f"Cannot bind camera scenario to recorded video '{camera_id}'.")


@router.get("/api/scenarios/{camera_id}")
async def get_camera_scenario(camera_id: str, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Retrieve scenario details for a specific camera channel."""
    if _is_video_filename(camera_id):
        return {"camera_id": camera_id, "zones": [], "tripwires": [], "homography": None}
    c_data = sm._ensure_camera_entry(camera_id)
    return {"camera_id": camera_id, **_format_camera_scenario(c_data)}


@router.post("/api/scenarios/zones")
async def create_or_update_zone(req: ZoneCreateRequest, request: Request, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Create or update a polygonal zone for a camera, persisting to YAML & SQLite."""
    _reject_video_filename(req.camera_id)
    color_tuple: tuple[int, int, int] = (
        (int(req.color[0]), int(req.color[1]), int(req.color[2])) if req.color and len(req.color) >= 3 else (0, 200, 100)
    )
    zone = sm.save_zone(
        camera_id=req.camera_id, name=req.name, polygon=list(req.polygon),
        category_filter=req.category_filter or "", dwell_threshold=req.dwell_threshold or 5.0,
        capacity_limit=req.capacity_limit, color=color_tuple, active=req.active,
    )

    mgr = get_active_stream_manager(req.camera_id, conn=request)
    if mgr and mgr.analytics:
        mgr.analytics.add_zone(zone)

    return {
        "status": "success",
        "zone": {
            "camera_id": req.camera_id, "name": zone.name, "polygon": req.polygon,
            "dwell_threshold": zone.dwell_threshold, "capacity_limit": zone.capacity_limit,
            "category_filter": getattr(zone, "category_filter", ""), "color": list(zone.color),
            "active": bool(getattr(zone, "active", True)),
        },
    }


@router.delete("/api/scenarios/zones/{camera_id}/{zone_name}")
async def delete_zone_route(
    camera_id: str,
    zone_name: str,
    request: Request,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Delete a zone from a camera, updating memory, YAML, and SQLite."""
    deleted = sm.delete_zone(camera_id, zone_name)

    mgr = get_active_stream_manager(camera_id, conn=request)
    if mgr and mgr.analytics and zone_name in mgr.analytics.zones:
        del mgr.analytics.zones[zone_name]

    return {"status": "success" if deleted else "not_found", "deleted": zone_name}


@router.post("/api/scenarios/tripwires")
async def create_or_update_tripwire(req: TripwireCreateRequest, request: Request, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Create or update a directional tripwire line for a camera."""
    _reject_video_filename(req.camera_id)
    color_tuple: tuple[int, int, int] = (
        (int(req.color[0]), int(req.color[1]), int(req.color[2])) if req.color and len(req.color) >= 3 else (0, 255, 255)
    )
    tw = sm.save_tripwire(
        camera_id=req.camera_id, name=req.name, line_segment=list(req.line_segment),
        bidirectional=req.bidirectional if req.bidirectional is not None else True,
        color=color_tuple, active=req.active,
    )

    mgr = get_active_stream_manager(req.camera_id, conn=request)
    if mgr and mgr.analytics:
        mgr.analytics.add_tripwire(tw)

    return {
        "status": "success",
        "tripwire": {
            "camera_id": req.camera_id, "name": tw.name, "line_segment": req.line_segment,
            "bidirectional": tw.bidirectional, "color": list(tw.color),
            "active": bool(getattr(tw, "active", True)),
        },
    }


@router.delete("/api/scenarios/tripwires/{camera_id}/{tripwire_name}")
async def delete_tripwire_route(
    camera_id: str,
    tripwire_name: str,
    request: Request,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Delete a tripwire line from a camera."""
    deleted = sm.delete_tripwire(camera_id, tripwire_name)

    mgr = get_active_stream_manager(camera_id, conn=request)
    if mgr and mgr.analytics and tripwire_name in mgr.analytics.tripwires:
        del mgr.analytics.tripwires[tripwire_name]

    return {"status": "success" if deleted else "not_found", "deleted": tripwire_name}


@router.post("/api/scenarios/homography")
async def save_homography_route(req: HomographyCalibrationRequest, request: Request, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Calibrate 4-point perspective ground plane homography matrix for camera."""
    _reject_video_filename(req.camera_id)
    try:
        src_pts = [(float(p[0]), float(p[1])) for p in req.src_points]
        dst_pts = [(float(p[0]), float(p[1])) for p in req.dst_points] if req.dst_points else None
        homo = sm.save_homography(
            camera_id=req.camera_id,
            src_points=src_pts,
            dst_points=dst_pts,
            metric_width=req.metric_width or 10.0,
            metric_height=req.metric_height or 10.0,
        )
        if sm.db and homo.is_calibrated and sm.db.get_world_pose(req.camera_id) is None:
            from intelligent_tracker.world.coordinates import derive_pose_from_homography

            pose = derive_pose_from_homography(req.camera_id, homo)
            sm.db.save_world_pose(req.camera_id, pose.origin_x, pose.origin_y, pose.yaw_deg, pose.scale)

        mgr = get_active_stream_manager(req.camera_id, conn=request)
        if mgr:
            setattr(mgr, "homography", homo)

        return {"status": "success", "homography": homo.to_dict()}
    except Exception as e:
        logger.error("Homography calibration failed: %s", e)
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/scenarios/homography/{camera_id}")
async def get_homography_route(
    camera_id: str,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Get ground plane homography calibration profile for a camera."""
    homo = sm.get_homography(camera_id)
    return homo.to_dict()


@router.delete("/api/scenarios/homography/{camera_id}")
async def delete_homography_route(
    camera_id: str,
    request: Request,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Reset homography calibration for a camera channel."""
    c_entry = sm._ensure_camera_entry(camera_id)
    c_entry["homography"] = GroundPlaneHomography(camera_id=camera_id)
    if sm.db:
        sm.db.delete_homography_calibration(camera_id)
    sm.save_to_yaml()

    mgr = get_active_stream_manager(camera_id, conn=request)
    if mgr:
        setattr(mgr, "homography", c_entry["homography"])

    from intelligent_tracker.world.coordinates import clear_homography_from_world

    wg = getattr(sm, "world_graph", None) or getattr(request.app.state, "world_graph", None)
    cm = getattr(sm, "coordinate_mapper", None) or getattr(wg, "coordinate_mapper", None)
    clear_homography_from_world(wg, cm, camera_id)

    return {"status": "success", "deleted": camera_id}


@router.get("/api/scenarios/bev/{camera_id}")
async def get_bev_minimap_image(
    camera_id: str,
    request: Request,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Retrieve live 2D Bird's-Eye-View (BEV) top-down minimap image."""
    mgr = get_active_stream_manager(camera_id, conn=request)
    if mgr:
        jpeg_bytes = mgr.get_bev_minimap_jpeg()
        return StreamingResponse(io.BytesIO(jpeg_bytes), media_type="image/jpeg")

    homo = sm.get_homography(camera_id)
    c_entry = sm._ensure_camera_entry(camera_id)
    bev_img = homo.render_bev_minimap({}, zones=c_entry["zones"])
    ret, buf = cv2.imencode(".jpg", bev_img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    return StreamingResponse(io.BytesIO(buf.tobytes()), media_type="image/jpeg")


@router.put("/api/scenarios/zones/{camera_id}/{zone_id}")
async def update_zone_route(camera_id: str, zone_id: str, req: ZoneUpdateRequest, request: Request, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Update zone geometry, metadata, or name in place without resetting live counters."""
    _reject_video_filename(camera_id)
    mgr = get_active_stream_manager(camera_id, conn=request)
    cap = req.capacity_limit if "capacity_limit" in req.model_fields_set else _UNSET
    try:
        z = await asyncio.to_thread(update_zone_in_place, sm, camera_id, zone_id, name=req.name, polygon=req.polygon, category_filter=req.category_filter, dwell_threshold=req.dwell_threshold, capacity_limit=cap, color=req.color, active=req.active, stream_manager=mgr)
    except ScenarioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScenarioConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "success", "zone": {"camera_id": camera_id, "name": z.name, "polygon": z.polygon.tolist(), "dwell_threshold": z.dwell_threshold, "capacity_limit": z.capacity_limit, "category_filter": getattr(z, "category_filter", ""), "color": list(z.color), "active": bool(getattr(z, "active", True))}}


@router.put("/api/scenarios/tripwires/{camera_id}/{tripwire_id}")
async def update_tripwire_route(camera_id: str, tripwire_id: str, req: TripwireUpdateRequest, request: Request, sm: ScenarioManager = Depends(get_scenario_mgr)):
    """Update tripwire endpoints, directionality, or name in place without resetting counts."""
    _reject_video_filename(camera_id)
    mgr = get_active_stream_manager(camera_id, conn=request)
    try:
        tw = await asyncio.to_thread(update_tripwire_in_place, sm, camera_id, tripwire_id, name=req.name, line_segment=req.line_segment, bidirectional=req.bidirectional, color=req.color, active=req.active, stream_manager=mgr)
    except ScenarioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScenarioConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "success", "tripwire": {"camera_id": camera_id, "name": tw.name, "line_segment": [list(tw.pt1), list(tw.pt2)], "bidirectional": tw.bidirectional, "color": list(tw.color), "active": bool(getattr(tw, "active", True))}}
