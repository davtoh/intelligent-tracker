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
