#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Unified journey assembly merging sightings and world_timeline_events.

Handles UTC bound normalization, track_id fallback filtering, hop splitting on
camera/time-gap/zone/security-event boundaries, free-space tagging, media window
extraction, and pagination.
"""

import json
import time
from typing import Any

from intelligent_tracker.journey_models import EntityJourney, JourneyHop
from intelligent_tracker.journey_segmenter import (
    build_journey_hop,
    build_journey_narrative,
    parse_sighting_timestamp,
)
from intelligent_tracker.repositories.sightings_query_helpers import _normalize_timestamp_bound

_SEVERITY_RANK: dict[str, int] = {
    "": 0,
    "info": 1,
    "low": 2,
    "medium": 3,
    "warning": 4,
    "high": 5,
    "critical": 6,
}

_SECURITY_EVENT_TYPES: frozenset[str] = frozenset({
    "tripwire_crossed",
    "zone_intrusion",
    "security_alert",
    "loitering_alert",
    "loitering",
    "perimeter_breach",
    "unauthorized_access",
})


def parse_bound_to_epoch(raw: str | int | float | None) -> float | None:
    """Convert numeric or ISO-8601 timestamp bound into UTC epoch seconds."""
    norm = _normalize_timestamp_bound(raw)
    if not norm:
        return None
    ts = parse_sighting_timestamp(norm)
    return ts if ts > 0.0 else None


def fetch_entity_sightings(
    db: Any,
    resolved_id: int | None,
    track_id: int | None,
    start_time: str | int | float | None,
    end_time: str | int | float | None,
    camera_id: str | None = None,
    zone_id: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch entity sightings, applying time/camera/zone bounds on track_id fallback too."""
    if getattr(db, "_conn", None) is None:
        return [], None
    sightings: list[dict[str, Any]] = []
    if resolved_id is not None:
        sightings = db.query_sightings(
            entity_id=resolved_id,
            camera_id=camera_id,
            zone_id=zone_id,
            start_time=start_time,
            end_time=end_time,
            limit=2000,
        )
    if sightings or track_id is None:
        return sightings, None
    return _fetch_track_sightings_fallback(db, track_id, start_time, end_time, camera_id, zone_id)


