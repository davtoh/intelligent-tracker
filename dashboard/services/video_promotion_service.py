"""Video-to-Live Customization Promotion Service (OBS-172).

Resolves persisted video-scoped HUB overlays (including the latest non-empty
sparse ``hud_timeline`` snapshot), zones, and tripwires from SQLite
``video_metadata`` into live camera ``overlays`` and ``ScenarioManager`` calls.
"""

import json
import logging
from typing import Any

from dashboard.schemas_hubs import validate_hub_entry
from intelligent_tracker.repositories.video_schema import safe_video_basename

logger = logging.getLogger("intelligent_tracker.dashboard.video_promotion")


class CameraIdConflictError(ValueError):
    """Raised when promoting a video would overwrite an existing camera ID."""


def _parse_json_value(value: Any, fallback: Any) -> Any:
    """Parse JSON strings defensively; pass through already-decoded containers."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return fallback
    return value if value is not None else fallback


def load_video_promotion_record(db: Any, filename: str) -> dict[str, Any] | None:
    """Load a ``video_metadata`` record safely for ``filename``."""
    if db is None or not hasattr(db, "get_video_metadata"):
        return None
    safe_name = safe_video_basename(filename)
    if not safe_name:
        return None
    record = db.get_video_metadata(safe_name)
    return record if isinstance(record, dict) else None


def _merge_validated_hub_map(
    target: dict[str, dict[str, Any]],
    raw_map: Any,
) -> None:
    """Validate and merge a dict of HUB descriptors into ``target``."""
    if not isinstance(raw_map, dict):
        return
    for hub_id, patch in raw_map.items():
        if not isinstance(hub_id, str) or not isinstance(patch, dict):
            continue
        try:
            target[hub_id] = validate_hub_entry(hub_id, patch, existing=target.get(hub_id))
        except ValueError as exc:
            logger.warning("Skipping invalid video HUB '%s' during promotion: %s", hub_id, exc)


def _select_latest_non_empty_timeline_hubs(raw_timeline: Any) -> dict[str, Any] | None:
    """Return the ``hubs`` dict of the latest non-empty sorted ``hud_timeline`` entry."""
    timeline = _parse_json_value(raw_timeline, [])
    if not isinstance(timeline, list):
        return None
    candidates: list[tuple[float, dict[str, Any]]] = []
    for entry in timeline:
        if not isinstance(entry, dict):
            continue
        hubs = entry.get("hubs")
        if not isinstance(hubs, dict) or not hubs:
            continue
        try:
            t_val = float(entry.get("time") or 0.0)
        except (TypeError, ValueError):
            t_val = 0.0
        candidates.append((t_val, hubs))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def resolve_video_hubs_for_live(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve persisted video HUBs and latest ``hud_timeline`` snapshot into live overlays.

    Returns ``{"hubs": ..., "hud_position": ...}`` when at least one valid HUB
    exists, or ``None`` when the video has no saved HUB metadata.
    """
    if not isinstance(record, dict):
        return None
    merged: dict[str, dict[str, Any]] = {}
    base_hubs = _parse_json_value(record.get("hubs", record.get("hubs_json")), {})
    _merge_validated_hub_map(merged, base_hubs)
    latest_timeline_hubs = _select_latest_non_empty_timeline_hubs(
        record.get("hud_timeline", record.get("hud_timeline_json"))
    )
    _merge_validated_hub_map(merged, latest_timeline_hubs)
    if not merged:
        return None
    overlays: dict[str, Any] = {"hubs": merged}
    canvas_hub = merged.get("canvas_hub")
    if isinstance(canvas_hub, dict):
        overlays["hud_position"] = {
            "x": float(canvas_hub["x"]),
            "y": float(canvas_hub["y"]),
            "anchor": str(canvas_hub.get("anchor", "top-left")),
        }
    return overlays


