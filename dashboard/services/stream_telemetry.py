"""Stream telemetry serialization helpers for StreamWorker and StreamManager."""

from dataclasses import asdict
import threading
import time
from typing import Any

_UNREAD_COUNT_TTL_SEC = 1.0
_UNREAD_CACHE: dict[tuple[int, str], tuple[float, int]] = {}
_UNREAD_CACHE_LOCK = threading.Lock()


def invalidate_unread_alert_cache() -> None:
    """Clear the short-lived monotonic unread alert count cache."""
    with _UNREAD_CACHE_LOCK:
        _UNREAD_CACHE.clear()


def _resolve_unread_alert_count(manager: Any) -> int:
    """Return cached SQLite unread alert count using monotonic TTL, or 0 on fallback."""
    db = getattr(manager, "db", None)
    if db is None:
        bundle = getattr(manager, "_pipeline_bundle", None)
        db = getattr(bundle, "db", None) if bundle is not None else None
    if db is None or getattr(db, "_closed", False) or not hasattr(db, "count_unread_timeline_events"):
        return 0
    cache_key = (id(db), str(getattr(db, "db_path", "")))
    now_m = time.monotonic()
    with _UNREAD_CACHE_LOCK:
        cached = _UNREAD_CACHE.get(cache_key)
        if cached is not None and (now_m - cached[0]) < _UNREAD_COUNT_TTL_SEC:
            return cached[1]
    try:
        count = int(db.count_unread_timeline_events())
    except Exception:
        return 0
    with _UNREAD_CACHE_LOCK:
        _UNREAD_CACHE[cache_key] = (now_m, count)
    return count


def _extract_recent_alerts(event_bus: Any) -> list[dict[str, Any]]:
    """Extract serialized dictionary list from event bus."""
    alerts: list[dict[str, Any]] = []
    if event_bus:
        for ev in event_bus.get_recent_events(limit=8):
            if hasattr(ev, "to_dict"):
                alerts.append(ev.to_dict())
            elif hasattr(ev, "__dataclass_fields__"):
                alerts.append(asdict(ev))
            else:
                alerts.append({"event_type": getattr(ev, "event_type", "event")})
    return alerts


def _should_emit_telemetry_track(trk: Any, has_confirmed: bool) -> bool:
    """Filter stale coasting ghosts and single-hit tentative noise from live overlays."""
    state = str(getattr(trk, "state", "confirmed") or "confirmed").lower()
    if state == "deleted":
        return False
    missed = int(getattr(trk, "missed_frames", getattr(trk, "time_since_update", 0)) or 0)
    if state == "coasting" and (missed > 1 or has_confirmed):
        return False
    hits = int(getattr(trk, "hits", 1) or 0)
    if state == "tentative" and has_confirmed and hits <= 1:
        return False
    return True


def _extract_track_trail(trk: Any, max_points: int = 30) -> list[list[float]]:
    """Extract bounded pixel-space centroid history from Track.history."""
    history = getattr(trk, "history", None)
    if not history:
        return []
    pts = list(history)[-max_points:]
    return [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2]


