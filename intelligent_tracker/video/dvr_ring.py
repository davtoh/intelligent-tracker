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
    compute_cfr_repeat_count,
    normalize_bgr_frame,
    remux_hls_to_mp4,
    sync_dvr_ring_disk,
    write_cfr_fallback_frames,
    write_cfr_raw_frames,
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


def _close_pipe_quietly(pipe: Any) -> None:
    if pipe is not None and not getattr(pipe, "closed", True):
        try:
            pipe.close()
        except OSError:
            pass


def _stop_ffmpeg_process(
    proc: subprocess.Popen[bytes] | None,
    stderr_thread: threading.Thread | None,
    io_lock: Any = None,
) -> None:
    """Close FFmpeg stdin under io_lock, then wait/terminate and join outside locks."""
    if proc is not None:
        if io_lock is not None:
            with io_lock:
                _close_pipe_quietly(proc.stdin)
        else:
            _close_pipe_quietly(proc.stdin)
        for step in (lambda: proc.wait(timeout=15), lambda: (proc.terminate(), proc.wait(timeout=5)), lambda: (proc.kill(), proc.wait(timeout=5))):
            try:
                step()
                break
            except subprocess.TimeoutExpired:
                continue
        _close_pipe_quietly(proc.stderr)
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
        "evicted_count": writer._evicted_count, "deferred_reap_count": len(writer._deferred_reap),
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
        self._first_frame_mono: float | None = None
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._evicted: set[str] = set()
        self._deferred_reap: list[Path] = []
        self._segments: list[str] = []
        self._playlist_text = self._last_disk_playlist = ""
        self._ring_bytes, self._remux_ok, self._is_open, self._evicted_count = 0, False, False, 0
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
            fallback, proc = self._fallback_writer, self._proc
            if fallback is None and (not self._is_open or proc is None or proc.stdin is None):
                return False
            now_m = time.monotonic()
            if self._first_frame_mono is None:
                self._first_frame_mono = now_m
            repeat = compute_cfr_repeat_count(
                fps=self.fps, frames_written=self.frames_written,
                first_frame_mono=self._first_frame_mono, now_mono=now_m, max_frames=self.max_frames,
            )
        if repeat <= 0:
            return False
        if fallback is not None:
            ok = write_cfr_fallback_frames(fallback, frame, repeat, self._io_lock)
            with self._lock:
                self.frames_written, self._is_open = fallback.frames_written, fallback.is_open
            return ok
        raw_bytes = normalize_bgr_frame(frame, self.width, self.height).tobytes()
        ok, written_count = write_cfr_raw_frames(proc, raw_bytes, repeat, self._io_lock)
        if not ok:
            with self._lock:
                self._is_open = False
            return False
        should_sync = False
        with self._lock:
            self.frames_written += written_count
            now_done = time.monotonic()
            if (now_done - self._last_sync_mono) >= 0.25 or self.frames_written % max(1, int(self.fps)) == 0:
                self._last_sync_mono, should_sync = now_done, True
            hit_frames = self.max_frames is not None and self.frames_written >= self.max_frames
            hit_dur = self.max_duration_s is not None and (now_done - self._start_mono) >= self.max_duration_s
            if hit_frames or hit_dur:
                self._is_open, self.needs_finalize = False, True
        if should_sync:
            self._enforce_cap_and_sync(endlist=False)
        return True

    def _enforce_cap_and_sync(self, endlist: bool = False) -> None:
        with self._sync_lock:
            with self._lock:
                if self.using_fallback or not self.dvr_dir.exists():
                    self._manifest_mono, self._manifest_cache = time.monotonic(), _build_manifest_payload(self)
                    return
                eff_endlist = bool(endlist or not self._is_open)
                snap = (self.dvr_dir, self._max_storage_mb, self.config.segment_seconds, set(self._evicted), list(self._deferred_reap), self._last_disk_playlist)
            res = sync_dvr_ring_disk(
                dvr_dir=snap[0], max_storage_mb=snap[1], segment_seconds=snap[2],
                evicted=snap[3], deferred_reap=snap[4], last_disk_playlist=snap[5], endlist=eff_endlist,
            )
            with self._lock:
                self._deferred_reap = res["deferred_reap"]
                self._evicted = set(res["evicted"])
                self._evicted_count += int(res.get("evicted_delta", 0))
                self._ring_bytes = res["ring_bytes"]
                if res["playlist_text"]:
                    self._playlist_text, self._segments = res["playlist_text"], res["segments"]
                    self._last_disk_playlist = res["last_disk_playlist"]
                self._manifest_mono = time.monotonic()
                self._manifest_cache = _build_manifest_payload(self)

    def update_max_storage_mb(self, max_storage_mb: float) -> float:
        """Thread-safely update the rolling ring byte cap at runtime."""
        val = float(max_storage_mb)
        if val <= 0.0:
            raise ValueError("max_storage_mb must be positive")
        with self._lock:
            self._max_storage_mb = val
            should_sync = self._is_open and not self.using_fallback
            self._manifest_cache = _build_manifest_payload(self)
        if should_sync:
            self._enforce_cap_and_sync(endlist=False)
        return val

    def release(self) -> None:
        with self._lock:
            if self._fallback_writer is not None:
                fallback = self._fallback_writer
            elif not self._is_open and self._proc is None:
                self.needs_finalize = False
                return
            else:
                fallback = None
                self._is_open = False
                self.needs_finalize = False
                proc, self._proc = self._proc, None
                stderr_thread, self._stderr_thread = self._stderr_thread, None
        if fallback is not None:
            with self._io_lock:
                fallback.release()
            with self._lock:
                self.frames_written = fallback.frames_written
                self._is_open = False
                self.needs_finalize = False
                self._manifest_cache = _build_manifest_payload(self)
            return
        _stop_ffmpeg_process(proc, stderr_thread, io_lock=self._io_lock)
        self._enforce_cap_and_sync(endlist=True)
        with self._lock:
            should_remux = bool(self._ffmpeg_bin and self.frames_written > 0)
            ffmpeg_bin, playlist_path, output_path = self._ffmpeg_bin, self.dvr_dir / "index.m3u8", self.output_path
        if should_remux and ffmpeg_bin:
            remux_ok = remux_hls_to_mp4(ffmpeg_bin, playlist_path, output_path)
            with self._lock:
                self._remux_ok = remux_ok
                self._manifest_cache = _build_manifest_payload(self)

    def get_playlist_text(self) -> str:
        with self._lock:
            now_m, endlist = time.monotonic(), not self._is_open
            stale = (
                not self._playlist_text or self._manifest_mono is None
                or (now_m - self._manifest_mono) >= 0.25
                or (endlist and "#EXT-X-ENDLIST" not in self._playlist_text)
            )
        if stale:
            self._enforce_cap_and_sync(endlist=endlist)
        with self._lock:
            return self._playlist_text

    def dvr_manifest(self) -> dict[str, Any]:
        with self._lock:
            now_m = time.monotonic()
            stale = (
                self._manifest_cache is None or self._manifest_mono is None
                or self._manifest_cache.get("active") != self._is_open
                or (now_m - self._manifest_mono) >= 0.25
            )
            endlist = not self._is_open
        if stale:
            self._enforce_cap_and_sync(endlist=endlist)
        with self._lock:
            if self._manifest_cache is None:
                self._manifest_mono = time.monotonic()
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

    def __enter__(self) -> "RollingDvrWriter": return self
    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None: self.release()
