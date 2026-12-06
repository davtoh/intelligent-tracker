"""Rolling CMAF/fMP4 DVR ring writer with byte-cap eviction and lossless MP4 remux (ADR-24)."""

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any

import numpy as np

from intelligent_tracker.video._dvr_ffmpeg_helpers import (
    build_ffmpeg_hls_cmd,
    build_playlist_from_disk,
    normalize_bgr_frame,
    remux_hls_to_mp4,
    write_playlist_atomic,
)
from intelligent_tracker.video.writers import PipelineVideoWriter

logger = logging.getLogger(__name__)


def _wall_clock_now() -> float:
    """Isolated wall-clock epoch helper for Dual-Clock Domain Boundary compliance."""
    return time.time()


def _drain_pipe(pipe: Any) -> None:
    """Drain a subprocess pipe until EOF to prevent 64KB OS buffer deadlocks."""
    if pipe is None:
        return
    try:
        while pipe.read(4096):
            pass
    except Exception:
        pass
    finally:
        try:
            if not pipe.closed:
                pipe.close()
        except Exception:
            pass


def _reap_deferred_paths(paths: list[Path]) -> list[Path]:
    """Retry unlinking deferred segment paths, returning those still locked."""
    still_locked: list[Path] = []
    for path in paths:
        if not path.exists():
            continue
        try:
            path.unlink()
        except PermissionError:
            still_locked.append(path)
        except OSError:
            continue
    return still_locked


def _stop_ffmpeg_process(
    proc: subprocess.Popen[bytes] | None,
    stderr_thread: threading.Thread | None,
) -> None:
    """Close FFmpeg stdin, wait/terminate process, and join stderr drainer outside locks."""
    if proc is not None:
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        if proc.stderr and not proc.stderr.closed:
            try:
                proc.stderr.close()
            except OSError:
                pass
    if stderr_thread is not None and stderr_thread.is_alive():
        stderr_thread.join(timeout=2.0)


def _build_manifest_payload(writer: "RollingDvrWriter") -> dict[str, Any]:
    """Build manifest telemetry dict from cached writer state (no disk I/O)."""
    seg_s = max(1, int(writer.config.segment_seconds))
    first_idx = int(m.group(1)) if (writer._segments and (m := re.search(r"(\d+)", writer._segments[0]))) else 0
    win_start, win_dur = round(first_idx * seg_s, 3), round(len(writer._segments) * seg_s, 3)
    return {
        "dvr_id": writer.config.dvr_id, "active": writer._is_open, "using_fallback": writer.using_fallback,
        "segment_seconds": seg_s, "segment_count": len(writer._segments),
        "evicted_count": len(writer._evicted), "deferred_reap_count": len(writer._deferred_reap),
        "window_start_sec": win_start, "window_end_sec": round(win_start + win_dur, 3),
        "duration_s": win_dur, "ring_bytes": writer._ring_bytes,
        "max_storage_mb": float(writer._max_storage_mb),
        "playlist_url": f"/api/dvr/{writer.config.dvr_id}/hls/index.m3u8", "remux_ok": writer._remux_ok,
    }


