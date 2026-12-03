"""Shared SRT & WebVTT (.vtt) Transcript Exporter for Security Alerts and Entity Journeys."""

from collections.abc import Sequence
from typing import Any


def _format_timecode(seconds: float, *, vtt: bool = False) -> str:
    """Format non-negative seconds as ``HH:MM:SS,mmm`` (SRT) or ``HH:MM:SS.mmm`` (VTT)."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    sec = total_s % 60
    total_m = total_s // 60
    mins = total_m % 60
    hrs = total_m // 60
    sep = "." if vtt else ","
    return f"{hrs:02d}:{mins:02d}:{sec:02d}{sep}{ms:03d}"


def _clean_cue_text(text: str) -> str:
    """Sanitize cue line text to prevent blank-line cue splits or arrow collisions."""
    return " ".join(str(text or "").replace("-->", "->").split())


def _render_cues(cues: list[tuple[float, float, str]], fmt: str) -> str:
    """Render a list of ``(start_s, end_s, text)`` tuples into SRT or WebVTT string."""
    is_vtt = str(fmt or "srt").strip().lower() == "vtt"
    lines: list[str] = ["WEBVTT", ""] if is_vtt else []
    for idx, (start_s, end_s, body) in enumerate(cues, start=1):
        safe_start = max(0.0, float(start_s))
        safe_end = max(safe_start + 0.5, float(end_s))
        tc_line = f"{_format_timecode(safe_start, vtt=is_vtt)} --> {_format_timecode(safe_end, vtt=is_vtt)}"
        if not is_vtt:
            lines.append(str(idx))
        lines.append(tc_line)
        lines.append(body)
        lines.append("")
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def _event_start_offset(ev: dict[str, Any], base_ts: float) -> float:
    """Compute cue start time in seconds from media_offset_sec or relative wall-clock timestamp."""
    raw_meta = ev.get("metadata")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    has_video = bool(str(ev.get("video_filename") or meta.get("video_filename") or "").strip())
    raw_offset = ev.get("media_offset_sec") if ev.get("media_offset_sec") is not None else meta.get("media_offset_sec")
    if has_video and raw_offset is not None:
        return max(0.0, float(raw_offset))
    if raw_offset is not None and float(raw_offset) > 0.0:
        return float(raw_offset)
    ev_ts = float(ev.get("timestamp") or 0.0)
    return max(0.0, ev_ts - base_ts)


def format_events_transcript(
    events: Sequence[dict[str, Any]],
    fmt: str = "srt",
    *,
    default_duration: float = 3.0,
) -> str:
    """Format timeline/alert events into chronological SRT or WebVTT cues."""
    ordered = sorted(
        (dict(e) for e in events),
        key=lambda e: (float(e.get("timestamp") or 0.0), float(e.get("media_offset_sec") or 0.0)),
    )
    if not ordered:
        return "WEBVTT\n\n" if str(fmt or "srt").strip().lower() == "vtt" else ""
    base_ts = min(float(e.get("timestamp") or 0.0) for e in ordered)
    cues: list[tuple[float, float, str]] = []
    for ev in ordered:
        raw_meta = ev.get("metadata")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        start_s = _event_start_offset(ev, base_ts)
        dwell = float(meta.get("dwell_time") or 0.0)
        dur = max(1.0, min(30.0, dwell)) if dwell > 0.0 else float(default_duration)
        sev = str(ev.get("severity") or meta.get("severity") or "info").upper()
        ev_type = _clean_cue_text(str(ev.get("event_type") or "event"))
        who = _clean_cue_text(str(ev.get("entity_name") or (f"Entity #{ev['entity_id']}" if ev.get("entity_id") else "Unknown")))
        loc = _clean_cue_text(str(ev.get("zone_id") or ev.get("camera_id") or ""))
        header = f"[{sev}] {ev_type} - {who}" + (f" @ {loc}" if loc else "")
        summary = _clean_cue_text(str(ev.get("summary") or ev.get("title") or ""))
        body = f"{header}\n{summary}" if summary else header
        cues.append((start_s, start_s + dur, body))
    return _render_cues(cues, fmt)


def _hop_value(hop: dict[str, Any], primary: str, fallback: str, default: float = 0.0) -> float:
    """Read a numeric field from a hop dict supporting both canonical and legacy keys."""
    val = hop.get(primary)
    if val is None:
        val = hop.get(fallback)
    return float(val) if val is not None else default


def format_journey_transcript(
    journey: dict[str, Any],
    fmt: str = "srt",
    *,
    clip_windows: Sequence[tuple[float, float]] | None = None,
    default_duration: float = 3.0,
) -> str:
    """Format an entity journey (hops list) into SRT or WebVTT captions."""
    hops = list(journey.get("hops") or [])
    if not hops:
        return "WEBVTT\n\n" if str(fmt or "srt").strip().lower() == "vtt" else ""
    entity_label = _clean_cue_text(str(journey.get("entity_name") or f"Entity #{journey.get('entity_id', '')}"))
    base_ts = min(_hop_value(h, "start_time", "first_seen", 0.0) for h in hops)
    cues: list[tuple[float, float, str]] = []
    for idx, hop in enumerate(hops):
        dwell = _hop_value(hop, "duration_seconds", "dwell_sec", 0.0)
        if clip_windows is not None and idx < len(clip_windows):
            start_s, end_s = float(clip_windows[idx][0]), float(clip_windows[idx][1])
        else:
            raw_off = hop.get("media_start_sec") if hop.get("media_start_sec") is not None else hop.get("media_offset_sec")
            if raw_off is not None and float(raw_off) > 0.0:
                start_s = float(raw_off)
            else:
                start_s = max(0.0, _hop_value(hop, "start_time", "first_seen", 0.0) - base_ts)
            raw_end = hop.get("media_end_sec")
            if raw_end is not None and float(raw_end) > start_s:
                end_s = float(raw_end)
            else:
                end_s = start_s + (max(1.0, dwell) if dwell > 0.0 else float(default_duration))
        cam = _clean_cue_text(str(hop.get("camera_id") or hop.get("video_filename") or "source"))
        zone = "Free Space" if hop.get("is_free_space") else _clean_cue_text(str(hop.get("zone_id") or "Free Space"))
        count = int(_hop_value(hop, "sightings_count", "sighting_count", 1.0))
        events = [str(e) for e in (hop.get("event_types") or []) if e]
        ev_suffix = f" | Events: {', '.join(events)}" if events else ""
        header = f"Hop {idx + 1}: {entity_label} @ {cam} ({zone})"
        detail = f"Seen: {dwell:.1f}s | Sightings: {count}{ev_suffix}"
        cues.append((start_s, end_s, f"{header}\n{detail}"))
    return _render_cues(cues, fmt)
