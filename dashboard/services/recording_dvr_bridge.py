"""Bridge between StreamRecordingController, RollingDvrWriter, and DvrService (ADR-24)."""

from pathlib import Path
import re
from typing import Any
import uuid

from dashboard.services.dvr_service import get_dvr_service
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
from intelligent_tracker.video.writers import PipelineVideoWriter


def create_recording_writer(
    camera_id: str, output_path: str, *, fps: float, resolution: tuple[int, int],
    max_frames: int | None, max_duration_s: float | None, writer_factory: Any,
    dvr_service: Any = None, max_storage_mb: float | None = None, segment_seconds: int | None = None,
) -> tuple[Any, str | None]:
    """Instantiate RollingDvrWriter when using default factory, else invoke custom writer_factory."""
    if writer_factory is not None and writer_factory is not PipelineVideoWriter:
        writer = writer_factory(
            output_path, fps=float(fps), resolution=resolution,
            max_frames=max_frames, max_duration_s=max_duration_s,
        )
        return writer, None
    from dashboard.services.admin_config_service import get_admin_config_service
    dvr_defaults = get_admin_config_service().get_dvr_defaults()
    if not bool(dvr_defaults.get("enabled", True)):
        writer = PipelineVideoWriter(
            output_path, fps=float(fps), resolution=resolution,
            max_frames=max_frames, max_duration_s=max_duration_s,
        )
        return writer, None
    resolved_max_mb = float(max_storage_mb) if max_storage_mb is not None else float(dvr_defaults.get("max_storage_mb", 512.0))
    resolved_seg_s = int(segment_seconds) if segment_seconds is not None else int(dvr_defaults.get("segment_seconds", 2))
    safe_cam = re.sub(r"[^a-zA-Z0-9_-]", "_", str(camera_id or "cam"))[:32]
    dvr_id = f"{safe_cam}_{uuid.uuid4().hex[:8]}"
    out_p = Path(output_path)
    cfg = DvrRingConfig(
        dvr_id=dvr_id, dvr_dir=out_p.parent / ".dvr" / dvr_id, output_path=out_p,
        fps=float(fps), resolution=resolution, segment_seconds=resolved_seg_s,
        max_storage_mb=resolved_max_mb, max_frames=max_frames, max_duration_s=max_duration_s,
    )
    writer = RollingDvrWriter(cfg)
    if writer.using_fallback:
        return writer, None
    svc = dvr_service if dvr_service is not None else get_dvr_service()
    svc.register_session(dvr_id, camera_id, out_p.name, writer)
    return writer, dvr_id


def release_recording_writer(writer: Any, meta: dict[str, Any]) -> dict[str, Any]:
    """Release an active recording writer outside StreamRecordingController._lock and merge snapshot."""
    if writer is None:
        return {}
    writer.release()
    snap = dict(writer.snapshot()) if hasattr(writer, "snapshot") else {}
    if snap:
        meta.update(snap)
    return snap


def finalize_dvr_session(meta: dict[str, Any] | None, dvr_service: Any = None) -> None:
    """Mark any associated DVR session finalized when recording stops."""
    if not meta:
        return
    dvr_id = meta.get("dvr_id")
    if not dvr_id:
        return
    svc = dvr_service if dvr_service is not None else get_dvr_service()
    svc.mark_finalized(str(dvr_id))


def _resolve_pool_stream(pool: Any, camera_id: str) -> Any:
    """Safely look up a StreamManager by camera_id without holding pool._lock afterward."""
    if pool is None or not camera_id:
        return None
    if hasattr(pool, "get_stream"):
        return pool.get_stream(camera_id)
    lock = getattr(pool, "_lock", None)
    streams = getattr(pool, "streams", None)
    if not isinstance(streams, dict):
        return None
    if lock is not None:
        with lock:
            return streams.get(camera_id)
    return streams.get(camera_id)


def is_stream_dvr_owner(stream: Any, dvr_id: str) -> bool:
    """Return True when stream is actively recording and owns the given dvr_id."""
    if stream is None or not dvr_id or not bool(getattr(stream, "is_recording", False)):
        return False
    status_fn = getattr(stream, "get_recording_status", None)
    status = status_fn() if callable(status_fn) else None
    if isinstance(status, dict) and status.get("dvr_id"):
        return str(status.get("dvr_id")) == str(dvr_id)
    ctrl = getattr(stream, "_recording_controller", None)
    meta = getattr(ctrl, "_active_meta", None) if ctrl is not None else None
    if isinstance(meta, dict):
        meta_dvr_id = meta.get("dvr_id")
        return bool(meta_dvr_id) and str(meta_dvr_id) == str(dvr_id)
    return False


