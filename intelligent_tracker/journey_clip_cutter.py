#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Padded source-video clip extraction and synced subtitle sidecars for journeys."""

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

import cv2
import numpy as np

from intelligent_tracker.journey_models import EntityJourney, JourneyHop
from intelligent_tracker.repositories.video_schema import expand_video_aliases
from intelligent_tracker.transcript_exporter import format_journey_transcript

logger = logging.getLogger("intelligent_tracker.journey")


def _find_video_in_dir(filename: str, videos_dir: str) -> str | None:
    """Resolve a video filename or _h264 alias safely inside ``videos_dir``."""
    raw = str(filename or "").strip()
    if not raw or not videos_dir:
        return None
    base_dir = Path(videos_dir).resolve()
    candidates = expand_video_aliases(os.path.basename(raw))
    for cand in candidates:
        target = (base_dir / cand).resolve()
        if str(target).startswith(str(base_dir)) and target.is_file():
            return str(target)
    return None


def _match_video_run_fallback(hop: JourneyHop, videos_dir: str, db: Any) -> tuple[str | None, float]:
    """Find a matching recording/batch run in ``video_runs`` overlapping ``hop``."""
    if db is None or not hasattr(db, "list_video_runs"):
        return None, 0.0
    try:
        runs = db.list_video_runs(include_detections=False)
    except Exception:
        return None, 0.0
    cam_lower = str(hop.camera_id or "").strip().lower()
    for run in runs:
        vname = str(run.get("video_filename") or "").strip()
        resolved = _find_video_in_dir(vname, videos_dir)
        if not resolved:
            continue
        run_ts = float(run.get("timestamp") or 0.0)
        cfg_raw = run.get("config_json") or ""
        cfg_cam = ""
        if isinstance(cfg_raw, str) and cfg_raw.strip():
            try:
                cfg_cam = str(json.loads(cfg_raw).get("camera_id") or "").strip().lower()
            except Exception:
                cfg_cam = ""
        cam_ok = (not cam_lower) or (not cfg_cam) or (cfg_cam == cam_lower) or (cam_lower in vname.lower())
        if cam_ok and run_ts > 0.0 and (run_ts - 60.0) <= hop.start_time <= (run_ts + 7200.0):
            return resolved, max(0.0, hop.start_time - run_ts)
    return None, 0.0


def resolve_hop_source_video(
    hop: JourneyHop,
    videos_dir: str,
    db: Any = None,
) -> tuple[str | None, float, float]:
    """Resolve ``(source_path, start_sec, end_sec)`` for a JourneyHop."""
    source_path = _find_video_in_dir(hop.video_filename, videos_dir)
    fallback_offset = 0.0
    if not source_path:
        source_path, fallback_offset = _match_video_run_fallback(hop, videos_dir, db)
    if not source_path:
        return None, 0.0, 0.0
    if hop.media_start_sec is not None:
        start_sec = max(0.0, float(hop.media_start_sec))
    elif hop.media_offset_sec > 0.0:
        start_sec = float(hop.media_offset_sec)
    else:
        start_sec = fallback_offset
    if hop.media_end_sec is not None and float(hop.media_end_sec) > start_sec:
        end_sec = float(hop.media_end_sec)
    else:
        end_sec = start_sec + max(1.0, float(hop.duration_seconds or 1.0))
    return source_path, start_sec, end_sec


def _read_frames_cv2(
    video_path: str,
    start_sec: float,
    end_sec: float,
    resolution: tuple[int, int],
    max_frames: int,
) -> list[np.ndarray]:
    """Read and resize a frame range from ``video_path`` via OpenCV."""
    cap = cv2.VideoCapture(video_path)
    frames: list[np.ndarray] = []
    try:
        if not cap.isOpened():
            return []
        src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0.0 or src_fps > 240.0:
            src_fps = 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        start_idx = max(0, int(round(start_sec * src_fps)))
        if total > 0 and start_idx >= total:
            start_idx = max(0, total - 1)
        end_idx = max(start_idx + 1, int(round(end_sec * src_fps)))
        if total > 0:
            end_idx = min(total, end_idx)
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_idx)
        target_count = min(max_frames, max(1, end_idx - start_idx))
        for _ in range(target_count):
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            frames.append(cv2.resize(frame, resolution))
    finally:
        cap.release()
    return frames


def _cut_with_ffmpeg(
    source_path: str,
    win_start: float,
    win_dur: float,
    resolution: tuple[int, int],
    max_frames: int,
) -> list[np.ndarray]:
    """Cut a padded clip via ffmpeg into a temp file and decode frames."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return []
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp_path = tmp.name
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{win_start:.3f}", "-i", source_path,
            "-t", f"{win_dur:.3f}", "-an", "-c:v", "libx264", "-preset", "ultrafast",
            tmp_path,
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=15, check=False)
        if res.returncode != 0 or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            return []
        return _read_frames_cv2(tmp_path, 0.0, win_dur + 1.0, resolution, max_frames)
    except Exception as exc:
        logger.debug("ffmpeg padded cut fallback to OpenCV: %s", exc)
        return []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def cut_padded_hop_frames(
    source_path: str,
    start_sec: float,
    end_sec: float,
    *,
    pad_sec: float = 2.0,
    resolution: tuple[int, int] = (640, 480),
    max_frames: int = 250,
) -> list[np.ndarray]:
    """Extract padded ``[max(0, start - pad), end + pad]`` frames via ffmpeg or OpenCV."""
    win_start = max(0.0, float(start_sec) - max(0.0, float(pad_sec)))
    win_end = max(win_start + 0.5, float(end_sec) + max(0.0, float(pad_sec)))
    frames = _cut_with_ffmpeg(source_path, win_start, win_end - win_start, resolution, max_frames)
    if frames:
        return frames
    return _read_frames_cv2(source_path, win_start, win_end, resolution, max_frames)


def write_subtitle_sidecars(
    journey: EntityJourney,
    base_output_path: str,
    clip_windows: list[tuple[float, float]],
) -> tuple[str, str]:
    """Write synced ``.vtt`` and ``.srt`` subtitle sidecars alongside the exported MP4."""
    stem = str(Path(base_output_path).with_suffix(""))
    vtt_path = f"{stem}.vtt"
    srt_path = f"{stem}.srt"
    payload = journey.to_dict()
    vtt_text = format_journey_transcript(payload, fmt="vtt", clip_windows=clip_windows)
    srt_text = format_journey_transcript(payload, fmt="srt", clip_windows=clip_windows)
    Path(vtt_path).write_bytes(vtt_text.encode("utf-8"))
    Path(srt_path).write_bytes(srt_text.encode("utf-8"))
    return vtt_path, srt_path
