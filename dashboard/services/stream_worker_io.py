"""Non-blocking StreamWorker I/O helpers for raw-frame reference and thumbnail encoding."""

import logging
import threading
import time
from typing import Any

import numpy as np

from dashboard.services.multiview.thumbnail_cache import maybe_update_manager_thumbnail

logger = logging.getLogger("intelligent_tracker.dashboard.worker.io")


def resolve_raw_frame_ref(step_frame: np.ndarray, *, needs_copy: bool) -> np.ndarray:
    """Return a defensive copy only when active consumers need isolated frame storage.

    Idle ``full_realtime`` background cameras with zero live subscribers and no active
    recording avoid redundant ~6 MB BGR ``frame.copy()`` allocations per frame.
    """
    return step_frame.copy() if needs_copy else step_frame


def bind_stage_profiler(manager: Any, processor: Any) -> Any:
    """Share one StageProfiler between StreamManager and FrameProcessor."""
    profiler = getattr(manager, "_stage_profiler", None)
    if profiler is None:
        profiler = getattr(processor, "profiler", None)
        if profiler is not None:
            manager._stage_profiler = profiler
    elif getattr(processor, "profiler", None) is not profiler:
        processor.profiler = profiler
    return profiler


def sync_profiler_sources(profiler: Any, vs: Any, async_worker: Any, replay: Any) -> None:
    """Sync capture FPS, drop counters, and replay reload count into StageProfiler."""
    if profiler is None or not hasattr(profiler, "update_source_stats"):
        return
    vs_fps = float(getattr(vs, "measured_fps", getattr(vs, "_measured_fps", 0.0)) or 0.0) if vs is not None else 0.0
    vs_read = int(getattr(vs, "_frames_read", 0) or 0) if vs is not None else 0
    vs_drop = int(getattr(vs, "_frames_dropped", 0) or 0) if vs is not None else 0
    aw_drop = int(getattr(async_worker, "_dropped_frames", 0) or 0) if async_worker is not None else 0
    inner_replay = getattr(replay, "replay", replay) if replay is not None else None
    reloads = int(getattr(inner_replay, "_reload_count", 0) or 0) if inner_replay is not None else 0
    profiler.update_source_stats(
        capture_fps=vs_fps, frames_captured=vs_read, frames_dropped=vs_drop + aw_drop, replay_reloads=reloads,
    )


def record_worker_timings(profiler: Any, encode_ms: float, telemetry_ms: float) -> None:
    """Record encode/telemetry stage timings and worker frame tick on StageProfiler."""
    if profiler is None:
        return
    profiler.record_stages({"encode_ms": encode_ms, "telemetry_ms": telemetry_ms})
    profiler.record_worker_frame()


class AsyncThumbnailDispatcher:
    """Single-slot non-blocking background encoder for multiview thumbnail tiers.

    Uses latest-frame drop-stale semantics so slow JPEG resizing/encoding never stalls
    the ``StreamWorker`` capture/telemetry loop, and always joins its daemon thread
    strictly outside internal locks on ``stop()``.
    """

    def __init__(self, manager: Any) -> None:
        self._manager = manager
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop_event = threading.Event()
        self._pending: tuple[np.ndarray, int, float, float] | None = None
        self._thread: threading.Thread | None = None
        self._async_active = False

    def start(self) -> None:
        """Enable non-blocking background thumbnail encoding for live worker loops."""
        with self._lock:
            self._stop_event.clear()
            self._async_active = True

    def submit(
        self,
        frame: np.ndarray,
        seq: int,
        timestamp_s: float,
        *,
        mono_s: float | None = None,
    ) -> bool:
        """Enqueue the latest frame for async thumbnail encoding when a tier is leased."""
        cache = getattr(self._manager, "thumbnail_cache", None)
        if cache is None or cache.has_leases() is not True:
            return False
        rate_ts = float(mono_s) if mono_s is not None else time.monotonic()
        with self._lock:
            if not self._async_active:
                sync_fallback = True
            elif self._stop_event.is_set():
                return False
            else:
                sync_fallback = False
                self._pending = (frame, int(seq), float(timestamp_s), rate_ts)
                if self._thread is None or not self._thread.is_alive():
                    cam_id = getattr(self._manager, "camera_id", "cam")
                    self._thread = threading.Thread(
                        target=self._run, name=f"ThumbnailEncoder-{cam_id}", daemon=True,
                    )
                    self._thread.start()
        if sync_fallback:
            maybe_update_manager_thumbnail(self._manager, frame, int(seq), float(timestamp_s), mono_s=rate_ts)
            return True
        self._event.set()
        return True

    def _run(self) -> None:
        """Background loop draining the latest pending thumbnail frame."""
        while not self._stop_event.is_set():
            self._event.wait(timeout=0.5)
            self._event.clear()
            if self._stop_event.is_set():
                break
            with self._lock:
                item, self._pending = self._pending, None
            if item is None:
                continue
            frame, seq, ts_s, mono_s = item
            try:
                updated = maybe_update_manager_thumbnail(self._manager, frame, seq, ts_s, mono_s=mono_s)
                if updated and callable(notify := getattr(self._manager, "notify_frame_ready", None)):
                    notify()
            except Exception as exc:
                logger.debug("AsyncThumbnailDispatcher encode skipped: %s", exc)

    def stop(self, timeout: float = 1.0) -> None:
        """Signal shutdown and join the encoder thread strictly outside ``self._lock``."""
        self._stop_event.set()
        self._event.set()
        with self._lock:
            self._async_active = False
            thread, self._thread = self._thread, None
            self._pending = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