def stop_or_finalize_dvr_session(dvr_id: str, dvr_svc: Any, pool: Any = None) -> dict[str, Any]:
    """Stop an owned active recording or finalize an orphan/detached DVR writer outside locks."""
    svc = dvr_svc if dvr_svc is not None else get_dvr_service()
    session = svc.get_session_for_finalize(dvr_id) if hasattr(svc, "get_session_for_finalize") else None
    if session is None:
        raise LookupError(f"DVR session '{dvr_id}' not found")
    camera_id = str(session.get("camera_id") or "")
    stream = _resolve_pool_stream(pool, camera_id)
    if is_stream_dvr_owner(stream, dvr_id) and callable(getattr(stream, "stop_recording", None)):
        stream.stop_recording()
        svc.mark_finalized(dvr_id)
        return {"success": True, "dvr_id": dvr_id, "camera_id": camera_id, "was_orphan": False, "status": "finalized"}
    writer = session.get("writer")
    if writer is not None and callable(getattr(writer, "release", None)):
        writer.release()
    svc.mark_finalized(dvr_id)
    return {"success": True, "dvr_id": dvr_id, "camera_id": camera_id, "was_orphan": True, "status": "finalized"}


def tick_stalled_recording_watchdog(controller: Any) -> bool:
    """Finalize an active recording outside locks if max_duration_s elapsed during a stall."""
    svc, curr_mode = controller._current_processing_mode() if hasattr(controller, "_current_processing_mode") else (None, None)
    with controller._lock:
        writer, active_meta = controller._writer, controller._active_meta
        if writer is None or active_meta is None:
            return False
    wd_fn = getattr(writer, "check_duration_watchdog", None)
    if callable(wd_fn):
        expired = bool(wd_fn())
    elif hasattr(writer, "_start_mono") and hasattr(writer, "_is_open") and hasattr(writer, "_lock"):
        from intelligent_tracker.video._dvr_ffmpeg_helpers import check_dvr_duration_watchdog
        expired = bool(check_dvr_duration_watchdog(writer))
    else:
        expired = bool(not getattr(writer, "is_open", True) or getattr(writer, "needs_finalize", False))
    if not expired:
        return False
    with controller._lock:
        if controller._writer is not writer or controller._active_meta is not active_meta:
            return False
        w_fin, meta, should_defer, recorded_frames, stats = controller._finalize_locked(status="completed", curr_mode=curr_mode)
    controller._post_finalize_outside_lock(svc, meta, should_defer, recorded_frames, stats, writer=w_fin)
    return True


def build_active_recording_status(controller: Any, writer: Any, active_meta: dict[str, Any]) -> dict[str, Any]:
    """Build active recording status payload enriched with stall telemetry."""
    snap = dict(writer.snapshot()) if hasattr(writer, "snapshot") else {}
    snap.setdefault("stalled", False)
    snap.setdefault("stall_duration_s", 0.0)
    return {**active_meta, **snap, "is_recording": bool(getattr(writer, "is_open", False))}


def active_dvr_video_entries(dvr_service: Any = None) -> list[dict[str, Any]]:
    """Build GET /api/videos entries for currently active rolling DVR recordings."""
    svc = dvr_service if dvr_service is not None else get_dvr_service()
    entries: list[dict[str, Any]] = []
    for session in svc.list_sessions(active_only=True):
        filename = str(session.get("filename") or f"{session['dvr_id']}.mp4")
        size_bytes = int(session.get("ring_bytes") or 0)
        started_at = session.get("started_at")
        entries.append({
            "filename": filename,
            "path": "",
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "modified": float(started_at or 0.0),
            "recorded_at": float(started_at) if started_at is not None else None,
            "video_url": str(session.get("playlist_url") or ""),
            "codec": "h264",
            "web_compatible": True,
            "has_converted_h264": False,
            "converted_filename": None,
            "resolution": "live",
            "duration": float(session.get("duration_s") or 0.0),
            "fps": float(session.get("fps") or 0.0),
            "is_recording": True,
            "camera_id": session.get("camera_id"),
            "dvr_id": session.get("dvr_id"),
            "dvr_playlist_url": session.get("playlist_url"),
        })
    return entries
