"""Thread-safe video file duration and pending seek helpers (ADR-24)."""

import queue
from typing import Any

import cv2


def compute_video_duration_s(cap: Any, source_fps: float, is_file: bool) -> float | None:
    """Compute total duration in seconds for a file-backed OpenCV capture."""
    if not is_file or cap is None:
        return None
    try:
        frame_count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        fps = float(source_fps or 0.0)
        if fps <= 0.0:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if frame_count > 0.0 and fps > 0.0:
            return round(frame_count / fps, 3)
    except Exception:
        return None
    return None


def _drain_frame_queue(frame_queue: Any) -> None:
    """Drop stale buffered frames so post-seek readers get the target frame immediately."""
    if frame_queue is None:
        return
    while True:
        try:
            frame_queue.get_nowait()
        except queue.Empty:
            break
        except Exception:
            break


def apply_pending_seek(worker: Any) -> bool:
    """Apply any queued seek offset on the capture thread and drain stale queued frames."""
    seek_lock = getattr(worker, "_seek_lock", None)
    if seek_lock is not None:
        with seek_lock:
            pending = getattr(worker, "_pending_seek_s", None)
            if pending is None:
                return False
            worker._pending_seek_s = None
    else:
        pending = getattr(worker, "_pending_seek_s", None)
        if pending is None:
            return False
        worker._pending_seek_s = None

    if not getattr(worker, "is_file", False):
        return False
    cap = getattr(worker, "_cap", None)
    if cap is None or not cap.isOpened():
        return False

    target_s = max(0.0, float(pending))
    dur_s = getattr(worker, "_duration_s", None)
    if dur_s is not None and dur_s > 0.0:
        target_s = min(target_s, max(0.0, float(dur_s) - 0.05))

    fps = float(getattr(worker, "source_fps", 0.0) or 30.0)
    ok = False
    try:
        ok = bool(cap.set(cv2.CAP_PROP_POS_MSEC, target_s * 1000.0))
        if not ok and fps > 0.0:
            ok = bool(cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(target_s * fps))))
    except Exception:
        ok = False

    _drain_frame_queue(getattr(worker, "_queue", None))
    worker._last_media_time_s = round(target_s, 3)
    worker._seek_seq = int(getattr(worker, "_seek_seq", 0) or 0) + 1
    return ok


class VideoSeekMixin:
    """Mixin exposing seekable duration and thread-safe seek request helpers on VideoSource."""

    @property
    def duration_s(self) -> float | None:
        """Return total duration in seconds for file-backed video sources."""
        return getattr(self, "_duration_s", None)

    @property
    def is_seekable(self) -> bool:
        """Return True when this source supports random-access seeking."""
        return bool(getattr(self, "is_file", False))

    @property
    def seek_seq(self) -> int:
        """Monotonic counter incremented each time a pending seek is applied."""
        return int(getattr(self, "_seek_seq", 0) or 0)

    def request_seek(self, offset_s: float) -> bool:
        """Queue a thread-safe seek request (in seconds) for file-backed sources."""
        if not self.is_seekable:
            return False
        target = max(0.0, float(offset_s))
        dur = self.duration_s
        if dur is not None and dur > 0.0:
            target = min(target, dur)
        with self._seek_lock:
            self._pending_seek_s = target
        return True