def _extract_track_telemetry(tracks: dict[int, Any], homography: Any) -> list[dict[str, Any]]:
    """Map active vision tracks into telemetry dictionaries with homography coordinates."""
    has_confirmed = any(
        str(getattr(trk, "state", "confirmed") or "confirmed").lower() == "confirmed"
        and int(getattr(trk, "missed_frames", getattr(trk, "time_since_update", 0)) or 0) == 0
        for trk in tracks.values()
    )
    telemetry_tracks: list[dict[str, Any]] = []
    for tid, trk in tracks.items():
        if not _should_emit_telemetry_track(trk, has_confirmed):
            continue
        gx, gy = homography.track_to_ground(trk.bbox) if getattr(homography, "track_to_ground", None) else (0.0, 0.0)
        entity_cat = getattr(trk, "entity_category", None)
        learned_cls = getattr(trk, "learned_class", None)
        resolved_cat = entity_cat or getattr(trk, "category", None) or learned_cls or getattr(trk, "label", "person")
        telemetry_tracks.append({
            "id": tid,
            "bbox": [int(x) for x in trk.bbox],
            "centroid": [float(trk.centroid[0]), float(trk.centroid[1])],
            "ground_pos": [round(gx, 2), round(gy, 2)],
            "velocity": [round(float(trk.velocity[0]), 2), round(float(trk.velocity[1]), 2)],
            "label": trk.label,
            "confidence": round(float(trk.confidence), 2),
            "dwell_time": round(float(trk.dwell_time), 1),
            "entity_id": getattr(trk, "entity_id", None),
            "entity_name": getattr(trk, "entity_name", getattr(trk, "identity_label", None)),
            "entity_category": entity_cat,
            "category": resolved_cat,
            "avatar_url": getattr(trk, "avatar_url", None),
            "learned_class": learned_cls,
            "is_cluttered": bool(getattr(trk, "is_cluttered", False)),
            "clutter_partner_id": getattr(trk, "clutter_partner_id", None),
            "carrying": list(getattr(trk, "carrying", []) or []),
            "carried_by": getattr(trk, "carried_by", None),
            "trail": _extract_track_trail(trk),
            "state": trk.state,
        })
    return telemetry_tracks


def _build_zones_data(analytics: Any) -> list[dict[str, Any]]:
    """Serialize zones from analytics engine."""
    if not analytics:
        return []
    return [
        {
            "name": z.name,
            "occupancy": z.occupancy,
            "capacity_limit": getattr(z, "capacity_limit", None),
            "dwell_threshold": z.dwell_threshold,
            "is_breached": getattr(z, "_threshold_breached", False),
            "active": bool(getattr(z, "active", True)),
            "polygon": z.polygon.tolist() if hasattr(z.polygon, "tolist") else list(z.polygon),
        }
        for z in list(analytics.zones.values())
    ]


def _build_tripwires_data(analytics: Any) -> list[dict[str, Any]]:
    """Serialize tripwires from analytics engine."""
    if not analytics:
        return []
    return [
        {
            "name": tw.name,
            "in_count": tw.in_count,
            "out_count": tw.out_count,
            "active": bool(getattr(tw, "active", True)),
            "line": list(tw.line_segment),
        }
        for tw in list(analytics.tripwires.values())
    ]


def _resolve_detector_telemetry(manager: Any) -> tuple[str, str]:
    """Resolve ``(detector_model, detector_status)`` from bundle or fallback attrs."""
    bundle = getattr(manager, "_pipeline_bundle", None)
    if bundle is not None:
        cfg = getattr(bundle, "config", None)
        model = str(getattr(cfg, "detector_model", "") or "").strip().lower()
        status = str(getattr(bundle, "detector_status", "ready") or "ready")
        return model or "unknown", status

    cfg_dict = getattr(manager, "cfg", None) or {}
    det_cfg = cfg_dict.get("detector", {}) if isinstance(cfg_dict, dict) else {}
    model = str(det_cfg.get("model", "") or "").strip().lower()
    detector = getattr(manager, "detector", None)
    if detector is None:
        return model or "unknown", "unavailable"
    if not model:
        model = getattr(detector, "name", None) or type(detector).__name__.lower()
    status = "simulation" if model == "mock" else "ready"
    return str(model), status


def _build_media_and_dvr_telemetry(manager: Any) -> dict[str, Any]:
    """Extract file-seek metadata and active rolling DVR window info for live telemetry."""
    vs = getattr(manager, "video_source", None)
    offset_s = getattr(vs, "last_media_time_s", None) if vs is not None else None
    duration_s = getattr(vs, "duration_s", None) if vs is not None else None
    is_seekable = bool(getattr(vs, "is_seekable", False)) if vs is not None else False
    dvr_info: dict[str, Any] | None = None
    try:
        from dashboard.services.dvr_service import get_dvr_service
        dvr_info = get_dvr_service().get_active_for_camera(manager.camera_id)
    except Exception:
        dvr_info = None
    return {
        "media_offset_sec": round(float(offset_s), 3) if offset_s is not None else None,
        "media_duration_s": round(float(duration_s), 3) if duration_s is not None else None,
        "is_seekable": is_seekable,
        "dvr": dvr_info,
    }


