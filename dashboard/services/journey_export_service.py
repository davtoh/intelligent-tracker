"""Journey search, padded MP4 export, and transcript export orchestration service."""

import csv
import io
import json
import os
import re
from typing import Any

from dashboard.schemas_journey import JourneyExportV2Request
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.journey import JourneyVideoExporter, TrajectoryJourneySearcher
from intelligent_tracker.transcript_exporter import format_journey_transcript


def _safe_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "entity").strip().lower()).strip("_")
    return cleaned or "entity"


def search_journey_payload(
    db: TrackerDB,
    *,
    entity_id: int | None = None,
    entity_name: str | None = None,
    track_id: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    camera_id: str | None = None,
    zone_id: str | None = None,
    zones_events_only: bool = False,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """Run TrajectoryJourneySearcher with filters & pagination and return JSON dict."""
    searcher = TrajectoryJourneySearcher(db)
    journey = searcher.search_journey(
        entity_id=entity_id,
        entity_name=entity_name,
        track_id=track_id,
        start_time=start_time,
        end_time=end_time,
        camera_id=camera_id,
        zone_id=zone_id,
        zones_events_only=zones_events_only,
        page=page,
        page_size=page_size,
    )
    return journey.to_dict()


def export_journey_video_payload(
    db: TrackerDB,
    req: JourneyExportV2Request,
    videos_dir: str,
) -> dict[str, Any]:
    """Generate a padded journey MP4 with synced .vtt/.srt sidecars and return metadata."""
    searcher = TrajectoryJourneySearcher(db)
    journey = searcher.search_journey(
        entity_id=req.entity_id,
        entity_name=req.entity_name,
        track_id=req.track_id,
        start_time=req.start_time,
        end_time=req.end_time,
        camera_id=req.camera_id,
        zone_id=req.zone_id,
        zones_events_only=req.zones_events_only,
        page=1,
        page_size=200,
    )
    if journey.total_hops == 0:
        raise LookupError("No sightings found to generate journey video")
    exporter = JourneyVideoExporter(output_dir=videos_dir, videos_dir=videos_dir, db=db)
    exported_file = exporter.export_journey_video(journey, pad_sec=req.pad_sec)
    meta = exporter.last_export_meta
    video_file = os.path.basename(exported_file)
    vtt_file = os.path.basename(meta.get("subtitle_vtt_path") or "")
    srt_file = os.path.basename(meta.get("subtitle_srt_path") or "")
    return {
        "status": "success",
        "journey": journey.to_dict(),
        "video_file": video_file,
        "video_url": f"/videos/{video_file}",
        "subtitle_vtt_file": vtt_file,
        "subtitle_vtt_url": f"/videos/{vtt_file}" if vtt_file else "",
        "subtitle_srt_file": srt_file,
        "subtitle_srt_url": f"/videos/{srt_file}" if srt_file else "",
        "source_cuts_used": int(meta.get("source_cuts_used") or 0),
    }


def _format_journey_csv(payload: dict[str, Any]) -> str:
    """Serialize journey hops to CSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "hop_index", "camera_id", "camera_name", "zone_id", "is_free_space",
        "start_time", "end_time", "duration_seconds", "sightings_count",
        "alert_count", "max_severity", "event_types", "video_filename",
        "media_start_sec", "media_end_sec",
    ])
    for hop in payload.get("hops") or []:
        writer.writerow([
            hop.get("hop_index"),
            hop.get("camera_id") or "",
            hop.get("camera_name") or "",
            hop.get("zone_id") or ("Free Space" if hop.get("is_free_space") else ""),
            bool(hop.get("is_free_space")),
            hop.get("start_time"),
            hop.get("end_time"),
            hop.get("duration_seconds"),
            hop.get("sightings_count"),
            hop.get("alert_count", 0),
            hop.get("max_severity") or "",
            ";".join(hop.get("event_types") or []),
            hop.get("video_filename") or "",
            hop.get("media_start_sec") if hop.get("media_start_sec") is not None else "",
            hop.get("media_end_sec") if hop.get("media_end_sec") is not None else "",
        ])
    return buf.getvalue()


def export_journey_transcript_response(
    db: TrackerDB,
    *,
    fmt: str = "vtt",
    entity_id: int | None = None,
    entity_name: str | None = None,
    track_id: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    camera_id: str | None = None,
    zone_id: str | None = None,
    zones_events_only: bool = False,
) -> tuple[str, str, str]:
    """Export an entity journey as SRT, WebVTT, JSON, or CSV."""
    norm_fmt = str(fmt or "vtt").strip().lower()
    if norm_fmt not in ("srt", "vtt", "json", "csv"):
        raise ValueError(f"Unsupported transcript format: {fmt}")
    payload = search_journey_payload(
        db,
        entity_id=entity_id,
        entity_name=entity_name,
        track_id=track_id,
        start_time=start_time,
        end_time=end_time,
        camera_id=camera_id,
        zone_id=zone_id,
        zones_events_only=zones_events_only,
        page=1,
        page_size=200,
    )
    slug = _safe_slug(payload.get("entity_name") or f"entity_{entity_id or track_id or 'journey'}")
    if norm_fmt == "vtt":
        return format_journey_transcript(payload, fmt="vtt"), "text/vtt; charset=utf-8", f"{slug}_journey.vtt"
    if norm_fmt == "srt":
        return format_journey_transcript(payload, fmt="srt"), "application/x-subrip; charset=utf-8", f"{slug}_journey.srt"
    if norm_fmt == "json":
        return json.dumps(payload, indent=2), "application/json; charset=utf-8", f"{slug}_journey.json"
    return _format_journey_csv(payload), "text/csv; charset=utf-8", f"{slug}_journey.csv"