def _fetch_track_sightings_fallback(
    db: Any,
    track_id: int,
    start_time: str | int | float | None,
    end_time: str | int | float | None,
    camera_id: str | None,
    zone_id: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Query sightings by track_id with optional UTC time, camera, and zone filters."""
    clauses = ["track_id = ?"]
    params: list[Any] = [track_id]
    for col, val in (("timestamp >= ?", _normalize_timestamp_bound(start_time)), ("timestamp <= ?", _normalize_timestamp_bound(end_time))):
        if val:
            clauses.append(col)
            params.append(val)
    if camera_id and camera_id.strip():
        cam = camera_id.strip()
        clauses.append("(camera_id = ? OR source = ?)")
        params.extend([cam, cam])
    if zone_id and zone_id.strip():
        clauses.append("zone_id = ?")
        params.append(zone_id.strip())
    sql = (
        "SELECT id, entity_id, track_id, source, camera_id, run_id, timestamp, "
        "zone_id, bbox, confidence, snapshot_path, video_filename, media_offset_sec "
        f"FROM sightings WHERE {' AND '.join(clauses)} ORDER BY timestamp ASC LIMIT 2000"
    )
    with db._lock:
        if db._conn is None:
            return [], None
        cur = db._conn.cursor()
        try:
            cur.execute(sql, tuple(params))
            rows = [dict(r) for r in cur.fetchall()]
        finally:
            cur.close()
    return rows, (f"Track #{track_id}" if rows else None)


def fetch_entity_timeline_events(
    db: Any,
    entity_id: int | None,
    entity_name: str | None,
    start_time: str | int | float | None,
    end_time: str | int | float | None,
    camera_id: str | None = None,
    zone_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch matching world_timeline_events for an entity as normalized journey records."""
    if getattr(db, "_conn", None) is None or not hasattr(db, "search_timeline_events"):
        return []
    if entity_id is None and not (entity_name and entity_name.strip()):
        return []
    start_ep = parse_bound_to_epoch(start_time)
    end_ep = parse_bound_to_epoch(end_time)
    raw_events = db.search_timeline_events(
        query="" if entity_id is not None else str(entity_name or "").strip(),
        entity_id=entity_id,
        camera_id=camera_id or None,
        zone_id=zone_id or None,
        start_time=start_ep,
        end_time=end_ep,
        limit=500,
    )
    normalized: list[dict[str, Any]] = []
    target_name = str(entity_name or "").strip().lower()
    for ev in raw_events:
        if entity_id is None and str(ev.get("entity_name") or "").strip().lower() != target_name:
            continue
        normalized.append(_normalize_timeline_event(ev))
    return normalized


def _normalize_timeline_event(ev: dict[str, Any]) -> dict[str, Any]:
    """Convert a world_timeline_events row into a sighting-compatible record."""
    meta = ev.get("metadata")
    if not isinstance(meta, dict):
        raw_json = ev.get("metadata_json")
        try:
            meta = json.loads(raw_json) if isinstance(raw_json, str) and raw_json.strip() else {}
        except Exception:
            meta = {}
    ev_type = str(ev.get("event_type") or "").strip()
    sev = str(ev.get("severity") or meta.get("severity") or "").strip().lower()
    is_alert = bool(ev.get("is_alert")) or ev_type in _SECURITY_EVENT_TYPES or sev in ("warning", "high", "critical")
    cam = str(ev.get("camera_id") or meta.get("camera_id") or "").strip()
    vfile = str(ev.get("video_filename") or meta.get("video_filename") or "").strip()
    offset = ev.get("media_offset_sec") if ev.get("media_offset_sec") is not None else meta.get("media_offset_sec")
    return {
        "entity_id": ev.get("entity_id"),
        "track_id": meta.get("track_id"),
        "source": cam or vfile or "cam_01",
        "camera_id": cam,
        "run_id": str(ev.get("run_id") or meta.get("run_id") or "").strip(),
        "timestamp": float(ev.get("timestamp") or 0.0),
        "zone_id": str(ev.get("zone_id") or "").strip() or None,
        "bbox": meta.get("bbox"),
        "confidence": float(ev.get("confidence") or 1.0),
        "snapshot_path": str(meta.get("snapshot_path") or "").strip(),
        "video_filename": vfile,
        "media_offset_sec": float(offset or 0.0),
        "_is_timeline_event": True,
        "_event_type": ev_type,
        "_severity": sev,
        "_is_alert": is_alert,
    }


def _should_split_hop(
    current_cam: str,
    current_zone: str,
    current_hop: list[dict[str, Any]],
    record: dict[str, Any],
    max_hop_gap_seconds: float,
) -> bool:
    """Return True when the incoming record should begin a new JourneyHop."""
    cam = str(record.get("camera_id") or "").strip() or str(record.get("source") or "").strip() or "cam_01"
    if cam != current_cam:
        return True
    prev_ts = parse_sighting_timestamp(current_hop[-1].get("timestamp"))
    cur_ts = parse_sighting_timestamp(record.get("timestamp"))
    if cur_ts - prev_ts > max_hop_gap_seconds:
        return True
    rec_zone = str(record.get("zone_id") or "").strip()
    if rec_zone and current_zone and rec_zone != current_zone:
        return True
    if bool(rec_zone) != bool(current_zone):
        if record.get("_is_timeline_event") and not rec_zone and abs(cur_ts - prev_ts) <= 5.0:
            return False
        return True
    if record.get("_is_alert") and abs(cur_ts - prev_ts) > 5.0:
        return True
    return False


def _enrich_hop_metadata(hop: JourneyHop, records: list[dict[str, Any]]) -> JourneyHop:
    """Populate event_types, alert_count, max_severity, is_free_space, and media range."""
    event_types_set: set[str] = set()
    alert_count = 0
    max_sev = ""
    media_offsets: list[float] = []
    for rec in records:
        ev_type = str(rec.get("_event_type") or "").strip()
        if ev_type:
            event_types_set.add(ev_type)
        if rec.get("_is_alert"):
            alert_count += 1
        sev = str(rec.get("_severity") or "").strip().lower()
        if _SEVERITY_RANK.get(sev, 0) > _SEVERITY_RANK.get(max_sev, 0):
            max_sev = sev
        vfile = str(rec.get("video_filename") or "").strip()
        raw_off = rec.get("media_offset_sec")
        if vfile and raw_off is not None:
            try:
                media_offsets.append(max(0.0, float(raw_off)))
            except (TypeError, ValueError):
                pass
    hop.event_types = sorted(event_types_set)
    hop.alert_count = alert_count
    hop.max_severity = max_sev
    hop.is_free_space = (not bool(hop.zone_id)) and (not hop.event_types) and (alert_count == 0)
    if media_offsets:
        m_start = round(min(media_offsets), 2)
        m_end = round(max(media_offsets), 2)
        if m_end <= m_start:
            m_end = round(m_start + max(1.0, hop.duration_seconds), 2)
        hop.media_start_sec = m_start
        hop.media_end_sec = m_end
    return hop


def merge_and_segment_journey(
    sightings: list[dict[str, Any]],
    timeline_events: list[dict[str, Any]],
    max_hop_gap_seconds: float = 60.0,
    coordinate_mapper: Any = None,
    homographies: dict[str, Any] | None = None,
    zones_events_only: bool = False,
) -> list[JourneyHop]:
    """Merge sightings and timeline events chronologically and segment into enriched hops."""
    combined = sorted(
        list(sightings) + list(timeline_events),
        key=lambda r: parse_sighting_timestamp(r.get("timestamp")),
    )
    if not combined:
        return []
    hops: list[JourneyHop] = []
    current_records: list[dict[str, Any]] = []
    current_cam = ""
    current_zone = ""
    for rec in combined:
        cam = str(rec.get("camera_id") or "").strip() or str(rec.get("source") or "").strip() or "cam_01"
        zone = str(rec.get("zone_id") or "").strip()
        if not current_records:
            current_cam, current_zone, current_records = cam, zone, [rec]
            continue
        if _should_split_hop(current_cam, current_zone, current_records, rec, max_hop_gap_seconds):
            hop = build_journey_hop(len(hops) + 1, current_cam, current_records, hops, coordinate_mapper, homographies)
            hops.append(_enrich_hop_metadata(hop, current_records))
            current_cam, current_zone, current_records = cam, zone, [rec]
        else:
            current_records.append(rec)
            if not current_zone and zone:
                current_zone = zone
    if current_records:
        hop = build_journey_hop(len(hops) + 1, current_cam, current_records, hops, coordinate_mapper, homographies)
        hops.append(_enrich_hop_metadata(hop, current_records))
    if zones_events_only:
        hops = _filter_zones_events_only(hops)
    return hops


def _filter_zones_events_only(hops: list[JourneyHop]) -> list[JourneyHop]:
    """Drop free-space-only hops and recompute hop indices and transit deltas."""
    kept = [h for h in hops if not h.is_free_space]
    prev_end: float | None = None
    for idx, hop in enumerate(kept, start=1):
        hop.hop_index = idx
        hop.transit_time_from_prev = round(max(0.0, hop.start_time - prev_end), 1) if prev_end is not None else None
        prev_end = hop.end_time
    return kept


def paginate_hops(
    hops: list[JourneyHop],
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[JourneyHop], int, int, int, bool]:
    """Slice hops for 1-indexed pagination and return pagination metadata."""
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(200, int(page_size or 50)))
    total_hops = len(hops)
    start = (safe_page - 1) * safe_size
    sliced = hops[start : start + safe_size]
    has_more = (start + len(sliced)) < total_hops
    return sliced, total_hops, safe_page, safe_size, has_more