def _build_profiler_telemetry(manager: Any) -> dict[str, Any]:
    """Extract optional StageProfiler fields without breaking legacy fps contracts."""
    profiler = getattr(manager, "_stage_profiler", None)
    if profiler is None:
        worker = getattr(manager, "_worker", None)
        proc = getattr(worker, "_processor", None) if worker is not None else None
        profiler = getattr(proc, "profiler", None) if proc is not None else None
    if profiler is None or not hasattr(profiler, "snapshot"):
        return {}
    snap = profiler.snapshot()
    return {
        "ai_fps": float(snap.get("ai_fps", 0.0) or 0.0),
        "worker_fps": float(snap.get("worker_fps", 0.0) or 0.0),
        "drop_rate_pct": float(snap.get("drop_rate_pct", 0.0) or 0.0),
        "stage_ms": dict(snap.get("stage_ms") or {}),
    }


def build_stream_telemetry(
    manager: Any, tracks: dict[int, Any], curr_t: float,
    measured_fps: float, shape: tuple[int, ...], frame_count: int, *, step_res: Any = None,
) -> dict[str, Any]:
    """Construct comprehensive telemetry payload with ground plane projections."""
    rec_status = manager.get_recording_status() if hasattr(manager, "get_recording_status") else {"is_recording": False}
    detector_model, detector_status = _resolve_detector_telemetry(manager)
    src_w, src_h = (int(shape[1]) if len(shape) >= 2 else 0), (int(shape[0]) if len(shape) >= 1 else 0)
    inf_seq = int(getattr(step_res, "inference_frame_seq", frame_count) if step_res is not None else frame_count)
    inf_lag = round(max(0.0, float(getattr(step_res, "inference_lag_ms", 0.0) if step_res is not None else 0.0)), 1)
    svc = getattr(manager, "_processing_mode_service", None)
    sched = getattr(svc, "scheduler", None) if svc is not None else None
    cam_sched = sched.get_camera_summary(manager.camera_id) if sched is not None else {}
    homography = getattr(manager, "homography", None)
    return {
        "camera_id": manager.camera_id, "status": "online",
        "detector_model": detector_model, "detector_status": detector_status,
        "timestamp": curr_t, "fps": round(measured_fps, 1),
        "resolution": f"{src_w}x{src_h}", "source_resolution": [src_w, src_h],
        "frame_count": frame_count, "frame_seq": frame_count,
        "inference_frame_seq": inf_seq, "inference_lag_ms": inf_lag,
        "homography_calibrated": bool(homography is not None and getattr(homography, "is_calibrated", False)),
        "overlays": dict(manager.overlays), "active_tracks": _extract_track_telemetry(tracks, homography),
        "zones": _build_zones_data(manager.analytics), "tripwires": _build_tripwires_data(manager.analytics),
        "recent_alerts": _extract_recent_alerts(manager.event_bus),
        "unread_alert_count": _resolve_unread_alert_count(manager), "recording": rec_status,
        "priority_tier": getattr(step_res, "priority_tier", cam_sched.get("priority_tier", "P2")),
        "target_fps": getattr(step_res, "target_fps", cam_sched.get("target_fps", 0.0)),
        "motion_active": bool(getattr(step_res, "motion_active", cam_sched.get("motion_active", False))),
        "load_shed_stage": getattr(step_res, "load_shed_stage", cam_sched.get("load_shed_stage", "normal")),
        "replay_active": bool(getattr(step_res, "replay_active", False)),
        "armed": bool(getattr(manager, "is_armed", False)), "is_armed": bool(getattr(manager, "is_armed", False)),
        **_build_media_and_dvr_telemetry(manager),
        **_build_profiler_telemetry(manager),
    }
