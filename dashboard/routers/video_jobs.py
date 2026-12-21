#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Asynchronous video processing jobs router (transcoding and batch analytics)."""

import asyncio
import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from dashboard.dependencies import VIDEOS_DIR, get_camera_pool, get_db, get_scenario_mgr, get_stream_manager
from dashboard.schemas import VideoAnalyzeRequest
from dashboard.schemas_scenarios import VideoReevalRequest
from dashboard.services.auth_service import AuthContext, Role, get_auth_service
from dashboard.services.progressive_stream_store import build_job_stream_response
from dashboard.services.video_analytics_service import (
    parse_analyze_options,
    run_sync_analytics,
    submit_async_analytics_job,
)
from dashboard.services.video_job_route_helpers import (
    active_recording_conflict,
    require_active_job_manager,
    run_sync_transcode,
    submit_async_transcode,
    transcode_conflict_or_cached,
)
from dashboard.services.video_jobs_service import get_video_job_manager
from dashboard.services.video_report_store import (
    clear_report_runs,
    delete_report_run,
    export_report_run_bundle,
    get_detection_stream,
    is_same_recording_alias,
    list_report_runs,
)
from dashboard.services.video_scenario_reeval_service import reevaluate_video_run_scenarios
from dashboard.services.video_transcoder import VideoTranscodeService

logger = logging.getLogger("intelligent_tracker.dashboard.routers.video_jobs")

router = APIRouter(tags=["Video Jobs & Analytics"])


def _require_active_job_manager():
    """Return active VideoJobManager or raise HTTP 503 if shut down."""
    return require_active_job_manager(get_video_job_manager)


def _resolve_request_auth(request: Optional[Request]) -> AuthContext:
    """Resolve middleware-attached AuthContext without silent ADMIN escalation."""
    ctx = getattr(getattr(request, "state", None), "auth", None)
    if ctx is not None:
        return ctx
    headers = getattr(request, "headers", None) or {}
    cookies = getattr(request, "cookies", None) or {}
    return get_auth_service().authenticate_request(headers, cookies)


def _require_job_access(job, auth: AuthContext, action: str = "access") -> None:
    """Enforce ADMIN-or-owner authorization on a VideoJob."""
    if auth.role != Role.ADMIN and getattr(job, "created_by", "system") != auth.subject:
        raise HTTPException(status_code=403, detail=f"Forbidden: cannot {action} another user's job")


