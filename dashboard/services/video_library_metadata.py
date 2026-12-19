"""Video Library Metadata Enrichment Service (OBS-128).

Derives canonical ``transcode_root``, ``camera_id``, ``source_type``
(``live_capture`` vs ``uploaded``), and ``has_analytics`` / ``run_count``
metadata for ``GET /api/videos`` using a single ``video_runs`` lookup.
"""

import os
import re
import threading
from typing import Any

from dashboard.services.video_hud_timeline import extract_hud_search_fields
from intelligent_tracker.repositories.video_schema import compute_transcode_root

_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_PROBE_CACHE_MAX = 512


def probe_video_cached(path: str) -> dict[str, Any]:
    """Cache VideoTranscodeService.probe_video results by (abspath, mtime_ns, size)."""
    from dashboard.services.video_transcoder import VideoTranscodeService

    abspath = os.path.abspath(path)
    try:
        st = os.stat(abspath)
        key = (abspath, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return VideoTranscodeService.probe_video(path)
    with _PROBE_CACHE_LOCK:
        cached = _PROBE_CACHE.get(key)
        if cached is not None:
            return dict(cached)
    probe = VideoTranscodeService.probe_video(path)
    with _PROBE_CACHE_LOCK:
        if len(_PROBE_CACHE) >= _PROBE_CACHE_MAX:
            _PROBE_CACHE.pop(next(iter(_PROBE_CACHE)), None)
        _PROBE_CACHE[key] = dict(probe)
    return dict(probe)


def clear_probe_video_cache() -> None:
    """Clear the cached video probe metadata dictionary."""
    with _PROBE_CACHE_LOCK:
        _PROBE_CACHE.clear()

_RECORDING_CAMERA_RE = re.compile(
    r"^(.+?)_(\d{8})_(\d{6})(?:_[0-9a-fA-F]+)?(?:_h264)?\.[^.]+$"
)


def parse_camera_id_from_filename(filename: str) -> str | None:
    """Extract camera ID prefix from ``<cam>_YYYYMMDD_HHMMSS_<hex>.mp4`` names."""
    base = os.path.basename(str(filename or "").strip())
    if not base:
        return None
    match = _RECORDING_CAMERA_RE.match(base)
    if not match:
        return None
    cam_id = match.group(1).strip("_")
    return cam_id or None


def _extract_run_camera_id(run: dict[str, Any]) -> str | None:
    """Extract optional ``camera_id`` from a ``video_runs`` report or config."""
    raw_report = run.get("report")
    raw_config = run.get("config")
    report: dict[str, Any] = raw_report if isinstance(raw_report, dict) else {}
    config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
    raw = report.get("camera_id") or config.get("camera_id")
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


def _merge_run_into_bucket(bucket: dict[str, Any], run: dict[str, Any]) -> None:
    """Aggregate a single ``video_runs`` row into a root metadata bucket."""
    bucket["has_analytics"] = True
    bucket["run_count"] += 1
    is_live = run.get("run_type") == "live_capture"
    if is_live:
        bucket["is_live_capture"] = True
    cam_id = _extract_run_camera_id(run)
    if cam_id and (is_live or not bucket.get("camera_id")):
        bucket["camera_id"] = cam_id
    started = run.get("started_at")
    if is_live and started is not None and bucket.get("started_at") is None:
        bucket["started_at"] = float(started)


def build_video_run_index(db: Any) -> dict[str, dict[str, Any]]:
    """Index ``video_runs`` rows by ``transcode_root`` in a single query."""
    if db is None or not hasattr(db, "list_video_runs"):
        return {}
    runs = db.list_video_runs(include_detections=False) or []
    index: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        roots = {
            compute_transcode_root(str(name))
            for name in (run.get("video_filename"), run.get("base_filename"))
            if name
        }
        for root in roots:
            if not root:
                continue
            bucket = index.setdefault(
                root,
                {
                    "has_analytics": False,
                    "run_count": 0,
                    "is_live_capture": False,
                    "camera_id": None,
                    "started_at": None,
                },
            )
            _merge_run_into_bucket(bucket, run)
    return index


def build_video_metadata_index(db: Any) -> dict[str, dict[str, Any]]:
    """Index ``video_metadata`` search fields by ``transcode_root`` in one query."""
    if db is None or not hasattr(db, "list_video_metadata"):
        return {}
    rows = db.list_video_metadata() or {}
    out: dict[str, dict[str, Any]] = {}
    for root, rec in rows.items():
        if not root or not isinstance(rec, dict):
            continue
        timeline = rec.get("hud_timeline")
        existing_tags = rec.get("hud_tags")
        if existing_tags and not timeline and not rec.get("hubs"):
            fields = {"hud_titles": [], "hud_labels": [], "hud_tags": list(existing_tags)}
        else:
            fields = extract_hud_search_fields(rec.get("hubs"), timeline, existing_tags)
        out[root] = {
            **fields,
            "has_video_metadata": True,
        }
    return out


def enrich_video_entry(
    entry: dict[str, Any],
    run_index: dict[str, dict[str, Any]],
    metadata_index: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attach library grouping/filter and HUD search metadata to a video entry."""
    filename = str(entry.get("filename") or "")
    transcode_root = compute_transcode_root(filename)
    run_meta = run_index.get(transcode_root, {})
    hud_meta = (metadata_index or {}).get(transcode_root, {})
    parsed_cam = parse_camera_id_from_filename(filename)
    camera_id = entry.get("camera_id") or run_meta.get("camera_id") or parsed_cam
    recorded_at = entry.get("recorded_at")
    if recorded_at is None and run_meta.get("started_at") is not None:
        recorded_at = run_meta["started_at"]
    is_live = bool(
        entry.get("is_recording")
        or run_meta.get("is_live_capture")
        or (parsed_cam is not None and recorded_at is not None)
    )
    return {
        **entry,
        "recorded_at": recorded_at,
        "camera_id": camera_id,
        "source_type": "live_capture" if is_live else "uploaded",
        "transcode_root": transcode_root,
        "has_analytics": bool(run_meta.get("has_analytics", False)),
        "run_count": int(run_meta.get("run_count", 0)),
        "hud_titles": list(hud_meta.get("hud_titles") or []),
        "hud_labels": list(hud_meta.get("hud_labels") or []),
        "hud_tags": list(hud_meta.get("hud_tags") or []),
        "has_video_metadata": bool(hud_meta.get("has_video_metadata", False)),
    }