def _coerce_color(raw: Any, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            return (int(raw[0]), int(raw[1]), int(raw[2]))
        except (TypeError, ValueError):
            return default
    return default


def map_video_zone_to_live(zone: dict[str, Any]) -> dict[str, Any] | None:
    """Map a video-scoped zone entry to ``ScenarioManager.save_zone`` kwargs."""
    if not isinstance(zone, dict):
        return None
    name = str(zone.get("name") or zone.get("zone_id") or "").strip()
    raw_pts = zone.get("points") or zone.get("polygon") or []
    polygon = [[float(p[0]), float(p[1])] for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    if not name or len(polygon) < 3:
        return None
    raw_type = str(zone.get("zone_type") or "").strip()
    category_filter = "" if raw_type.lower() in ("", "general", "default") else raw_type
    raw_cap = zone.get("max_occupancy")
    capacity_limit = int(raw_cap) if raw_cap is not None and raw_cap != "" else None
    raw_dwell = zone.get("dwell_threshold_sec")
    dwell_threshold = float(raw_dwell) if raw_dwell is not None and raw_dwell != "" else 5.0
    return {
        "name": name,
        "polygon": polygon,
        "category_filter": category_filter,
        "dwell_threshold": dwell_threshold,
        "capacity_limit": capacity_limit,
        "color": _coerce_color(zone.get("color"), (0, 200, 100)),
        "active": bool(zone.get("active", True)),
    }


def map_video_tripwire_to_live(tw: dict[str, Any]) -> dict[str, Any] | None:
    """Map a video-scoped tripwire entry to ``ScenarioManager.save_tripwire`` kwargs."""
    if not isinstance(tw, dict):
        return None
    name = str(tw.get("name") or tw.get("tripwire_id") or "").strip()
    pt1 = tw.get("pt1") or tw.get("start")
    pt2 = tw.get("pt2") or tw.get("end")
    if not name or not (isinstance(pt1, (list, tuple)) and len(pt1) >= 2 and isinstance(pt2, (list, tuple)) and len(pt2) >= 2):
        return None
    p1 = [float(pt1[0]), float(pt1[1])]
    p2 = [float(pt2[0]), float(pt2[1])]
    pos_raw = tw.get("direction_label_pos")
    neg_raw = tw.get("direction_label_neg")
    pos_label = "" if pos_raw is None else str(pos_raw).strip()
    neg_label = "" if neg_raw is None else str(neg_raw).strip()
    line_segment = [p2, p1] if (pos_label.upper() == "OUT" and neg_label.upper() == "IN") else [p1, p2]
    one_sided = bool(pos_label) != bool(neg_label)
    bidirectional = False if one_sided else bool(tw.get("bidirectional", True))
    return {
        "name": name,
        "line_segment": line_segment,
        "bidirectional": bidirectional,
        "color": _coerce_color(tw.get("color"), (0, 255, 255)),
        "active": bool(tw.get("active", True)),
    }


def _rollback_promoted_scenarios(
    scenario_mgr: Any,
    camera_id: str,
    saved_zones: list[str],
    saved_tripwires: list[str],
) -> None:
    """Best-effort compensating cleanup for partially promoted zones and tripwires."""
    if hasattr(scenario_mgr, "delete_tripwire"):
        for name in reversed(list(dict.fromkeys(saved_tripwires))):
            try:
                scenario_mgr.delete_tripwire(camera_id, name)
            except Exception as exc:
                logger.warning("Failed to roll back tripwire '%s' for [%s]: %s", name, camera_id, exc)
    if hasattr(scenario_mgr, "delete_zone"):
        for name in reversed(list(dict.fromkeys(saved_zones))):
            try:
                scenario_mgr.delete_zone(camera_id, name)
            except Exception as exc:
                logger.warning("Failed to roll back zone '%s' for [%s]: %s", name, camera_id, exc)


def _ensure_camera_id_available(pool: Any, camera_id: str) -> None:
    """Raise ``CameraIdConflictError`` when ``camera_id`` already exists in ``pool``."""
    existing_cfgs = getattr(pool, "camera_configs", None)
    if not isinstance(existing_cfgs, dict):
        return
    lock = getattr(pool, "_lock", None)
    if lock is not None and hasattr(lock, "__enter__"):
        with lock:
            exists = camera_id in existing_cfgs
    else:
        exists = camera_id in existing_cfgs
    if exists:
        raise CameraIdConflictError(f"Camera ID '{camera_id}' already exists")


def promote_video_scenarios_to_camera(
    record: dict[str, Any] | None,
    scenario_mgr: Any,
    camera_id: str,
    stream_mgr: Any = None,
) -> tuple[int, int]:
    """Copy saved video zones & tripwires into ``scenario_mgr`` and apply to ``stream_mgr``."""
    if not isinstance(record, dict) or scenario_mgr is None:
        return 0, 0
    raw_zones = _parse_json_value(record.get("zones", record.get("zones_json")), [])
    raw_tws = _parse_json_value(record.get("tripwires", record.get("tripwires_json")), [])
    saved_zones: list[str] = []
    saved_tws: list[str] = []
    try:
        for zone in (raw_zones if isinstance(raw_zones, list) else []):
            mapped = map_video_zone_to_live(zone)
            if mapped is not None:
                scenario_mgr.save_zone(camera_id=camera_id, **mapped)
                saved_zones.append(mapped["name"])
        for tw in (raw_tws if isinstance(raw_tws, list) else []):
            mapped = map_video_tripwire_to_live(tw)
            if mapped is not None:
                scenario_mgr.save_tripwire(camera_id=camera_id, **mapped)
                saved_tws.append(mapped["name"])
        if (saved_zones or saved_tws) and stream_mgr is not None:
            scenario_mgr.apply_to_stream_manager(stream_mgr)
    except Exception:
        _rollback_promoted_scenarios(scenario_mgr, camera_id, saved_zones, saved_tws)
        raise
    return len(saved_zones), len(saved_tws)


def _rollback_camera_registration(pool: Any, camera_id: str) -> None:
    """Best-effort removal of a newly registered camera after promotion fails."""
    if not hasattr(pool, "remove_camera"):
        return
    try:
        pool.remove_camera(camera_id)
    except Exception as exc:
        logger.warning("Failed to roll back promoted camera [%s]: %s", camera_id, exc)


def register_video_with_customizations(
    pool: Any,
    db: Any,
    scenario_mgr: Any,
    *,
    safe_name: str,
    camera_id: str,
    name: str,
    source: str,
    detector: str,
    tracker: str,
    confidence: float,
    classes: list[str] | None,
    tracked_categories: list[str] | None,
    copy_hubs: bool,
    copy_scenarios: bool,
) -> dict[str, int]:
    """Register a video camera on ``pool`` and optionally promote saved HUBs/scenarios."""
    _ensure_camera_id_available(pool, camera_id)
    record = load_video_promotion_record(db, safe_name) if (copy_hubs or copy_scenarios) else None
    overlays = resolve_video_hubs_for_live(record) if copy_hubs else None
    mgr = pool.add_camera(
        camera_id=camera_id, name=name, source=source, cam_type="video_file",
        detector=detector, tracker=tracker, confidence=confidence,
        classes=classes, tracked_categories=tracked_categories, enabled=True, overlays=overlays,
    )
    try:
        copied_zones, copied_tripwires = (
            promote_video_scenarios_to_camera(record, scenario_mgr, camera_id, mgr)
            if copy_scenarios and scenario_mgr is not None else (0, 0)
        )
    except Exception:
        _rollback_camera_registration(pool, camera_id)
        raise
    return {
        "copied_hubs_count": len(overlays["hubs"]) if overlays else 0,
        "copied_zones_count": copied_zones,
        "copied_tripwires_count": copied_tripwires,
    }
