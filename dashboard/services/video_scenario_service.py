"""Video-Scoped Scenario & HUB Metadata Service (OBS-148, OBS-150, OBS-161).

Persists video-scoped zones, tripwires, HUB overlays, and sparse HUD timelines
in SQLite ``video_metadata`` keyed by ``transcode_root``, keeping live-camera
``ScenarioManager`` and ``configs/scenarios.yaml`` completely isolated
(preserving ``OBS-110``).
"""

import copy
from typing import Any

from dashboard.schemas_hubs import (
    DEFAULT_HUBS,
    default_hubs,
    validate_hub_entry,
)
from dashboard.services.video_hud_timeline import (
    extract_hud_search_fields,
    normalize_hubs_snapshot,
)
from intelligent_tracker.repositories.video_schema import (
    compute_transcode_root,
    safe_video_basename,
)


def _normalize_zone_item(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a video-scoped zone dictionary for persistence."""
    name = str(item.get("name") or item.get("zone_id") or "").strip()
    if not name:
        raise ValueError("Zone entry requires a non-empty 'name'.")
    pts = item.get("points") or item.get("polygon") or []
    clean_pts = [[float(p[0]), float(p[1])] for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(clean_pts) < 3:
        raise ValueError(f"Zone '{name}' requires at least 3 polygon points.")
    return {
        "name": name,
        "points": clean_pts,
        "zone_type": str(item.get("zone_type") or "general"),
        "color": list(item.get("color") or [0, 255, 136]),
        "max_occupancy": item.get("max_occupancy"),
        "dwell_threshold_sec": item.get("dwell_threshold_sec"),
        "active": bool(item.get("active", True)),
    }


def _normalize_tripwire_item(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a video-scoped tripwire dictionary for persistence."""
    name = str(item.get("name") or item.get("tripwire_id") or "").strip()
    if not name:
        raise ValueError("Tripwire entry requires a non-empty 'name'.")
    pt1 = item.get("pt1") or item.get("start")
    pt2 = item.get("pt2") or item.get("end")
    if not (isinstance(pt1, (list, tuple)) and len(pt1) >= 2 and isinstance(pt2, (list, tuple)) and len(pt2) >= 2):
        raise ValueError(f"Tripwire '{name}' requires valid 'pt1' and 'pt2' endpoints.")
    return {
        "name": name,
        "pt1": [float(pt1[0]), float(pt1[1])],
        "pt2": [float(pt2[0]), float(pt2[1])],
        "direction_label_pos": str(item.get("direction_label_pos") or "IN"),
        "direction_label_neg": str(item.get("direction_label_neg") or "OUT"),
        "color": list(item.get("color") or [0, 200, 255]),
        "active": bool(item.get("active", True)),
    }


def _merge_validated_hubs(
    existing_hubs: dict[str, Any] | None,
    hubs_patch: dict[str, Any] | None,
    *,
    replace: bool = False,
) -> dict[str, dict[str, Any]]:
    """Validate and merge HUB entries against defaults and existing metadata."""
    base = default_hubs() if replace else {**default_hubs(), **normalize_hubs_snapshot(existing_hubs)}
    if not isinstance(hubs_patch, dict):
        return base
    for hub_id, entry in hubs_patch.items():
        if not isinstance(hub_id, str) or not hub_id.strip():
            continue
        if entry is None:
            if hub_id not in DEFAULT_HUBS:
                base.pop(hub_id, None)
            continue
        if not isinstance(entry, dict):
            raise ValueError(f"HUB '{hub_id}' payload must be an object or null.")
        base[hub_id] = validate_hub_entry(hub_id, entry, existing=base.get(hub_id))
    return base


def _normalize_hud_timeline(raw_timeline: Any) -> list[dict[str, Any]]:
    """Validate and sort sparse ``hud_timeline`` entries by ascending ``time``."""
    if not isinstance(raw_timeline, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw_timeline:
        if not isinstance(entry, dict):
            continue
        t_val = round(max(0.0, float(entry.get("time") or 0.0)), 3)
        hubs = normalize_hubs_snapshot(entry.get("hubs"))
        out.append({"time": t_val, "hubs": hubs})
    out.sort(key=lambda item: item["time"])
    return out


def _format_scenario_response(filename: str, record: dict[str, Any] | None) -> dict[str, Any]:
    """Build API payload for ``GET/PUT /api/video-scenarios/{filename}``."""
    safe_name = safe_video_basename(filename)
    root = compute_transcode_root(safe_name)
    rec = record or {}
    hubs = {**default_hubs(), **normalize_hubs_snapshot(rec.get("hubs"))}
    timeline = list(rec.get("hud_timeline") or [])
    search = extract_hud_search_fields(hubs, timeline, rec.get("hud_tags"))
    return {
        "filename": safe_name,
        "transcode_root": root,
        "zones": copy.deepcopy(rec.get("zones") or []),
        "tripwires": copy.deepcopy(rec.get("tripwires") or []),
        "hubs": hubs,
        "hud_timeline": copy.deepcopy(timeline),
        "hud_tags": search["hud_tags"],
        "hud_titles": search["hud_titles"],
        "hud_labels": search["hud_labels"],
        "has_video_metadata": record is not None,
        "updated_at": float(rec.get("updated_at") or 0.0),
    }


def get_video_scenario(db: Any, filename: str) -> dict[str, Any]:
    """Return persisted video-scoped scenario & HUB metadata (or defaults)."""
    safe_name = safe_video_basename(filename)
    if not compute_transcode_root(safe_name):
        raise ValueError("Invalid video filename.")
    record = db.get_video_metadata(safe_name) if db is not None and hasattr(db, "get_video_metadata") else None
    return _format_scenario_response(safe_name, record)


def _extract_scenario_updates(existing: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize optional zones, tripwires, hubs, timeline, and tags from payload."""
    zones = [_normalize_zone_item(z) for z in payload["zones"]] if payload.get("zones") is not None else None
    tripwires = [_normalize_tripwire_item(t) for t in payload["tripwires"]] if payload.get("tripwires") is not None else None
    hubs = (
        _merge_validated_hubs(existing.get("hubs"), payload["hubs"], replace=bool(payload.get("replace_hubs", False)))
        if payload.get("hubs") is not None
        else None
    )
    timeline = _normalize_hud_timeline(payload["hud_timeline"]) if payload.get("hud_timeline") is not None else None
    tags = [str(t).strip() for t in payload["hud_tags"] if str(t).strip()] if isinstance(payload.get("hud_tags"), list) else None
    return {"hubs": hubs, "hud_timeline": timeline, "zones": zones, "tripwires": tripwires, "hud_tags": tags}


def save_video_scenario(
    db: Any,
    filename: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Persist video-scoped zones, tripwires, hubs, and/or hud_timeline."""
    safe_name = safe_video_basename(filename)
    if not compute_transcode_root(safe_name):
        raise ValueError("Invalid video filename.")
    if db is None or not hasattr(db, "upsert_video_metadata"):
        raise RuntimeError("TrackerDB is unavailable.")
    existing = db.get_video_metadata(safe_name) or {}
    updates = _extract_scenario_updates(existing, payload)
    saved = db.upsert_video_metadata(safe_name, **updates)
    return _format_scenario_response(safe_name, saved)


def save_video_hubs(
    db: Any,
    filename: str,
    hubs_patch: dict[str, Any],
    *,
    hud_timeline: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update only HUB positions/styles/custom entries for a recorded video."""
    payload: dict[str, Any] = {"hubs": hubs_patch}
    if hud_timeline is not None:
        payload["hud_timeline"] = hud_timeline
    return save_video_scenario(db, filename, payload)
