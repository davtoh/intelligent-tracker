"""Pure FFmpeg CMAF/fMP4 HLS playlist, frame normalization, and remux helpers (ADR-24)."""

import logging
import os
from pathlib import Path
import re
import subprocess
import threading
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)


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
    tmp = public_m3u8.parent / f"{public_m3u8.name}.tmp"
    try:
        tmp.write_bytes(new_text.encode("utf-8"))
    except OSError:
        return last_text
    wait_ev = threading.Event()
    for _ in range(5):
        try:
            os.replace(tmp, public_m3u8)
            return new_text
        except PermissionError:
            wait_ev.wait(timeout=0.01)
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
