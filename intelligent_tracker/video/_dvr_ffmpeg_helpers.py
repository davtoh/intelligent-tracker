"""Pure FFmpeg CMAF/fMP4 HLS playlist, frame normalization, and remux helpers (ADR-24)."""

import logging
import math
import os
from pathlib import Path
import re
import subprocess
import threading
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def resolve_recording_fps(video_source: Any, fallback_fps: float = 20.0) -> float:
    """Prefer valid measured_fps when > 1.0, else source_fps, else fps, else fallback."""
    for attr in ("measured_fps", "source_fps", "fps"):
        val = getattr(video_source, attr, None)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 1.0:
            return float(val)
    return max(1.0, float(fallback_fps))


def compute_cfr_repeat_count(
    *,
    fps: float,
    frames_written: int,
    first_frame_mono: float,
    now_mono: float,
    max_frames: int | None = None,
) -> int:
    """Compute CFR frame write count to keep 1x playback duration aligned to monotonic wall clock."""
    safe_fps = max(1.0, float(fps))
    if frames_written <= 0:
        repeat = 1
    else:
        elapsed = max(0.0, float(now_mono) - float(first_frame_mono))
        expected_total = int(math.floor(elapsed * safe_fps)) + 1
        deficit = expected_total - int(frames_written)
        max_dup = max(2, int(round(safe_fps * 2.0)))
        repeat = min(max(1, deficit), max_dup)
    if max_frames is not None:
        remaining = max(0, int(max_frames) - int(frames_written))
        return min(repeat, max(1, remaining)) if remaining > 0 else 0
    return repeat


def write_cfr_raw_frames(
    proc: Any, raw_bytes: bytes, repeat: int, io_lock: threading.Lock,
) -> tuple[bool, int]:
    """Write normalized raw BGR bytes to FFmpeg stdin outside RollingDvrWriter._lock."""
    written = 0
    with io_lock:
        stdin = proc.stdin if proc is not None else None
        if stdin is None:
            return False, 0
        try:
            for _ in range(repeat):
                stdin.write(raw_bytes)
                written += 1
        except (BrokenPipeError, OSError, ValueError, RuntimeError):
            return False, written
    return True, written


def write_cfr_fallback_frames(
    fallback: Any, frame: np.ndarray, repeat: int, io_lock: threading.Lock,
) -> bool:
    """Write CFR-paced frames to PipelineVideoWriter fallback outside RollingDvrWriter._lock."""
    ok = False
    with io_lock:
        for _ in range(repeat):
            if not fallback.is_open:
                break
            ok = fallback.write(frame) or ok
    return ok


def _reap_deferred_paths(deferred_reap: list[Path]) -> list[Path]:
    """Retry unlinking deferred segment paths, returning those still locked."""
    remaining: list[Path] = []
    for path in deferred_reap:
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            remaining.append(path)
        except OSError:
            pass
    return remaining


def _evict_oldest_segments(
    dvr_dir: Path,
    seg_files: list[Path],
    total_sz: int,
    max_bytes: int,
    evicted_out: set[str],
    segment_seconds: int,
    disk_playlist: str,
    endlist: bool,
) -> tuple[int, str, list[str], str, list[Path]]:
    """Evict oldest seg_*.m4s files until total_sz <= max_bytes with a single playlist write."""
    pub_m3u8 = dvr_dir / "index.m3u8"
    playlist_text, segments, to_unlink, locked = "", [], [], []
    while total_sz > max_bytes and len(seg_files) > 1:
        oldest = seg_files.pop(0)
        sz = oldest.stat().st_size if oldest.exists() else 0
        evicted_out.add(oldest.name)
        to_unlink.append(oldest)
        total_sz = max(0, total_sz - sz)
    if to_unlink:
        text, segs = build_playlist_from_disk(dvr_dir, evicted_out, segment_seconds, endlist)
        if text:
            playlist_text, segments = text, segs
            disk_playlist = write_playlist_atomic(pub_m3u8, text, disk_playlist)
        for oldest in to_unlink:
            try:
                oldest.unlink(missing_ok=True)
            except PermissionError:
                locked.append(oldest)
            except OSError:
                pass
    return total_sz, playlist_text, segments, disk_playlist, locked


