"""RTSP FFmpeg timeout option builder and decode-stall detector (monotonic clock only)."""

from dataclasses import dataclass
import hashlib
import os
import threading
from typing import Any

import cv2
import numpy as np

_FFMPEG_ENV_LOCK = threading.Lock()


@dataclass
class DecodeStallState:
    """Per-worker decoder stall tracker using monotonic timestamps."""

    bad_frames: int = 0
    frozen_frames: int = 0
    last_sig: bytes | None = None
    stall_since_mono: float | None = None
    last_iter_mono: float | None = None

    def reset(self) -> None:
        self.bad_frames = 0
        self.frozen_frames = 0
        self.last_sig = None
        self.stall_since_mono = None
        self.last_iter_mono = None


def build_rtsp_ffmpeg_options(
    timeout_s: float = 5.0, buffer_size: int = 102400, transport: str = "tcp",
) -> str:
    """Build FFmpeg RTSP capture options with socket/RW timeouts in microseconds."""
    timeout_us = max(1_000_000, int(float(timeout_s) * 1_000_000))
    safe_buf = max(4096, int(buffer_size))
    safe_transport = transport if transport in ("tcp", "udp") else "tcp"
    return f"rtsp_transport;{safe_transport}|stimeout;{timeout_us}|rw_timeout;{timeout_us}|buffer_size;{safe_buf}"


def open_rtsp_ffmpeg_capture(
    source: str, timeout_s: float = 5.0, buffer_size: int = 102400,
) -> Any:
    """Open an RTSP/HTTP stream with lock-guarded FFmpeg timeout options (no secret logging)."""
    opts = build_rtsp_ffmpeg_options(timeout_s=timeout_s, buffer_size=buffer_size)
    with _FFMPEG_ENV_LOCK:
        prev = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = opts
        try:
            return cv2.VideoCapture(str(source), cv2.CAP_FFMPEG)
        finally:
            if prev is None:
                os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
            else:
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = prev


def is_corrupt_decoded_frame(frame: Any, min_std: float = 0.5) -> bool:
    """Cheaply detect empty or degenerate solid-color decoded frames via strided sampling."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return True
    try:
        sample = frame[::16, ::16] if getattr(frame, "ndim", 0) >= 2 else frame
        return float(np.std(sample)) < min_std
    except Exception:
        return False


def _frame_digest(frame: Any) -> bytes | None:
    try:
        sample = np.ascontiguousarray(frame[::16, ::16])
        return hashlib.blake2b(sample.tobytes(), digest_size=8).digest()
    except Exception:
        return None


def evaluate_frame_stall(
    state: DecodeStallState,
    frame: Any,
    now_mono: float,
    *,
    is_rtsp: bool = False,
    max_bad_frames: int = 15,
    max_frozen_frames: int = 30,
    max_stall_s: float = 15.0,
    sleep_jump_s: float = 20.0,
) -> tuple[bool, bool]:
    """Check frame health & post-sleep monotonic jump; returns ``(is_corrupt, should_recycle)``."""
    prev_iter, state.last_iter_mono = state.last_iter_mono, now_mono
    if not is_rtsp:
        return False, False
    if prev_iter is not None and (now_mono - prev_iter) >= sleep_jump_s:
        state.reset()
        return True, True
    if is_corrupt_decoded_frame(frame):
        state.bad_frames += 1
        state.frozen_frames = 0
        state.stall_since_mono = state.stall_since_mono if state.stall_since_mono is not None else now_mono
        return True, (state.bad_frames >= max_bad_frames and (now_mono - state.stall_since_mono) >= max_stall_s)
    state.bad_frames = 0
    sig = _frame_digest(frame)
    if sig is not None and sig == state.last_sig:
        state.frozen_frames += 1
        state.stall_since_mono = state.stall_since_mono if state.stall_since_mono is not None else now_mono
        return False, (state.frozen_frames >= max_frozen_frames and (now_mono - state.stall_since_mono) >= max_stall_s)
    state.last_sig, state.frozen_frames, state.stall_since_mono = sig, 0, None
    return False, False


def process_frame_stall(
    worker: Any, guard: Any, frame: Any, loop_start: float, consecutive_empty: int, reconnect_attempts: int,
) -> tuple[bool, bool, int, int]:
    """Evaluate RTSP decode stall; returns ``(keep_running, handled_recycle, empty, reconnects)``."""
    stall_state = getattr(worker, "_stall_state", None)
    if stall_state is None or not worker.is_rtsp:
        worker._needs_warmup, consecutive_empty, reconnect_attempts = False, 0, 0
        return True, False, consecutive_empty, reconnect_attempts
    is_corrupt, should_recycle = evaluate_frame_stall(stall_state, frame, loop_start, is_rtsp=True)
    if should_recycle:
        keep, reconnect_attempts = recycle_stalled_capture(worker, guard, stall_state, reconnect_attempts)
        return keep, True, consecutive_empty, reconnect_attempts
    if not is_corrupt:
        worker._needs_warmup, consecutive_empty, reconnect_attempts = False, 0, 0
    return True, False, consecutive_empty, reconnect_attempts


def recycle_stalled_capture(
    worker: Any, guard: Any, stall_state: DecodeStallState, reconnect_attempts: int,
) -> tuple[bool, int]:
    """Safely unbind a stalled/frozen decoder handle and trigger clean reconnection."""
    from intelligent_tracker.video.capture_helpers import mark_reconnect_exhausted

    stall_state.reset()
    guard.safe_driver_unbind(worker._cap)
    worker._cap, worker._is_connected = None, False
    if not worker.auto_reconnect:
        mark_reconnect_exhausted(worker, "Decoder stall detected and auto-reconnect disabled.")
        return False, reconnect_attempts
    should_continue, reconnect_attempts = worker._handle_reconnection(reconnect_attempts)
    if should_continue:
        guard.reset()
    return should_continue, reconnect_attempts
