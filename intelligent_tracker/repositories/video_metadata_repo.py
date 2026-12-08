"""SQLite Repository Mixin for Video-Scoped Metadata & Studio Scenarios.

Stores per-video HUD snapshots, sparse ``hud_timeline`` entries, custom HUD
tags, and video-scoped zones/tripwires keyed by canonical ``transcode_root``
so raw recordings and their ``_h264`` transcodes share one metadata record
without polluting live-camera ``scenarios.yaml`` (`OBS-110`, `OBS-148`,
`OBS-150`, `OBS-161`).
"""

import json
import sqlite3
import threading
import time
from typing import Any

from intelligent_tracker.repositories.video_schema import compute_transcode_root

_UPSERT_SQL = (
    "INSERT INTO video_metadata ("
    "transcode_root, hubs_json, hud_timeline_json, "
    "zones_json, tripwires_json, hud_tags_json, updated_at"
    ") VALUES (?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(transcode_root) DO UPDATE SET "
    "hubs_json = excluded.hubs_json, "
    "hud_timeline_json = excluded.hud_timeline_json, "
    "zones_json = excluded.zones_json, "
    "tripwires_json = excluded.tripwires_json, "
    "hud_tags_json = excluded.hud_tags_json, "
    "updated_at = excluded.updated_at"
)


def _loads_json(raw: Any, default: Any) -> Any:
    """Parse JSON safely, returning ``default`` on empty or malformed payloads."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


def _collect_hub_tags(hub_map: Any, seen: dict[str, str]) -> None:
    if not isinstance(hub_map, dict):
        return
    for hub_id, cfg in hub_map.items():
        if not isinstance(cfg, dict):
            continue
        for key in ("title", "label", "name"):
            val = str(cfg.get(key) or "").strip()
            if val and val.lower() not in seen:
                seen[val.lower()] = val
        for tag in cfg.get("tags") or []:
            clean = str(tag or "").strip()
            if clean and clean.lower() not in seen:
                seen[clean.lower()] = clean
        if hub_id and str(hub_id).startswith("custom_") and not cfg.get("title"):
            clean_id = str(hub_id).strip()
            if clean_id.lower() not in seen:
                seen[clean_id.lower()] = clean_id


def _merge_tags(
    explicit_tags: list[str] | None,
    hubs: dict[str, Any],
    hud_timeline: list[dict[str, Any]],
) -> list[str]:
    """Merge explicit tags with derived HUB titles/labels without duplicates."""
    seen: dict[str, str] = {}
    for raw in explicit_tags or []:
        clean = str(raw or "").strip()
        if clean and clean.lower() not in seen:
            seen[clean.lower()] = clean
    _collect_hub_tags(hubs, seen)
    for entry in hud_timeline or []:
        if isinstance(entry, dict):
            _collect_hub_tags(entry.get("hubs"), seen)
    return sorted(seen.values(), key=str.lower)


def _row_to_video_metadata(row: tuple[Any, ...]) -> dict[str, Any]:
    """Convert a ``video_metadata`` SQLite row into a clean dictionary."""
    return {
        "transcode_root": row[0],
        "hubs": _loads_json(row[1], {}),
        "hud_timeline": _loads_json(row[2], []),
        "zones": _loads_json(row[3], []),
        "tripwires": _loads_json(row[4], []),
        "hud_tags": _loads_json(row[5], []),
        "updated_at": float(row[6] or 0.0),
    }


def _merge_metadata_record(
    root: str,
    existing: dict[str, Any],
    *,
    hubs: dict[str, Any] | None,
    hud_timeline: list[dict[str, Any]] | None,
    zones: list[dict[str, Any]] | None,
    tripwires: list[dict[str, Any]] | None,
    hud_tags: list[str] | None,
) -> dict[str, Any]:
    next_hubs = hubs if hubs is not None else existing.get("hubs", {})
    next_timeline = hud_timeline if hud_timeline is not None else existing.get("hud_timeline", [])
    next_zones = zones if zones is not None else existing.get("zones", [])
    next_tripwires = tripwires if tripwires is not None else existing.get("tripwires", [])
    base_tags = hud_tags if hud_tags is not None else existing.get("hud_tags", [])
    return {
        "transcode_root": root,
        "hubs": next_hubs,
        "hud_timeline": next_timeline,
        "zones": next_zones,
        "tripwires": next_tripwires,
        "hud_tags": _merge_tags(base_tags, next_hubs, next_timeline),
        "updated_at": time.time(),
    }


class VideoMetadataMixin:
    """Mixin providing rollback-safe CRUD for ``video_metadata`` rows."""

    _lock: threading.RLock
    _conn: sqlite3.Connection | None

    def get_video_metadata(self, filename_or_root: str) -> dict[str, Any] | None:
        """Fetch video-scoped metadata by filename or canonical ``transcode_root``."""
        root = compute_transcode_root(filename_or_root)
        if not root or self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT transcode_root, hubs_json, hud_timeline_json, "
                "zones_json, tripwires_json, hud_tags_json, updated_at "
                "FROM video_metadata WHERE transcode_root = ?",
                (root,),
            ).fetchone()
            return _row_to_video_metadata(row) if row else None

    def upsert_video_metadata(
        self,
        filename_or_root: str,
        *,
        hubs: dict[str, Any] | None = None,
        hud_timeline: list[dict[str, Any]] | None = None,
        zones: list[dict[str, Any]] | None = None,
        tripwires: list[dict[str, Any]] | None = None,
        hud_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Insert or merge-update ``video_metadata`` for ``filename_or_root``."""
        root = compute_transcode_root(filename_or_root)
        if not root:
            raise ValueError("Invalid video filename or transcode_root.")
        if self._conn is None:
            raise RuntimeError("Database connection is closed.")
        with self._lock:
            merged = _merge_metadata_record(
                root, self.get_video_metadata(root) or {},
                hubs=hubs, hud_timeline=hud_timeline,
                zones=zones, tripwires=tripwires, hud_tags=hud_tags,
            )
            try:
                self._conn.execute(
                    _UPSERT_SQL,
                    (
                        root,
                        json.dumps(merged["hubs"]),
                        json.dumps(merged["hud_timeline"]),
                        json.dumps(merged["zones"]),
                        json.dumps(merged["tripwires"]),
                        json.dumps(merged["hud_tags"]),
                        merged["updated_at"],
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return merged

    def list_video_metadata(self) -> dict[str, dict[str, Any]]:
        """Return all ``video_metadata`` rows keyed by ``transcode_root``."""
        if self._conn is None:
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT transcode_root, hubs_json, hud_timeline_json, "
                "zones_json, tripwires_json, hud_tags_json, updated_at "
                "FROM video_metadata ORDER BY updated_at DESC"
            ).fetchall()
            return {r[0]: _row_to_video_metadata(r) for r in rows}

    def delete_video_metadata(self, filename_or_root: str) -> bool:
        """Delete ``video_metadata`` row for ``filename_or_root``."""
        root = compute_transcode_root(filename_or_root)
        if not root or self._conn is None:
            return False
        with self._lock:
            try:
                cur = self._conn.execute(
                    "DELETE FROM video_metadata WHERE transcode_root = ?",
                    (root,),
                )
                self._conn.commit()
                return cur.rowcount > 0
            except Exception:
                self._conn.rollback()
                raise