def _open_dvr_backend(writer: "RollingDvrWriter") -> None:
    """Launch FFmpeg CMAF/fMP4 ring backend or fall back to PipelineVideoWriter."""
    if writer._ffmpeg_bin:
        try:
            writer.dvr_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_ffmpeg_hls_cmd(writer._ffmpeg_bin, writer.config)
            writer._proc = subprocess.Popen(
                cmd, cwd=str(writer.dvr_dir),
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            writer._stderr_thread = threading.Thread(
                target=_drain_pipe,
                args=(writer._proc.stderr,),
                name=f"dvr-stderr-{writer.config.dvr_id}",
                daemon=True,
            )
            writer._stderr_thread.start()
            writer._is_open = True
            return
        except OSError as exc:
            logger.warning("RollingDvrWriter falling back to PipelineVideoWriter: %s", exc)
    writer.using_fallback = True
    writer._fallback_writer = PipelineVideoWriter(
        writer.output_path, fps=writer.fps, resolution=(writer.width, writer.height),
        max_frames=writer.max_frames, max_duration_s=writer.max_duration_s,
    )
    writer.codec = writer._fallback_writer.codec
    writer._is_open = writer._fallback_writer.is_open


@dataclass(frozen=True)
class DvrRingConfig:
    """Configuration for a Rolling CMAF/fMP4 DVR ring buffer."""

    dvr_id: str
    dvr_dir: Path
    output_path: Path
    fps: float = 20.0
    resolution: tuple[int, int] = (640, 480)
    segment_seconds: int = 2
    max_storage_mb: float = 512.0
    ffmpeg_bin: str | None = None
    max_frames: int | None = None
    max_duration_s: float | None = None


class RollingDvrWriter:
    """FFmpeg-backed rolling CMAF/fMP4 HLS ring writer with PipelineVideoWriter fallback."""

    def __init__(self, config: DvrRingConfig) -> None:
        self.config = config
        self.output_path = Path(config.output_path)
        self._dvr_dir = Path(config.dvr_dir)
        self.fps = max(1.0, float(config.fps))
        self.width, self.height = max(16, int(config.resolution[0])), max(16, int(config.resolution[1]))
        self.max_frames, self.max_duration_s = config.max_frames, config.max_duration_s
        self.codec, self.frames_written = "h264", 0
        self.started_at = _wall_clock_now()
        self._start_mono = self._last_sync_mono = time.monotonic()
        self._lock = threading.RLock()
        self._evicted: set[str] = set()
        self._deferred_reap: list[Path] = []
        self._segments: list[str] = []
        self._playlist_text = self._last_disk_playlist = ""
        self._ring_bytes, self._remux_ok, self._is_open = 0, False, False
        self.needs_finalize = False
        self._manifest_cache: dict[str, Any] | None = None
        self._manifest_mono: float | None = None
        self._max_storage_mb = float(config.max_storage_mb)
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._fallback_writer: PipelineVideoWriter | None = None
        self.using_fallback = False
        self._ffmpeg_bin = (
            shutil.which("ffmpeg") if config.ffmpeg_bin is None else (config.ffmpeg_bin or None)
        )
        _open_dvr_backend(self)

    @property
    def dvr_dir(self) -> Path:
        """Directory holding the rolling CMAF/fMP4 HLS ring buffer."""
        return self._dvr_dir

    @property
    def is_open(self) -> bool:
        with self._lock:
            if self._fallback_writer is not None:
                return self._fallback_writer.is_open
            return self._is_open and self._proc is not None and self._proc.poll() is None

    def write(self, frame: np.ndarray) -> bool:
        with self._lock:
            if self._fallback_writer is not None:
                ok = self._fallback_writer.write(frame)
                self.frames_written = self._fallback_writer.frames_written
                self._is_open = self._fallback_writer.is_open
                return ok
            if not self._is_open or self._proc is None or self._proc.stdin is None:
                return False
            bgr = normalize_bgr_frame(frame, self.width, self.height)
            try:
                self._proc.stdin.write(bgr.tobytes())
                self.frames_written += 1
            except (BrokenPipeError, OSError):
                self._is_open = False
                return False
            now_m = time.monotonic()
            if (now_m - self._last_sync_mono) >= 0.25 or self.frames_written % max(1, int(self.fps)) == 0:
                self._last_sync_mono = now_m
                self._enforce_cap_and_sync(endlist=False)
            hit_frames = self.max_frames is not None and self.frames_written >= self.max_frames
            hit_dur = self.max_duration_s is not None and (now_m - self._start_mono) >= self.max_duration_s
            if hit_frames or hit_dur:
                self._is_open = False
                self.needs_finalize = True
        return True

    def _enforce_cap_and_sync(self, endlist: bool = False) -> None:
        if self.using_fallback or not self.dvr_dir.exists():
            return
        self._deferred_reap = _reap_deferred_paths(self._deferred_reap)
        max_bytes = max(1, int(float(self._max_storage_mb) * 1024 * 1024))
        init_path = self.dvr_dir / "init.mp4"
        init_sz = init_path.stat().st_size if init_path.exists() else 0
        seg_files = [p for p in sorted(self.dvr_dir.glob("seg_*.m4s")) if p.name not in self._evicted]
        total_sz = init_sz + sum(p.stat().st_size for p in seg_files if p.exists())
        pub_m3u8 = self.dvr_dir / "index.m3u8"
        while total_sz > max_bytes and len(seg_files) > 1:
            oldest = seg_files.pop(0)
            sz = oldest.stat().st_size if oldest.exists() else 0
            self._evicted.add(oldest.name)
            text, segs = build_playlist_from_disk(self.dvr_dir, self._evicted, self.config.segment_seconds, endlist)
            self._playlist_text, self._segments = text, segs
            self._last_disk_playlist = write_playlist_atomic(pub_m3u8, text, self._last_disk_playlist)
            try:
                oldest.unlink()
            except PermissionError:
                self._deferred_reap.append(oldest)
            except OSError:
                pass
            total_sz = max(0, total_sz - sz)
        self._ring_bytes = total_sz
        text, segs = build_playlist_from_disk(self.dvr_dir, self._evicted, self.config.segment_seconds, endlist)
        if text:
            self._playlist_text, self._segments = text, segs
            self._last_disk_playlist = write_playlist_atomic(pub_m3u8, text, self._last_disk_playlist)
        self._manifest_mono = time.monotonic()
        self._manifest_cache = _build_manifest_payload(self)

    def update_max_storage_mb(self, max_storage_mb: float) -> float:
        """Thread-safely update the rolling ring byte cap at runtime."""
        val = float(max_storage_mb)
        if val <= 0.0:
            raise ValueError("max_storage_mb must be positive")
        with self._lock:
            self._max_storage_mb = val
            if self._is_open and not self.using_fallback:
                self._enforce_cap_and_sync(endlist=False)
            self._manifest_cache = _build_manifest_payload(self)
            return self._max_storage_mb

    def release(self) -> None:
        with self._lock:
            if self._fallback_writer is not None:
                self._fallback_writer.release()
                self.frames_written = self._fallback_writer.frames_written
                self._is_open = False
                self.needs_finalize = False
                self._manifest_cache = _build_manifest_payload(self)
                return
            if not self._is_open and self._proc is None:
                self.needs_finalize = False
                return
            self._is_open = False
            self.needs_finalize = False
            proc, self._proc = self._proc, None
            stderr_thread, self._stderr_thread = self._stderr_thread, None
        _stop_ffmpeg_process(proc, stderr_thread)
        with self._lock:
            self._enforce_cap_and_sync(endlist=True)
            self._deferred_reap = _reap_deferred_paths(self._deferred_reap)
            should_remux = bool(self._ffmpeg_bin and self.frames_written > 0)
            ffmpeg_bin = self._ffmpeg_bin
            playlist_path = self.dvr_dir / "index.m3u8"
            output_path = self.output_path
        if should_remux and ffmpeg_bin:
            remux_ok = remux_hls_to_mp4(ffmpeg_bin, playlist_path, output_path)
            with self._lock:
                self._remux_ok = remux_ok
                self._manifest_cache = _build_manifest_payload(self)

    def get_playlist_text(self) -> str:
        with self._lock:
            self._enforce_cap_and_sync(endlist=not self._is_open)
            return self._playlist_text

    def dvr_manifest(self) -> dict[str, Any]:
        with self._lock:
            now_m = time.monotonic()
            if self._manifest_cache is None or self._manifest_mono is None or (now_m - self._manifest_mono) >= 0.25:
                self._enforce_cap_and_sync(endlist=not self._is_open)
                if self._manifest_cache is None:
                    self._manifest_mono = now_m
                    self._manifest_cache = _build_manifest_payload(self)
            return dict(self._manifest_cache)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._fallback_writer is not None:
                snap = self._fallback_writer.snapshot()
                snap["dvr_id"], snap["dvr_fallback"] = self.config.dvr_id, True
                return snap
            size_bytes = self.output_path.stat().st_size if self.output_path.exists() else self._ring_bytes
            return {
                "output_path": str(self.output_path), "codec": self.codec, "fps": self.fps,
                "width": self.width, "height": self.height, "frames_written": self.frames_written,
                "started_at": self.started_at, "elapsed_s": round(max(0.0, time.monotonic() - self._start_mono), 3),
                "size_bytes": size_bytes, "is_open": self._is_open,
                "max_frames": self.max_frames, "max_duration_s": self.max_duration_s,
                "dvr_id": self.config.dvr_id, "dvr_playlist_url": f"/api/dvr/{self.config.dvr_id}/hls/index.m3u8",
                "dvr_fallback": False, "remux_ok": self._remux_ok,
            }

    def __enter__(self) -> "RollingDvrWriter":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