def sync_dvr_ring_disk(
    *,
    dvr_dir: Path,
    max_storage_mb: float,
    segment_seconds: int,
    evicted: set[str],
    deferred_reap: list[Path],
    last_disk_playlist: str,
    endlist: bool = False,
) -> dict[str, Any]:
    """Enforce DVR byte cap and rewrite index.m3u8 entirely outside RollingDvrWriter._lock."""
    remaining_reap = _reap_deferred_paths(deferred_reap)
    max_bytes = max(1, int(float(max_storage_mb) * 1024 * 1024))
    init_path = dvr_dir / "init.mp4"
    init_sz = init_path.stat().st_size if init_path.exists() else 0
    evicted_out = set(evicted)
    all_segs = sorted(dvr_dir.glob("seg_*.m4s"))
    seg_files = [p for p in all_segs if p.name not in evicted_out]
    total_sz = init_sz + sum(p.stat().st_size for p in seg_files if p.exists())
    total_sz, playlist_text, segments, disk_playlist, locked = _evict_oldest_segments(
        dvr_dir, seg_files, total_sz, max_bytes, evicted_out, segment_seconds, last_disk_playlist, endlist,
    )
    remaining_reap.extend(locked)
    if evicted_out:
        present_names = {p.name for p in dvr_dir.glob("seg_*.m4s")}
        evicted_out &= present_names
    text, segs = build_playlist_from_disk(dvr_dir, evicted_out, segment_seconds, endlist)
    if text:
        playlist_text, segments = text, segs
        disk_playlist = write_playlist_atomic(dvr_dir / "index.m3u8", text, disk_playlist)
    return {
        "deferred_reap": remaining_reap,
        "evicted": evicted_out,
        "ring_bytes": total_sz,
        "playlist_text": playlist_text,
        "segments": segments,
        "last_disk_playlist": disk_playlist,
    }


def normalize_bgr_frame(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """Ensure frame is contiguous uint8 BGR matching target (width, height)."""
    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 4:
        frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
    if frame.shape[1] != width or frame.shape[0] != height:
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
    if frame.dtype != np.uint8:
        frame = np.clip(frame, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(frame)


def build_ffmpeg_hls_cmd(ffmpeg_bin: str, cfg: Any) -> list[str]:
    """Construct FFmpeg rawvideo -> CMAF/fMP4 HLS ring command (run with cwd=cfg.dvr_dir)."""
    width, height = int(cfg.resolution[0]), int(cfg.resolution[1])
    fps = max(1.0, float(cfg.fps))
    seg_s = max(1, int(cfg.segment_seconds))
    gop = max(1, int(round(fps * seg_s)))
    return [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}", "-r", f"{fps:.3f}", "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-f", "hls", "-hls_time", str(seg_s), "-hls_list_size", "0",
        "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
        "-hls_flags", "independent_segments+temp_file",
        "-hls_segment_filename", "seg_%06d.m4s", "ffmpeg.m3u8",
    ]


def build_playlist_from_disk(
    dvr_dir: Path, evicted: set[str], seg_sec: int, endlist: bool = False
) -> tuple[str, list[str]]:
    """Build a valid CMAF/fMP4 HLS playlist strictly from surviving seg_*.m4s files."""
    if not (dvr_dir / "init.mp4").exists():
        return "", []
    segs: list[str] = []
    for path in sorted(dvr_dir.glob("seg_*.m4s")):
        if path.name in evicted:
            continue
        try:
            if path.stat().st_size > 0:
                segs.append(path.name)
        except OSError:
            continue
    if not segs:
        return "", []
    match = re.search(r"(\d+)", segs[0])
    media_seq = int(match.group(1)) if match else 0
    lines = [
        "#EXTM3U", "#EXT-X-VERSION:7",
        f"#EXT-X-TARGETDURATION:{max(1, int(seg_sec))}",
        f"#EXT-X-MEDIA-SEQUENCE:{media_seq}",
        '#EXT-X-MAP:URI="init.mp4"',
    ]
    for name in segs:
        lines.append(f"#EXTINF:{float(max(1, int(seg_sec))):.6f},")
        lines.append(name)
    if endlist:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n", segs


def write_playlist_atomic(public_m3u8: Path, new_text: str, last_text: str) -> str:
    """Atomically write index.m3u8 on content change, tolerating Windows reader locks."""
    if not new_text or new_text == last_text:
        return last_text
    tmp = public_m3u8.parent / f".{public_m3u8.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_bytes(new_text.encode("utf-8"))
    except OSError:
        tmp.unlink(missing_ok=True)
        return last_text
    wait_ev = threading.Event()
    for _ in range(5):
        try:
            os.replace(tmp, public_m3u8)
            return new_text
        except PermissionError:
            wait_ev.wait(timeout=0.01)
        except OSError:
            break
    tmp.unlink(missing_ok=True)
    return last_text


def remux_hls_to_mp4(ffmpeg_bin: str, playlist_path: Path, output_path: Path) -> bool:
    """Losslessly remux surviving CMAF/fMP4 HLS ring into a web-playable faststart MP4."""
    if not playlist_path.exists():
        return False
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = output_path.parent / f".{output_path.stem}.remux.tmp.mp4"
    cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(playlist_path), "-c", "copy", "-movflags", "+faststart", str(tmp_mp4),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode == 0 and tmp_mp4.exists() and tmp_mp4.stat().st_size > 0:
            os.replace(tmp_mp4, output_path)
            return True
        logger.warning("DVR lossless remux failed (rc=%s): %s", res.returncode, res.stderr.strip())
    except Exception as exc:
        logger.warning("DVR lossless remux error: %s", exc)
    tmp_mp4.unlink(missing_ok=True)
    return False
