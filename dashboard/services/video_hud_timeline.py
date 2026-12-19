"""Sparse HUD timeline snapshotting and searchable HUD field extraction.

Records initial ``overlays.hubs`` state and sparse ``{time, hubs}`` timeline
entries during ``live_capture`` recordings whenever HUB positions, visibility,
titles, or styles change mid-recording, and persists them into SQLite
``video_metadata`` keyed by ``transcode_root`` (`OBS-148`, `OBS-150`).
"""

import copy
import json
import logging
from typing import Any, Callable

logger = logging.getLogger("intelligent_tracker.video_hud_timeline")

_MAX_TIMELINE_ENTRIES = 500


def normalize_hubs_snapshot(raw_hubs: Any) -> dict[str, dict[str, Any]]:
    """Return a JSON-safe deep copy of a camera's ``overlays.hubs`` mapping."""
    if not isinstance(raw_hubs, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for hub_id, cfg in raw_hubs.items():
        if not isinstance(hub_id, str) or not isinstance(cfg, dict):
            continue
        out[hub_id] = copy.deepcopy(cfg)
    return out


def _canonical_hubs_fingerprint(hubs: dict[str, dict[str, Any]]) -> str:
    """Stable serialized key used to detect real mid-recording HUB changes."""
    return json.dumps(hubs, sort_keys=True, separators=(",", ":"))


def _add_unique(bucket: dict[str, str], val: Any) -> None:
    clean = str(val or "").strip()
    if clean and clean.lower() not in bucket:
        bucket[clean.lower()] = clean


def _scan_hubs_into_buckets(
    hub_map: Any,
    titles: dict[str, str],
    labels: dict[str, str],
    tags: dict[str, str],
) -> None:
    if not isinstance(hub_map, dict):
        return
    for hub_id, cfg in hub_map.items():
        if not isinstance(cfg, dict):
            continue
        disp = str(cfg.get("display_type") or "").strip().lower()
        lbl = str(cfg.get("label") or "").strip()
        _add_unique(titles, cfg.get("title"))
        _add_unique(labels, cfg.get("name"))
        if disp == "title" and lbl:
            _add_unique(titles, lbl)
        elif disp == "tag" and lbl:
            _add_unique(tags, lbl)
        elif lbl:
            _add_unique(labels, lbl)
        if isinstance(cfg.get("tags"), list):
            for item in cfg["tags"]:
                _add_unique(tags, item)
        if cfg.get("title"):
            _add_unique(tags, cfg.get("title"))
        if lbl and (str(hub_id).startswith("custom_") or disp == "tag"):
            _add_unique(tags, lbl)
        if str(hub_id).startswith("custom_") and not cfg.get("title") and not lbl:
            _add_unique(labels, hub_id)
            _add_unique(tags, hub_id)


def extract_hud_search_fields(
    hubs: dict[str, Any] | None,
    hud_timeline: list[dict[str, Any]] | None = None,
    explicit_tags: list[str] | None = None,
) -> dict[str, list[str]]:
    """Extract deduplicated ``hud_titles``, ``hud_labels``, and ``hud_tags``."""
    titles: dict[str, str] = {}
    labels: dict[str, str] = {}
    tags: dict[str, str] = {}
    _scan_hubs_into_buckets(hubs, titles, labels, tags)
    for entry in hud_timeline or []:
        if isinstance(entry, dict):
            _scan_hubs_into_buckets(entry.get("hubs"), titles, labels, tags)
    for raw_tag in explicit_tags or []:
        _add_unique(tags, raw_tag)
    return {
        "hud_titles": sorted(titles.values(), key=str.lower),
        "hud_labels": sorted(labels.values(), key=str.lower),
        "hud_tags": sorted(tags.values(), key=str.lower),
    }


def _read_hubs_from_getter(overlays_getter: Callable[[], Any] | None) -> dict[str, dict[str, Any]]:
    """Safely read ``hubs`` dict from an ``overlays_getter`` callback."""
    if not callable(overlays_getter):
        return {}
    try:
        overlays = overlays_getter()
    except Exception:
        return {}
    if not isinstance(overlays, dict):
        return {}
    return normalize_hubs_snapshot(overlays.get("hubs"))


def _resolve_version_getter(
    overlays_getter: Callable[[], Any] | None,
    overlays_version_getter: Callable[[], Any] | None,
) -> Callable[[], Any] | None:
    """Resolve an O(1) overlays version counter getter when available."""
    if callable(overlays_version_getter):
        return overlays_version_getter
    owner = getattr(overlays_getter, "__self__", None)
    candidate = getattr(owner, "get_overlays_version", None)
    if callable(candidate):
        return candidate
    if owner is not None and hasattr(owner, "_overlays_version"):
        return lambda: getattr(owner, "_overlays_version", None)
    return None


def _safe_read_version(version_getter: Callable[[], Any] | None) -> int | None:
    if not callable(version_getter):
        return None
    try:
        val = version_getter()
        return int(val) if isinstance(val, int) and not isinstance(val, bool) else None
    except Exception:
        return None


def create_hud_timeline_state(
    overlays_getter: Callable[[], Any] | None = None,
    *,
    overlays_version_getter: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Initialize sparse HUD timeline capture state for a new recording."""
    ver_getter = _resolve_version_getter(overlays_getter, overlays_version_getter)
    initial_version = _safe_read_version(ver_getter)
    initial_hubs = _read_hubs_from_getter(overlays_getter)
    entries: list[dict[str, Any]] = []
    last_fp = ""
    if initial_hubs:
        last_fp = _canonical_hubs_fingerprint(initial_hubs)
        entries.append({"time": 0.0, "hubs": copy.deepcopy(initial_hubs)})
    return {
        "overlays_getter": overlays_getter,
        "overlays_version_getter": ver_getter,
        "last_version": initial_version,
        "initial_hubs": initial_hubs,
        "hud_timeline": entries,
        "last_fp": last_fp,
    }


def sample_hud_timeline_tick(
    hud_state: dict[str, Any] | None,
    rel_time: float,
) -> bool:
    """Append a sparse ``{time, hubs}`` entry only when HUB state changed."""
    if not isinstance(hud_state, dict):
        return False
    timeline = hud_state.get("hud_timeline")
    if not isinstance(timeline, list) or len(timeline) >= _MAX_TIMELINE_ENTRIES:
        return False
    cur_ver = _safe_read_version(hud_state.get("overlays_version_getter"))
    if cur_ver is not None and cur_ver == hud_state.get("last_version"):
        return False
    hud_state["last_version"] = cur_ver
    hubs = _read_hubs_from_getter(hud_state.get("overlays_getter"))
    if not hubs:
        return False
    fp = _canonical_hubs_fingerprint(hubs)
    if fp == hud_state.get("last_fp"):
        return False
    hud_state["last_fp"] = fp
    if not hud_state.get("initial_hubs"):
        hud_state["initial_hubs"] = copy.deepcopy(hubs)
    timeline.append({"time": round(max(0.0, float(rel_time)), 3), "hubs": hubs})
    return True


def persist_recording_video_metadata(
    db: Any,
    meta: dict[str, Any],
    stats: dict[str, Any],
) -> dict[str, Any] | None:
    """Persist initial hubs, sparse ``hud_timeline``, and zones into ``video_metadata``."""
    filename = str((meta or {}).get("filename") or "").strip()
    if db is None or not filename or not hasattr(db, "upsert_video_metadata"):
        return None
    hud_state = (stats or {}).get("_hud_timeline_state") or {}
    timeline = list(hud_state.get("hud_timeline") or [])
    hubs = normalize_hubs_snapshot(
        (timeline[-1].get("hubs") if timeline else None)
        or hud_state.get("initial_hubs")
        or {}
    )
    zones = list((stats or {}).get("zones") or [])
    tripwires = list((stats or {}).get("tripwires") or [])
    if not hubs and not timeline and not zones and not tripwires:
        return None
    search_fields = extract_hud_search_fields(hubs, timeline)
    try:
        return db.upsert_video_metadata(
            filename,
            hubs=hubs,
            hud_timeline=timeline,
            zones=zones,
            tripwires=tripwires,
            hud_tags=search_fields["hud_tags"],
        )
    except Exception as exc:
        logger.warning("Failed to persist video_metadata for '%s': %s", filename, exc)
        return None