def assemble_entity_journey(
    resolved_id: int | None,
    resolved_name: str,
    resolved_category: str,
    all_hops: list[JourneyHop],
    *,
    page: int = 1,
    page_size: int = 50,
) -> EntityJourney:
    """Build a paginated EntityJourney from the full chronological list of hops."""
    paged_hops, total_hops, safe_page, safe_size, has_more = paginate_hops(all_hops, page=page, page_size=page_size)
    if not all_hops:
        now = time.time()
        return EntityJourney(
            entity_id=resolved_id, entity_name=resolved_name, category=resolved_category,
            total_hops=0, total_duration_seconds=0.0, first_seen=now, last_seen=now,
            hops=[], summary_narrative="No sightings found matching search criteria.",
            page=safe_page, page_size=safe_size, has_more=False,
        )
    first_ts, last_ts = all_hops[0].start_time, all_hops[-1].end_time
    global_path = [pt for hop in all_hops for pt in hop.global_path]
    return EntityJourney(
        entity_id=resolved_id, entity_name=resolved_name, category=resolved_category,
        total_hops=total_hops, total_duration_seconds=round(max(0.0, last_ts - first_ts), 1),
        first_seen=first_ts, last_seen=last_ts, hops=paged_hops,
        summary_narrative=build_journey_narrative(resolved_name, all_hops),
        global_start_xy=global_path[0] if global_path else None,
        global_end_xy=global_path[-1] if global_path else None,
        global_path=global_path, page=safe_page, page_size=safe_size, has_more=has_more,
    )
