#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Cross-Camera Topology, Spatial Transitions & Journey API Router.

Provides endpoints for spatial transition links between camera zones,
active predictive Re-ID priors, and multi-camera trajectory journey reconstruction/video export.
"""

import asyncio
import logging
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from dashboard.camera_pool import CameraPool
from dashboard.dependencies import VIDEOS_DIR, get_camera_pool, get_db, get_scenario_mgr
from dashboard.schemas import SpatialTransitionRequest, WorldPoseRequest
from dashboard.schemas_journey import JourneyExportV2Request
from dashboard.services.journey_export_service import (
    export_journey_transcript_response,
    export_journey_video_payload,
    search_journey_payload,
)
from dashboard.services.world_map_service import apply_pose_to_world, build_filtered_world_map
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.scenarios import ScenarioManager
from intelligent_tracker.topology import SpatialTransitionLink

logger = logging.getLogger("intelligent_tracker.dashboard.routers.topology")

router = APIRouter(tags=["Topology & Journey"])


@router.get("/api/topology/transitions")
async def list_spatial_transitions(sm: ScenarioManager = Depends(get_scenario_mgr)):
    """List registered cross-camera spatial transition links."""
    return [
        link.to_dict()
        for link in sm.topology.list_links()
        if not link.link_id.endswith("_rev")
    ]


@router.post("/api/topology/transitions")
async def create_spatial_transition(
    req: SpatialTransitionRequest,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Define a predictive spatial transition link between camera zones."""
    link_id = (
        req.link_id
        or f"link_{req.source_camera}_{req.source_zone}_to_{req.target_camera}_{req.target_zone}".replace(
            " ", "_"
        ).lower()
    )
    link = SpatialTransitionLink(
        link_id=link_id,
        source_camera=req.source_camera,
        source_zone=req.source_zone,
        target_camera=req.target_camera,
        target_zone=req.target_zone,
        t_min=req.t_min or 2.0,
        t_max=req.t_max or 15.0,
        prior_boost=req.prior_boost or 0.35,
        bidirectional=bool(req.bidirectional),
        active=bool(req.active),
    )
    sm.topology.add_link(link)
    if sm.db:
        await asyncio.to_thread(
            sm.db.save_spatial_transition,
            link_id=link.link_id,
            source_camera=link.source_camera,
            source_zone=link.source_zone,
            target_camera=link.target_camera,
            target_zone=link.target_zone,
            t_min=link.t_min,
            t_max=link.t_max,
            prior_boost=link.prior_boost,
            bidirectional=link.bidirectional,
            active=link.active,
        )
    await asyncio.to_thread(sm.save_to_yaml)
    return {"status": "success", "link": link.to_dict()}


@router.delete("/api/topology/transitions/{link_id}")
async def delete_spatial_transition(
    link_id: str,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """Delete a spatial transition link by ID."""
    deleted = sm.topology.remove_link(link_id)
    if sm.db:
        db_del = await asyncio.to_thread(sm.db.delete_spatial_transition, link_id)
        deleted = deleted or db_del
    if deleted:
        await asyncio.to_thread(sm.save_to_yaml)
    return {"status": "success" if deleted else "not_found", "deleted": link_id}


@router.get("/api/topology/priors")
async def list_active_priors(
    camera_id: Optional[str] = None,
    sm: ScenarioManager = Depends(get_scenario_mgr),
):
    """List currently active predictive spatial priors within valid transit windows."""
    now = time.time()
    priors = sm.topology.active_priors
    out = []
    for p in priors:
        if not p.is_expired_at(now):
            if not camera_id or p.target_camera == camera_id:
                out.append(p.to_dict())
    return out


@router.get("/api/topology/world-pose")
async def list_world_poses(db: TrackerDB = Depends(get_db)):
    """List persisted camera world-coordinate poses."""
    poses = await asyncio.to_thread(db.list_world_poses)
    return {"poses": poses}


@router.put("/api/topology/world-pose/{camera_id}")
async def upsert_world_pose(
    camera_id: str,
    req: WorldPoseRequest,
    sm: ScenarioManager = Depends(get_scenario_mgr),
    pool: CameraPool | None = Depends(get_camera_pool),
    db: TrackerDB = Depends(get_db),
):
    """Persist a camera's world-coordinate pose and sync live WorldGraph."""
    await asyncio.to_thread(
        db.save_world_pose,
        camera_id,
        req.origin_x,
        req.origin_y,
        req.yaw_deg,
        req.scale,
        req.fov_deg,
        req.range_m,
    )
    pose = await asyncio.to_thread(db.get_world_pose, camera_id)
    world_graph = sm.world_graph or (getattr(pool, "world_graph", None) if pool else None)
    if world_graph is not None and pose is not None:
        apply_pose_to_world(pose, world_graph, sm)
    return {"status": "ok", "pose": pose}


@router.get("/api/topology/world-map")
async def get_topology_world_map(
    sm: ScenarioManager = Depends(get_scenario_mgr),
    pool: CameraPool | None = Depends(get_camera_pool),
    db: TrackerDB = Depends(get_db),
):
    """Return unified global world minimap telemetry across cameras, zones, edges, and entities."""
    return await asyncio.to_thread(build_filtered_world_map, sm, pool, db)


@router.get("/api/entities/suggest")
async def suggest_entities_route(q: str = "", limit: int = 8, db: TrackerDB = Depends(get_db)):
    """Return prefix-ranked entity suggestions for journey autocomplete."""
    items = await asyncio.to_thread(db.suggest_entities, q, limit)
    return {"items": items, "query": q}


@router.get("/api/journey/search")
async def search_trajectory_journey(
    entity_id: Optional[int] = None, entity_name: Optional[str] = None,
    track_id: Optional[int] = None, start_time: Optional[str] = None,
    end_time: Optional[str] = None, camera_id: Optional[str] = None,
    zone_id: Optional[str] = None, zones_events_only: bool = False,
    page: int = Query(default=1, ge=1), page_size: int = Query(default=50, ge=1, le=200),
    db: TrackerDB = Depends(get_db),
):
    """Reconstruct an entity's chronological trajectory with filtering and pagination."""
    return await asyncio.to_thread(
        search_journey_payload, db,
        entity_id=entity_id, entity_name=entity_name, track_id=track_id,
        start_time=start_time, end_time=end_time, camera_id=camera_id,
        zone_id=zone_id, zones_events_only=zones_events_only, page=page, page_size=page_size,
    )


@router.get("/api/journey/export-transcript")
async def export_journey_transcript_route(
    format: str = Query(default="vtt"), entity_id: Optional[int] = None,
    entity_name: Optional[str] = None, track_id: Optional[int] = None,
    start_time: Optional[str] = None, end_time: Optional[str] = None,
    camera_id: Optional[str] = None, zone_id: Optional[str] = None,
    zones_events_only: bool = False, db: TrackerDB = Depends(get_db),
):
    """Export an entity journey as SRT, WebVTT, JSON, or CSV transcript."""
    try:
        body, media_type, fname = await asyncio.to_thread(
            export_journey_transcript_response, db,
            fmt=format, entity_id=entity_id, entity_name=entity_name, track_id=track_id,
            start_time=start_time, end_time=end_time, camera_id=camera_id,
            zone_id=zone_id, zones_events_only=zones_events_only,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    return Response(content=body, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/api/journey/export")
async def export_journey_video_route(req: JourneyExportV2Request, db: TrackerDB = Depends(get_db)):
    """Cut padded cross-camera journey clips into MP4 with synced .vtt/.srt sidecars."""
    try:
        return await asyncio.to_thread(export_journey_video_payload, db, req, VIDEOS_DIR)
    except LookupError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err

