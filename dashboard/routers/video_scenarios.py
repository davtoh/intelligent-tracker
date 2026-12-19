"""Video-Scoped Scenario & HUB Metadata API Router (OBS-148, OBS-161).

Provides ``GET/PUT /api/video-scenarios/{filename}`` and
``PUT /api/videos/{filename}/metadata/hubs`` backed by SQLite
``video_metadata``, keeping ``/api/scenarios/*`` strictly camera-only
(`OBS-110`). Mounted through ``dashboard.routers.videos``.
"""

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from dashboard.dependencies import get_db
from dashboard.services.video_scenario_service import (
    get_video_scenario,
    save_video_hubs,
    save_video_scenario,
)
from intelligent_tracker.database import TrackerDB

router = APIRouter(tags=["Video Scenarios & Metadata"])


class VideoScenarioUpdateRequest(BaseModel):
    """Payload for updating video-scoped zones, tripwires, HUBs, and timeline."""

    zones: Optional[list[dict[str, Any]]] = None
    tripwires: Optional[list[dict[str, Any]]] = None
    hubs: Optional[dict[str, Any]] = None
    hud_timeline: Optional[list[dict[str, Any]]] = None
    hud_tags: Optional[list[str]] = None
    replace_hubs: bool = False


class VideoHubsUpdateRequest(BaseModel):
    """Payload for updating video-scoped HUB positions, styles, or custom cards."""

    hubs: dict[str, Any]
    hud_timeline: Optional[list[dict[str, Any]]] = None


@router.get("/api/video-scenarios/{filename}")
async def read_video_scenario(
    filename: str,
    db: Optional[TrackerDB] = Depends(get_db),
):
    """Return video-scoped zones, tripwires, HUBs, and sparse HUD timeline."""
    try:
        return await asyncio.to_thread(get_video_scenario, db, filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.put("/api/video-scenarios/{filename}")
async def update_video_scenario(
    filename: str,
    payload: VideoScenarioUpdateRequest,
    db: Optional[TrackerDB] = Depends(get_db),
):
    """Persist video-scoped zones, tripwires, HUBs, and timeline to SQLite."""
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    body = payload.model_dump(exclude_unset=True)
    try:
        return await asyncio.to_thread(save_video_scenario, db, filename, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.put("/api/videos/{filename}/metadata/hubs")
async def update_video_metadata_hubs(
    filename: str,
    payload: VideoHubsUpdateRequest,
    db: Optional[TrackerDB] = Depends(get_db),
):
    """Update persisted HUB positions/styles for a video clip in ``video_metadata``."""
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        return await asyncio.to_thread(
            save_video_hubs,
            db,
            filename,
            payload.hubs,
            hud_timeline=payload.hud_timeline,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
