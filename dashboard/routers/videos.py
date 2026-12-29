#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Video Files, Uploads, Scrubber & Transcoding API Router.

Provides endpoints for video file listing, chunked uploads, background H.264
transcoding, dynamic camera registration, and HTML5 video streaming/seeking.
"""

import asyncio
import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse

from dashboard.camera_pool import CameraPool
from dashboard.services.camera_pool_queries import snapshot_pool_streams
from dashboard.dependencies import (
    VIDEOS_DIR,
    get_camera_pool,
    get_db,
    get_scenario_mgr,
    get_stream_manager,
)
from dashboard.routers.video_jobs import router as video_jobs_router
from dashboard.routers.video_scenarios import router as video_scenarios_router
from dashboard.schemas import VideoAddAsCameraRequest
from dashboard.services.video_job_route_helpers import active_recording_conflict
from dashboard.services.video_jobs_service import get_video_job_manager
from dashboard.services.video_library_metadata import (
    build_video_metadata_index,
    build_video_run_index,
    enrich_video_entry,
    probe_video_cached,
)
from dashboard.services.video_promotion_service import (
    CameraIdConflictError,
    register_video_with_customizations,
)
from dashboard.services.video_transcoder import VideoTranscodeService
from intelligent_tracker.camera_resolver import CameraPathResolver
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.scenarios import ScenarioManager
from intelligent_tracker.video.recording_epoch import parse_recording_filename_epoch

logger = logging.getLogger("intelligent_tracker.dashboard.routers.videos")

router = APIRouter(tags=["Videos & Scrubber"])
# Compose async jobs and video-scoped scenario/metadata routers
router.include_router(video_jobs_router)
router.include_router(video_scenarios_router)

def _handle_auto_transcode(dest_path: str, safe_name: str) -> tuple[str, str, dict]:
    """Transcode uploaded video to H.264 if not web compatible."""
    pair = VideoTranscodeService.get_h264_pair_info(dest_path)
    transcoded_name = pair["output_filename"]
    transcoded_path = pair["output_path"]
    try:
        VideoTranscodeService.transcode_to_h264(
            dest_path, transcoded_path, timeout=120.0
        )
        probe = VideoTranscodeService.probe_video(transcoded_path)
        return transcoded_name, transcoded_path, probe
    except Exception as e:
        logger.warning("Auto-transcode failed: %s", e)
        return safe_name, dest_path, VideoTranscodeService.probe_video(dest_path)


def _build_video_file_entry(full: str, filename: str, probe: dict) -> dict:
    """Build serializable metadata dictionary for a listed video file."""
    stat = os.stat(full)
    is_web = probe.get("web_compatible", False)
    pair = VideoTranscodeService.get_h264_pair_info(full)
    has_converted = (not is_web) and pair["has_converted_h264"]
    width = probe.get("width", 0)
    return {
        "filename": filename,
        "path": full,
        "size_bytes": stat.st_size,
        "size_mb": round(stat.st_size / (1024 * 1024), 2),
        "modified": stat.st_mtime,
        "recorded_at": parse_recording_filename_epoch(filename),
        "video_url": f"/videos/{filename}",
        "codec": probe.get("codec", "unknown"),
        "web_compatible": is_web,
        "has_converted_h264": has_converted,
        "converted_filename": pair["converted_filename"] if has_converted else None,
        "resolution": f"{width}x{probe.get('height', 0)}" if width else "unknown",
        "duration": probe.get("duration", 0),
        "fps": probe.get("fps", 0),
    }


def _list_video_filenames(videos_dir: str) -> list[str]:
    if not os.path.exists(videos_dir):
        return []
    return [
        f for f in sorted(os.listdir(videos_dir))
        if f.lower().endswith((".mp4", ".avi", ".mkv", ".mov"))
        and not f.lower().endswith((".part.mp4", ".remux.tmp.mp4"))
    ]


def _write_upload_chunk(path: str, chunk: bytes, mode: str) -> None:
    with open(path, mode) as fh:
        fh.write(chunk)


def _cleanup_partial_upload(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)


async def _stream_upload_to_disk(file: UploadFile, dest_path: str, chunk_size: int = 1024 * 1024) -> None:
    """Stream an UploadFile to disk in chunks without blocking the asyncio event loop."""
    first = True
    try:
        while chunk := await file.read(chunk_size):
            await asyncio.to_thread(_write_upload_chunk, dest_path, chunk, "wb" if first else "ab")
            first = False
        if first:
            await asyncio.to_thread(_write_upload_chunk, dest_path, b"", "wb")
    except Exception:
        await asyncio.to_thread(_cleanup_partial_upload, dest_path)
        raise


def _delete_video_sync(safe_name: str, path: str, pool: Optional[CameraPool]) -> None:
    """Cancel jobs, stop referencing pool streams, and delete ``path`` off the event loop."""
    get_video_job_manager().cancel_active_job_for_file(safe_name, wait_timeout=2.0)
    _release_pool_video_streams(pool, safe_name)
    os.remove(path)


@router.get("/api/videos")
async def list_videos(db: Optional[TrackerDB] = Depends(get_db)):
    """List uploaded and local video recordings in data/videos/."""
    run_index, meta_index, names = await asyncio.gather(
        asyncio.to_thread(build_video_run_index, db) if (db is not None and hasattr(db, "list_video_runs")) else asyncio.sleep(0, result={}),
        asyncio.to_thread(build_video_metadata_index, db) if (db is not None and hasattr(db, "list_video_metadata")) else asyncio.sleep(0, result={}),
        asyncio.to_thread(_list_video_filenames, VIDEOS_DIR),
    )
    sem = asyncio.Semaphore(4)

    async def _probe_one(filename: str) -> dict:
        full = os.path.join(VIDEOS_DIR, filename)
        async with sem:
            probe = await asyncio.to_thread(probe_video_cached, full)
            entry = await asyncio.to_thread(_build_video_file_entry, full, filename, probe)
        return enrich_video_entry(entry, run_index, meta_index)

    files = list(await asyncio.gather(*(_probe_one(f) for f in names))) if names else []
    from dashboard.services.recording_dvr_bridge import active_dvr_video_entries
    raw_active = await asyncio.to_thread(active_dvr_video_entries)
    active_entries = [enrich_video_entry(item, run_index, meta_index) for item in raw_active]
    if active_entries:
        active_names = {item["filename"] for item in active_entries}
        files = active_entries + [item for item in files if item["filename"] not in active_names]
    return files


@router.post("/api/videos/upload")
async def upload_video(
    file: UploadFile = File(...), auto_transcode: bool = Query(False)
):
    """Upload a video recording (.mp4, .avi, .mkv, .mov) into data/videos/."""
    valid_exts = (".mp4", ".avi", ".mkv", ".mov")
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in valid_exts:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format '{ext}'. Must be {valid_exts}",
        )

    safe_name = os.path.basename(file.filename)
    dest_path = os.path.join(VIDEOS_DIR, safe_name)

    await _stream_upload_to_disk(file, dest_path)

    probe = await asyncio.to_thread(VideoTranscodeService.probe_video, dest_path)
    is_web = probe.get("web_compatible", False)

    if auto_transcode and not is_web:
        safe_name, dest_path, probe = await asyncio.to_thread(_handle_auto_transcode, dest_path, safe_name)

    stat = await asyncio.to_thread(os.stat, dest_path)
    return {
        "status": "success",
        "filename": safe_name,
        "path": dest_path,
        "size_bytes": stat.st_size,
        "size_mb": round(stat.st_size / (1024 * 1024), 2),
        "video_url": f"/videos/{safe_name}",
        "codec": probe.get("codec", "unknown"),
        "web_compatible": probe.get("web_compatible", False),
    }


def _release_pool_video_streams(pool: Optional[CameraPool], safe_name: str) -> None:
    """Stop any active CameraPool streams referencing ``safe_name`` before file deletion."""
    if not pool or not hasattr(pool, "camera_configs"):
        return
    for cid, cfg in list(pool.camera_configs.items()):
        src = str(cfg.get("source", "")).strip().replace("\\", "/")
        if os.path.basename(src) == safe_name and cfg.get("enabled", True):
            pool.toggle_camera(cid, enabled=False)
    for cid, mgr in snapshot_pool_streams(pool).items():
        src = str(getattr(mgr, "_resolved_source", getattr(mgr, "source_override", ""))).replace("\\", "/")
        if os.path.basename(src) == safe_name and hasattr(mgr, "stop"):
            mgr.stop()


@router.delete("/api/videos/{filename}")
async def delete_video(
    filename: str,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    sm=Depends(get_stream_manager),
):
    """Delete a recording from data/videos/ after releasing active jobs/streams."""
    safe_name = os.path.basename(filename)
    path = os.path.join(VIDEOS_DIR, safe_name)
    if not await asyncio.to_thread(os.path.exists, path):
        raise HTTPException(status_code=404, detail="Video file not found")
    rec_conflict = await asyncio.to_thread(active_recording_conflict, safe_name, pool, sm)
    if rec_conflict is not None:
        return rec_conflict
    try:
        await asyncio.to_thread(_delete_video_sync, safe_name, path, pool)
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=f"Video file '{safe_name}' is in use: {exc}") from exc
    return {"status": "success", "deleted": safe_name}


def _parse_video_camera_params(
    safe_name: str,
    camera_id: Optional[str],
    name: Optional[str],
    detector: Optional[str],
    tracker: Optional[str],
    confidence: Optional[float],
    classes: Optional[str],
    req: Optional[VideoAddAsCameraRequest],
    tracked_categories: Optional[str] = None,
) -> tuple[str, str, str, str, float, list[str] | None, list[str] | None]:
    """Resolve query/body overrides for registering a video file as a camera."""
    base_id = os.path.splitext(safe_name)[0].replace(" ", "_").replace("-", "_")
    cam_id = (req.camera_id if req and req.camera_id else None) or camera_id or f"vid_{base_id}"
    cam_name = (req.name if req and req.name else None) or name or f"Video ({safe_name})"
    det = (req.detector if req and req.detector else None) or detector or "yolov8"
    trk = (req.tracker if req and req.tracker else None) or tracker or "centroid"
    conf = (req.confidence if req and req.confidence is not None else None) or confidence or 0.40

    def _norm_list(raw: object) -> list[str] | None:
        if isinstance(raw, str):
            return [c.strip() for c in raw.split(",") if c.strip()] or None
        if isinstance(raw, (list, tuple, set)):
            return [str(c).strip() for c in raw if str(c).strip()] or None
        return None

    target_classes = _norm_list((req.classes if req and req.classes is not None else None) or classes)
    target_cats = _norm_list((req.tracked_categories if req and req.tracked_categories is not None else None) or tracked_categories)
    return cam_id, cam_name, det, trk, float(conf), target_classes, target_cats


@router.post("/api/videos/{filename}/add_as_camera")
async def add_video_as_camera(
    filename: str,
    camera_id: Optional[str] = None,
    name: Optional[str] = None,
    detector: Optional[str] = Query("yolov8", description="Detector architecture (e.g. yolov8, mock)"),
    tracker: Optional[str] = Query("centroid", description="Tracker algorithm (e.g. centroid, sort)"),
    confidence: Optional[float] = Query(0.40, ge=0.01, le=1.0, description="Confidence threshold"),
    classes: Optional[str] = Query(None, description="Comma-separated class filter (e.g. person,car)"),
    tracked_categories: Optional[str] = Query(None, description="Comma-separated gallery category filter"),
    req: Optional[VideoAddAsCameraRequest] = None,
    pool: Optional[CameraPool] = Depends(get_camera_pool),
    db: Optional[TrackerDB] = Depends(get_db),
    sm: Optional[ScenarioManager] = Depends(get_scenario_mgr),
):
    """Dynamically register an uploaded video file as an active camera stream."""
    safe_name = os.path.basename(filename)
    path = os.path.join(VIDEOS_DIR, safe_name)
    if not await asyncio.to_thread(os.path.exists, path):
        raise HTTPException(status_code=404, detail="Video file not found")
    if not pool:
        raise HTTPException(status_code=503, detail="Camera pool not initialized")

    cam_id, cam_name, det, trk, conf, target_classes, target_cats = _parse_video_camera_params(
        safe_name, camera_id, name, detector, tracker, confidence, classes, req, tracked_categories
    )
    try:
        counts = await asyncio.to_thread(
            register_video_with_customizations, pool, db, sm,
            safe_name=safe_name, camera_id=cam_id, name=cam_name,
            source=CameraPathResolver.normalize_source_path(path),
            detector=det, tracker=trk, confidence=conf,
            classes=target_classes, tracked_categories=target_cats,
            copy_hubs=bool(req and req.copy_hubs), copy_scenarios=bool(req and req.copy_scenarios),
        )
    except CameraIdConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "status": "success", "camera_id": cam_id, "name": cam_name, "detector": det,
        "confidence": conf, "classes": target_classes, "tracked_categories": target_cats, **counts,
    }


@router.get("/videos/{filename}")
@router.head("/videos/{filename}", include_in_schema=False)
async def serve_video_stream(filename: str, request: Request):
    """Serve local video recording supporting HTML5 video scrubber seeking."""
    safe_name = os.path.basename(filename)
    path = os.path.join(VIDEOS_DIR, safe_name)
    if await asyncio.to_thread(os.path.exists, path):
        media_type = "video/mp4"
        if safe_name.endswith(".mkv"):
            media_type = "video/x-matroska"
        elif safe_name.endswith(".avi"):
            media_type = "video/x-msvideo"
        elif safe_name.endswith(".vtt"):
            media_type = "text/vtt; charset=utf-8"
        elif safe_name.endswith(".srt"):
            media_type = "application/x-subrip; charset=utf-8"
        return FileResponse(path, media_type=media_type)
    raise HTTPException(status_code=404, detail="Video file not found")