@router.post("/api/videos/{filename}/transcode")
async def transcode_video(
    filename: str,
    target_resolution: Optional[str] = "1080p",
    async_mode: bool = Query(True),
    force: bool = Query(False),
    pool=Depends(get_camera_pool),
    sm=Depends(get_stream_manager),
    request: Request = None,  # type: ignore[assignment]
):
    """Transcodes a video recording (e.g. HEVC/H.265 or AVI) to web-optimized H.264 MP4."""
    auth = _resolve_request_auth(request)
    if force and auth.role != Role.ADMIN:
        raise HTTPException(status_code=403, detail="Admin privileges required to force re-transcode")
    safe_name = os.path.basename(filename)
    rec_conflict = active_recording_conflict(safe_name, pool, sm)
    if rec_conflict is not None:
        return rec_conflict
    path = os.path.join(VIDEOS_DIR, safe_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Video file not found")
    pair = VideoTranscodeService.get_h264_pair_info(path)
    output_filename, output_path = pair["output_filename"], pair["output_path"]
    job_mgr = _require_active_job_manager()
    early_resp = transcode_conflict_or_cached(job_mgr, safe_name, output_filename, output_path, force, pool, sm)
    if early_resp is not None:
        return early_resp
    if async_mode:
        try:
            return submit_async_transcode(
                job_mgr, safe_name, path, output_path, output_filename, target_resolution,
                transcode_service=VideoTranscodeService, created_by=auth.subject,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    return await asyncio.to_thread(
        run_sync_transcode, safe_name, path, output_path, output_filename, target_resolution,
        transcode_service=VideoTranscodeService,
    )


@router.get("/api/videos/jobs/{job_id}")
async def get_video_job(job_id: str, request: Request):
    """Query status and progress of an asynchronous video processing job."""
    auth = _resolve_request_auth(request)
    job_mgr = get_video_job_manager()
    job = job_mgr.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    _require_job_access(job, auth, "view")
    return job.to_dict()


@router.get("/api/videos/jobs")
async def list_video_jobs(
    request: Request,
    filename: Optional[str] = Query(None),
    active_only: bool = Query(False),
):
    """List recent and active video processing jobs."""
    auth = _resolve_request_auth(request)
    job_mgr = get_video_job_manager()
    owner_filter = None if auth.role == Role.ADMIN else auth.subject
    return [j.to_dict() for j in job_mgr.list_jobs(filename=filename, active_only=active_only, created_by=owner_filter)]


@router.post("/api/videos/jobs/{job_id}/cancel")
async def cancel_video_job(job_id: str, request: Request):
    """Request early cancellation of a running or pending video job."""
    auth = _resolve_request_auth(request)
    job_mgr = get_video_job_manager()
    job = job_mgr.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    _require_job_access(job, auth, "cancel")
    await asyncio.to_thread(job_mgr.cancel_job, job_id, wait_timeout=2.0)
    return {"status": "cancelling", "job_id": job_id}


@router.post("/api/videos/{filename}/analyze")
async def analyze_video(
    filename: str,
    sample_rate: int = Query(1, ge=1),
    detector: Optional[str] = Query(None, description="Detector model name (e.g. yolov8, mock)"),
    confidence: Optional[float] = Query(None, ge=0.01, le=1.0, description="Detection confidence threshold"),
    classes: Optional[str] = Query(None, description="Comma-separated class filter names (e.g. person,car)"),
    tracked_categories: Optional[str] = Query(None, description="Comma-separated gallery category filter"),
    async_mode: Optional[bool] = Query(None, description="Run analysis asynchronously in background"),
    scenario_camera_id: Optional[str] = Query(None, description="Optional scenario camera ID for spatial zones/tripwires"),
    req: Optional[VideoAnalyzeRequest] = None,
    pool=Depends(get_camera_pool),
    sm=Depends(get_stream_manager),
    request: Request = None,  # type: ignore[assignment]
):
    """Run offline occurrence indexer and entity analytics on a video recording."""
    auth = _resolve_request_auth(request)
    safe_name = os.path.basename(filename)
    rec_conflict = active_recording_conflict(safe_name, pool, sm)
    if rec_conflict is not None:
        return rec_conflict
    path = os.path.join(VIDEOS_DIR, safe_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Video file not found")
    opts = parse_analyze_options(sample_rate, detector, confidence, classes, async_mode, req, scenario_camera_id, tracked_categories)
    opts["created_by"] = auth.subject
    job_mgr = _require_active_job_manager()
    active_job = job_mgr.get_active_job_for_file(safe_name)
    if active_job is not None:
        return JSONResponse(status_code=409, content={
            "error": "conflict", "active_job": active_job.to_dict(),
            "message": f"A {active_job.job_type} job is already active for video '{safe_name}'.",
        })
    if opts["is_async"]:
        try:
            job = submit_async_analytics_job(job_mgr, safe_name, path, opts)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return JSONResponse(status_code=202, content={"status": "accepted", "job_id": job.job_id, "job": job.to_dict()})
    report = await asyncio.to_thread(run_sync_analytics, safe_name, path, opts)
    return {"status": "success", "report": report}


@router.get("/api/videos/{filename}/reports")
async def get_video_reports(filename: str):
    """Retrieve historical stacked analytics reports for a recorded video file."""
    safe_name = os.path.basename(filename)
    return await asyncio.to_thread(list_report_runs, safe_name)


@router.delete("/api/videos/{filename}/reports/{run_id}")
async def delete_video_report_run(filename: str, run_id: str):
    """Delete a single historical report run and its detections stream across recording aliases."""
    safe_name = os.path.basename(filename)
    safe_run_id = os.path.basename(run_id)
    if not await asyncio.to_thread(delete_report_run, safe_name, safe_run_id):
        raise HTTPException(status_code=404, detail=f"Report run '{safe_run_id}' not found for '{safe_name}'")
    return {"status": "success", "filename": safe_name, "deleted_run_id": safe_run_id}


@router.delete("/api/videos/{filename}/reports")
async def clear_video_report_runs(filename: str):
    """Delete all historical report runs and detections streams across recording aliases."""
    safe_name = os.path.basename(filename)
    cleared_count = await asyncio.to_thread(clear_report_runs, safe_name)
    return {"status": "success", "filename": safe_name, "cleared_count": cleared_count}


@router.get("/api/videos/{filename}/jobs/{job_id}/stream")
async def stream_video_job_detections(
    filename: str,
    job_id: str,
    request: Request,
    since: int = Query(0, ge=0),
):
    """Retrieve progressive frame detections while an analytics job is running."""
    auth = _resolve_request_auth(request)
    safe_name = os.path.basename(filename)
    job = get_video_job_manager().get_job(job_id)
    if not job or not is_same_recording_alias(safe_name, job.filename):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found for '{safe_name}'")
    _require_job_access(job, auth, "view")
    return build_job_stream_response(job, safe_name, since=since)


@router.get("/api/videos/{filename}/reports/{run_id}/detections")
async def get_video_run_detections(filename: str, run_id: str):
    """Retrieve time-indexed frame detections stream for scrubber playback overlay."""
    safe_name = os.path.basename(filename)
    stream = await asyncio.to_thread(get_detection_stream, safe_name, run_id)
    if stream is None:
        raise HTTPException(status_code=404, detail=f"No detections found for '{safe_name}' run '{run_id}'")
    return stream


@router.get("/api/videos/{filename}/detections")
async def get_latest_video_detections(filename: str):
    """Retrieve latest time-indexed frame detections stream for scrubber playback overlay."""
    safe_name = os.path.basename(filename)
    stream = await asyncio.to_thread(get_detection_stream, safe_name, None)
    if stream is None:
        raise HTTPException(status_code=404, detail=f"No detections found for video '{safe_name}'")
    return stream


@router.get("/api/videos/{filename}/reports/{run_id}/export")
async def export_video_report_run(filename: str, run_id: str):
    """Export a portable JSON bundle (run envelope + frame detections) for download."""
    safe_name = os.path.basename(filename)
    safe_run_id = os.path.basename(run_id)
    bundle = await asyncio.to_thread(export_report_run_bundle, safe_name, safe_run_id)
    if bundle is None:
        raise HTTPException(
            status_code=404,
            detail=f"Report run '{safe_run_id}' not found for '{safe_name}'",
        )
    stem = os.path.splitext(safe_name)[0]
    export_name = f"{stem}_{safe_run_id}_report.json"
    return JSONResponse(
        content=bundle,
        headers={"Content-Disposition": f'attachment; filename="{export_name}"'},
    )


@router.post("/api/videos/re-evaluate-scenarios")
async def reevaluate_video_scenarios_route(
    req: VideoReevalRequest,
    db=Depends(get_db),
    scenario_mgr=Depends(get_scenario_mgr),
    pool=Depends(get_camera_pool),
):
    """Re-evaluate indexed video detections against current ScenarioManager & RSAC rules (0-GPU)."""
    try:
        return await asyncio.to_thread(
            reevaluate_video_run_scenarios,
            db,
            req.video_filename,
            run_id=req.run_id,
            scenario_camera_id=req.scenario_camera_id,
            scenario_mgr=scenario_mgr,
            pool=pool,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc



