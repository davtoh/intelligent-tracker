"""Shared severity, zone-normalization, dwell-window, and provenance helpers for EventFTSIndex."""

from datetime import datetime, timezone
from typing import Any

from intelligent_tracker.source_ref import build_source_ref

CANONICAL_SEVERITIES = ("info", "warning", "critical")


def normalize_zone_id(zone_id: Any) -> str:
    """Strip '<camera>:zone:' WorldGraph prefixes to a canonical unscoped zone name."""
    raw = str(zone_id or "").strip()
    if not raw:
        return ""
    if ":zone:" in raw:
        return raw.rsplit(":zone:", 1)[-1].strip()
    return raw


def resolve_event_severity(event: Any, default: str = "info") -> str:
    """Resolve canonical event severity ('info' | 'warning' | 'critical')."""
    meta = getattr(event, "metadata", None)
    raw = getattr(event, "severity", None)
    if not raw and isinstance(meta, dict):
        raw = meta.get("severity")
    text = str(raw or "").strip().lower()
    if text == "critical":
        return "critical"
    if text in ("warning", "warn"):
        return "warning"
    if text in ("info", "cleared"):
        return "info"
    fb = str(default or "info").strip().lower()
    return fb if fb in CANONICAL_SEVERITIES else "info"


def _append_severity_tag(tags: str, severity: str) -> str:
    """Ensure canonical severity appears in comma-separated tags without duplicates."""
    parts = [p.strip() for p in str(tags or "").split(",") if p.strip()]
    if severity and severity not in parts:
        parts.append(severity)
    return ",".join(parts)


def _format_dwell_window(entry_time: float | None, exit_time: float | None) -> str:
    """Format optional entry/exit epoch timestamps as a compact UTC window string."""
    if entry_time is None and exit_time is None:
        return ""

    def _fmt(ts: float) -> str:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%H:%M:%S")

    if entry_time is not None and exit_time is not None:
        return f" ({_fmt(entry_time)}-{_fmt(exit_time)} UTC)"
    if entry_time is not None:
        return f" (since {_fmt(entry_time)} UTC)"
    if exit_time is not None:
        return f" (until {_fmt(exit_time)} UTC)"
    return ""


def _attach_media_provenance(event: Any, doc: dict[str, Any]) -> None:
    """Attach video/media offset, run_id, and canonical SourceRef to a timeline doc."""
    raw_meta = getattr(event, "metadata", None)
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    raw_doc_meta = doc.get("metadata")
    doc_meta: dict[str, Any] = raw_doc_meta if isinstance(raw_doc_meta, dict) else {}
    vfile = str(getattr(event, "video_filename", None) or meta.get("video_filename") or "").strip()
    m_off = float(getattr(event, "media_offset_sec", None) or meta.get("media_offset_sec") or 0.0)
    run_id = str(getattr(event, "run_id", None) or meta.get("run_id") or "").strip()
    if run_id and isinstance(doc.get("metadata"), dict):
        doc["metadata"]["run_id"] = run_id
    doc["video_filename"] = vfile
    doc["media_offset_sec"] = m_off
    doc["run_id"] = run_id
    doc["source_ref"] = build_source_ref(
        camera_id=str(doc.get("camera_id") or ""),
        video_filename=vfile,
        run_id=run_id,
        media_offset_sec=m_off,
        ts=doc.get("timestamp"),
        track_id=doc_meta.get("track_id"),
        entity_id=doc.get("entity_id"),
        zone_id=str(doc.get("zone_id") or ""),
        bbox=doc_meta.get("bbox"),
        snapshot_path=str(
            getattr(event, "snapshot_path", None)
            or getattr(event, "crop_path", None)
            or meta.get("snapshot_path")
            or meta.get("crop_path")
            or ""
        ),
    )
