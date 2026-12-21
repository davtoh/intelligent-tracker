"""Live recording canvas-layer snapshot buffering and report assembly helpers."""

from typing import Any, Callable

import numpy as np

from dashboard.services.video_hud_timeline import (
    create_hud_timeline_state,
    persist_recording_video_metadata,
    sample_hud_timeline_tick,
)

_MAX_TRAIL_POINTS = 30
_MAX_ALERTS = 500
MAX_RECORDED_FRAMES = 3600


def create_live_stats(
    overlays_getter: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Initialize mutable live-capture aggregation state for a new recording."""
    return {
        "frames_processed": 0,
        "total_detections": 0,
        "total_sightings": 0,
        "entity_ids": set(),
        "entities": {},
        "zones": [],
        "tripwires": [],
        "zone_metrics": {},
        "tripwire_counts": {},
        "alerts": [],
        "start_ts": None,
        "had_tracks": False,
        "_last_inference_seq": None,
        "_hud_timeline_state": create_hud_timeline_state(overlays_getter),
    }


def persist_live_video_metadata(
    db_getter: Callable[[], Any] | None,
    meta: dict[str, Any],
    stats: dict[str, Any],
) -> dict[str, Any] | None:
    """Seed ``video_metadata`` outside locks when a live recording finalizes."""
    db = db_getter() if callable(db_getter) else None
    return persist_recording_video_metadata(db, meta, stats)


def _extract_scaled_trail(trk: Any, td: dict[str, Any], sx: float, sy: float) -> list[list[float]]:
    """Extract and scale bounded pixel-space trail coordinates for a track."""
    raw_pts = td.get("trail")
    if not raw_pts and not isinstance(trk, dict):
        raw_pts = getattr(trk, "history", None)
    if not raw_pts:
        return []
    pts = list(raw_pts)[-_MAX_TRAIL_POINTS:]
    scaled: list[list[float]] = []
    for pt in pts:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            scaled.append([round(float(pt[0]) * sx, 1), round(float(pt[1]) * sy, 1)])
    return scaled


def _serialize_step_tracks(step_res: Any, sx: float, sy: float) -> list[dict[str, Any]]:
    """Serialize active tracks from a FrameStepResult with optional resolution scaling."""
    tracks_raw = getattr(step_res, "tracks", None) or {}
    track_objs = tracks_raw.values() if isinstance(tracks_raw, dict) else tracks_raw
    active_tracks: list[dict[str, Any]] = []
    scale_needed = abs(sx - 1.0) > 1e-4 or abs(sy - 1.0) > 1e-4
    for trk in track_objs:
        if not (hasattr(trk, "to_dict") or isinstance(trk, dict)):
            continue
        td = dict(trk.to_dict() if hasattr(trk, "to_dict") else trk)
        bbox = td.get("bbox")
        if scale_needed and isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
            td["bbox"] = [
                round(float(bbox[0]) * sx, 2), round(float(bbox[1]) * sy, 2),
                round(float(bbox[2]) * sx, 2), round(float(bbox[3]) * sy, 2),
            ]
        trail = _extract_scaled_trail(trk, td, sx, sy)
        if trail:
            td["trail"] = trail
        active_tracks.append(td)
    return active_tracks


def _record_entity_occurrence(
    entities: dict[Any, dict[str, Any]],
    eid: Any,
    rel_time: float,
    *,
    name: str | None = None,
    category: str | None = None,
    confidence: float = 0.0,
    is_sighting: bool = False,
) -> None:
    """Upsert per-entity occurrence stats during live recording."""
    entry = entities.get(eid)
    if entry is None:
        entry = {
            "entity_id": eid,
            "name": name or f"Entity {eid}",
            "category": category or "person",
            "first_seen": rel_time,
            "last_seen": rel_time,
            "sighting_count": 0,
            "max_confidence": round(float(confidence or 0.0), 3),
        }
        entities[eid] = entry
    else:
        entry["last_seen"] = max(float(entry["last_seen"]), rel_time)
        entry["max_confidence"] = max(float(entry["max_confidence"]), round(float(confidence or 0.0), 3))
        if name and (not entry.get("name") or str(entry["name"]).startswith("Entity ")):
            entry["name"] = name
        if category and entry.get("category") in (None, "", "person"):
            entry["category"] = category
    if is_sighting:
        entry["sighting_count"] = int(entry["sighting_count"]) + 1


def _accumulate_entities_and_sightings(
    step_res: Any,
    active_tracks: list[dict[str, Any]],
    rel_time: float,
    live_stats: dict[str, Any],
    *,
    include_identifications: bool = True,
) -> None:
    """Update entity IDs, sighting counts, and entity occurrence summaries."""
    entities = live_stats.setdefault("entities", {})
    entity_ids = live_stats.setdefault("entity_ids", set())
    if include_identifications:
        for ev in (getattr(step_res, "identifications", None) or []):
            is_dict = isinstance(ev, dict)
            eid = ev.get("entity_id") if is_dict else getattr(ev, "entity_id", None)
            if eid is None:
                continue
            entity_ids.add(eid)
            live_stats["total_sightings"] = int(live_stats.get("total_sightings", 0)) + 1
            name = ev.get("entity_name") if is_dict else getattr(ev, "entity_name", None)
            cat = ev.get("category") if is_dict else getattr(ev, "category", None)
            conf = ev.get("confidence", 0.0) if is_dict else getattr(ev, "confidence", getattr(ev, "similarity", 0.0))
            _record_entity_occurrence(entities, eid, rel_time, name=name, category=cat, confidence=float(conf or 0.0), is_sighting=True)
    for tr in active_tracks:
        eid = tr.get("entity_id")
        if eid is None:
            continue
        entity_ids.add(eid)
        name = tr.get("entity_name") or tr.get("identity_label")
        cat = tr.get("entity_category") or tr.get("category") or tr.get("label")
        _record_entity_occurrence(entities, eid, rel_time, name=name, category=cat, confidence=float(tr.get("confidence") or 0.0))


def _accumulate_spatial_and_alerts(
    step_res: Any,
    zones: list[dict[str, Any]] | None,
    tripwires: list[dict[str, Any]] | None,
    rel_time: float,
    live_stats: dict[str, Any],
    *,
    include_alerts: bool = True,
) -> None:
    """Capture latest zone/tripwire geometry, metrics, and bounded step alerts."""
    if zones:
        live_stats["zones"] = [dict(z) for z in zones]
        z_metrics = live_stats.setdefault("zone_metrics", {})
        for z in zones:
            zname = z.get("name")
            if not zname:
                continue
            prev = z_metrics.get(zname, {"max_occupancy": 0, "breached": False})
            z_metrics[zname] = {
                "occupancy": int(z.get("occupancy", 0) or 0),
                "max_occupancy": max(int(prev.get("max_occupancy", 0)), int(z.get("occupancy", 0) or 0)),
                "breached": bool(prev.get("breached") or z.get("is_breached")),
            }
    if tripwires:
        live_stats["tripwires"] = [dict(tw) for tw in tripwires]
        tw_counts = live_stats.setdefault("tripwire_counts", {})
        for tw in tripwires:
            tname = tw.get("name")
            if tname:
                tw_counts[tname] = {"in": int(tw.get("in_count", 0) or 0), "out": int(tw.get("out_count", 0) or 0)}
    analytics = getattr(step_res, "analytics", None) if include_alerts else None
    alerts_out = live_stats.setdefault("alerts", [])
    if isinstance(analytics, dict) and len(alerts_out) < _MAX_ALERTS:
        for key in ("alerts", "zone_events", "tripwire_events", "rsac_events"):
            for ev in (analytics.get(key) or []):
                if len(alerts_out) >= _MAX_ALERTS:
                    break
                item = ev.to_dict() if hasattr(ev, "to_dict") else (dict(ev) if isinstance(ev, dict) else {"event": str(ev)})
                item.setdefault("media_offset_sec", rel_time)
                alerts_out.append(item)


def capture_step_snapshot(
    step_res: Any, written_frame: np.ndarray, active_meta: dict[str, Any] | None,
    recorded_frames: list[dict[str, Any]], live_stats: dict[str, Any], *,
    zones: list[dict[str, Any]] | None = None, tripwires: list[dict[str, Any]] | None = None,
    cfr_frames_written: int | None = None, max_recorded_frames: int = MAX_RECORDED_FRAMES,
) -> None:
    """Buffer CFR-aligned tracks, zones, tripwires, and occurrence tallies for Video Studio."""
    ts = float(getattr(step_res, "timestamp", 0.0) or 0.0)
    if live_stats.get("start_ts") is None:
        live_stats["start_ts"] = ts
    fps = float((active_meta or {}).get("fps") or 20.0)
    frame_idx = int(live_stats.get("frames_processed", 0))
    cfr_idx = max(0, int(cfr_frames_written) - 1) if (cfr_frames_written is not None and int(cfr_frames_written) > 0) else frame_idx
    rel_time = round(cfr_idx / max(1.0, fps), 3)
    out_h, out_w = written_frame.shape[:2]
    frame_obj = getattr(step_res, "frame", None)
    src_h, src_w = (frame_obj.shape[:2] if frame_obj is not None and hasattr(frame_obj, "shape") else (out_h, out_w))
    sx, sy = (out_w / float(src_w) if src_w else 1.0), (out_h / float(src_h) if src_h else 1.0)
    active_tracks = _serialize_step_tracks(step_res, sx, sy)
    detections_raw = getattr(step_res, "detections", None) or []
    raw_inf_seq = getattr(step_res, "inference_frame_seq", None)
    inf_seq = int(raw_inf_seq) if raw_inf_seq is not None and int(raw_inf_seq) > 0 else None
    is_fresh_inference = (inf_seq is None) or (live_stats.get("_last_inference_seq") != inf_seq)
    if inf_seq is not None and is_fresh_inference:
        live_stats["_last_inference_seq"] = inf_seq
    live_stats["frames_processed"] = frame_idx + 1
    live_stats["total_detections"] = int(live_stats.get("total_detections", 0)) + (len(detections_raw) if detections_raw else len(active_tracks))
    _accumulate_entities_and_sightings(step_res, active_tracks, rel_time, live_stats, include_identifications=is_fresh_inference)
    _accumulate_spatial_and_alerts(step_res, zones, tripwires, rel_time, live_stats, include_alerts=is_fresh_inference)
    sample_hud_timeline_tick(live_stats.get("_hud_timeline_state"), rel_time)
    if active_tracks or live_stats.get("had_tracks"):
        live_stats["had_tracks"] = bool(active_tracks)
        entry: dict[str, Any] = {"time": rel_time, "frame": cfr_idx, "source_resolution": [int(out_w), int(out_h)], "tracks": active_tracks}
        if zones: entry["zones"] = [dict(z) for z in zones]
        if tripwires: entry["tripwires"] = [dict(tw) for tw in tripwires]
        recorded_frames.append(entry)
        cap = max(1, int(max_recorded_frames))
        if len(recorded_frames) > cap: del recorded_frames[:-cap]


def build_live_capture_report(
    camera_id: str,
    meta: dict[str, Any],
    frames: list[dict[str, Any]],
    stats: dict[str, Any],
) -> dict[str, Any]:
    """Build rich Occurrence Indexing Report dictionary for a live_capture video run."""
    w = meta.get("width") or (frames[0]["source_resolution"][0] if frames else 640)
    h = meta.get("height") or (frames[0]["source_resolution"][1] if frames else 480)
    fps = float(meta.get("fps") or 20.0)
    entities_map = stats.get("entities") or {}
    entities_list = sorted(entities_map.values(), key=lambda e: (float(e.get("first_seen", 0.0)), str(e.get("entity_id", ""))))
    return {
        "frames_processed": int(stats.get("frames_processed", 0)),
        "total_detections": int(stats.get("total_detections", 0)),
        "total_sightings": int(stats.get("total_sightings", 0)),
        "unique_entities_identified": len(stats.get("entity_ids") or ()),
        "source_resolution": [int(w), int(h)],
        "source_fps": fps,
        "camera_id": camera_id,
        "entities": entities_list,
        "zones": list(stats.get("zones") or []),
        "tripwires": list(stats.get("tripwires") or []),
        "zone_metrics": dict(stats.get("zone_metrics") or {}),
        "tripwire_counts": dict(stats.get("tripwire_counts") or {}),
        "alerts": list(stats.get("alerts") or []),
        "recording_layers": {
            "annotated_video": bool(meta.get("annotated", True)),
            "record_layers": bool(meta.get("record_layers", True)),
        },
    }
