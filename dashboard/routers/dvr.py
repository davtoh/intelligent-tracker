"""Rolling CMAF/fMP4 DVR HLS endpoints and live video seek route (ADR-24)."""

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from dashboard.dependencies import get_camera_pool
from dashboard.services.cached_replay_provider import reset_bundle_loop_state
from dashboard.services.camera_pool_queries import snapshot_pool_streams
from dashboard.services.dvr_service import DvrService, get_dvr_service
from dashboard.services.recording_dvr_bridge import stop_or_finalize_dvr_session

router = APIRouter(tags=["dvr"])


class CameraSeekRequest(BaseModel):
    """Payload for seeking a seekable file-backed live camera stream."""

    offset_sec: float = Field(..., ge=0.0, description="Target playback offset in seconds")


def _resolve_dvr_service(request: Request) -> DvrService:
    svc = getattr(request.app.state, "dvr_service", None)
    return svc if isinstance(svc, DvrService) else get_dvr_service()


def _resolve_camera_stream(camera_id: str, pool: Any) -> Any:
    if pool is None or not camera_id:
        return None
    if camera_id in ("default", "primary"):
        cfgs = getattr(pool, "camera_configs", None)
        if not isinstance(cfgs, dict) or camera_id not in cfgs:
            return None
    streams = snapshot_pool_streams(pool)
    if camera_id in streams:
        return streams[camera_id]
    if hasattr(pool, "get_stream"):
        return pool.get_stream(camera_id)
    return None


@router.get("/api/dvr/sessions")
async def list_dvr_sessions(svc: DvrService = Depends(_resolve_dvr_service), active_only: bool = Query(False)):
    """List active and recent rolling CMAF/fMP4 DVR sessions."""
    return {"sessions": await asyncio.to_thread(svc.list_sessions, active_only=active_only)}


@router.get("/api/dvr/{dvr_id}/manifest")
async def get_dvr_manifest(dvr_id: str, svc: DvrService = Depends(_resolve_dvr_service)):
    """Return live window metadata and CMAF playlist URL for a DVR session."""
    manifest = await asyncio.to_thread(svc.get_manifest, dvr_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"DVR session '{dvr_id}' not found")
    return manifest


@router.get("/api/dvr/{dvr_id}/hls/{asset:path}")
async def serve_dvr_hls_asset(dvr_id: str, asset: str, svc: DvrService = Depends(_resolve_dvr_service)):
    """Serve CMAF/fMP4 HLS playlist, init segment, or media segment with strict path validation."""
    try:
        resolved = await asyncio.to_thread(svc.resolve_asset, dvr_id, asset)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(status_code=404, detail="DVR asset not found")
    kind, payload, media_type = resolved
    if kind == "bytes":
        return Response(
            content=payload if isinstance(payload, bytes) else bytes(payload),
            media_type=media_type,
            headers={"Cache-Control": "no-cache, no-store"},
        )
    return FileResponse(path=str(payload), media_type=media_type)


@router.post("/api/dvr/{dvr_id}/finalize")
async def finalize_dvr_ring(
    dvr_id: str,
    pool=Depends(get_camera_pool),
    svc: DvrService = Depends(_resolve_dvr_service),
):
    """Stop an active recording or finalize an orphan/detached DVR ring buffer (ADMIN + CSRF)."""
    try:
        return await asyncio.to_thread(stop_or_finalize_dvr_session, dvr_id, svc, pool)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/cameras/{camera_id}/seek")
async def seek_camera_stream(camera_id: str, payload: CameraSeekRequest, pool=Depends(get_camera_pool)):
    """Seek a file-backed live camera stream and reset zone/tripwire state."""
    sm = _resolve_camera_stream(camera_id, pool)
    if sm is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    vs = getattr(sm, "video_source", None)
    if vs is None or not getattr(vs, "is_seekable", False):
        raise HTTPException(status_code=400, detail=f"Camera '{camera_id}' is not seekable")
    if not vs.request_seek(payload.offset_sec):
        raise HTTPException(status_code=400, detail=f"Seek rejected for camera '{camera_id}'")
    bundle = getattr(sm, "_pipeline_bundle", None) or sm
    await asyncio.to_thread(reset_bundle_loop_state, bundle, time.time(), reset_tracker=True)
    dur = getattr(vs, "duration_s", None)
    clamped = min(payload.offset_sec, dur) if (dur is not None and dur > 0.0) else payload.offset_sec
    return {
        "status": "ok",
        "camera_id": camera_id,
        "offset_sec": round(float(clamped), 3),
        "duration_s": dur,
    }
