"""Lightweight ring-buffered per-camera pipeline stage profiler (OBS-166, ADR-27).

Tracks capture/worker/AI FPS, EWMA and p95 latencies per CV stage, drop rate,
replay reload count, and dominant bottleneck label strictly on ``time.monotonic()``.
"""

from collections import deque
import threading
import time
from typing import Any

STAGE_NAMES: tuple[str, ...] = (
    "detect_ms",
    "track_ms",
    "reid_ms",
    "analytics_ms",
    "encode_ms",
    "telemetry_ms",
)
_EWMA_ALPHA = 0.2
_DEFAULT_WINDOW = 60
_FPS_WINDOW_S = 5.0
_BOTTLENECK_MIN_MS = 1.0


def _compute_fps(timestamps: deque[float], now: float) -> float:
    """Estimate rolling FPS from monotonic timestamps within the active window."""
    if len(timestamps) < 2:
        return 0.0
    cutoff = now - _FPS_WINDOW_S
    if timestamps[-1] < cutoff:
        return 0.0
    oldest = timestamps[0]
    span = timestamps[-1] - oldest
    if span <= 1e-6:
        return 0.0
    return round((len(timestamps) - 1) / span, 1)


def _compute_p95(samples: deque[float]) -> float:
    """Return nearest-rank p95 latency in milliseconds from bounded samples."""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return round(float(ordered[idx]), 2)


def _classify_bottleneck(
    stage_ms: dict[str, float],
    drop_rate_pct: float,
    replay_reloads: int,
) -> str:
    """Identify the dominant pipeline bottleneck label from profiler metrics."""
    if replay_reloads > 1:
        return "replay_reload"
    if drop_rate_pct >= 10.0:
        return "frame_drops"
    if not stage_ms:
        return "none"
    top_stage, top_val = max(stage_ms.items(), key=lambda kv: kv[1])
    if top_val < _BOTTLENECK_MIN_MS:
        return "none"
    return top_stage.removesuffix("_ms")


class StageProfiler:
    """Thread-safe, ring-buffered profiler for a single camera pipeline."""

    def __init__(self, window_size: int = _DEFAULT_WINDOW, ewma_alpha: float = _EWMA_ALPHA) -> None:
        self._window = max(8, int(window_size))
        self._alpha = min(1.0, max(0.01, float(ewma_alpha)))
        self._lock = threading.Lock()
        self._samples: dict[str, deque[float]] = {k: deque(maxlen=self._window) for k in STAGE_NAMES}
        self._ewma: dict[str, float] = {k: 0.0 for k in STAGE_NAMES}
        self._worker_ts: deque[float] = deque(maxlen=self._window)
        self._ai_ts: deque[float] = deque(maxlen=self._window)
        self._capture_fps: float = 0.0
        self._frames_captured: int = 0
        self._frames_dropped: int = 0
        self._replay_reloads: int = 0

    def record_stage(self, name: str, duration_ms: float) -> None:
        """Record a single stage duration in milliseconds."""
        self.record_stages({name: duration_ms})

    def record_stages(self, timings_ms: dict[str, float]) -> None:
        """Batch-record multiple stage durations under a single lock acquisition."""
        if not timings_ms:
            return
        with self._lock:
            for name, raw_val in timings_ms.items():
                val = max(0.0, float(raw_val or 0.0))
                buf = self._samples.get(name)
                if buf is None:
                    buf = deque(maxlen=self._window)
                    self._samples[name] = buf
                    self._ewma[name] = val
                elif not buf:
                    self._ewma[name] = val
                else:
                    self._ewma[name] = (self._alpha * val) + ((1.0 - self._alpha) * self._ewma[name])
                buf.append(val)

    def record_worker_frame(self, *, dropped: bool = False, now: float | None = None) -> None:
        """Record a StreamWorker loop frame tick on the monotonic clock."""
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            self._worker_ts.append(ts)
            if dropped:
                self._frames_dropped += 1

    def record_ai_frame(self, *, now: float | None = None) -> None:
        """Record a completed FrameProcessor.step() execution on the monotonic clock."""
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            self._ai_ts.append(ts)

    def update_source_stats(
        self,
        *,
        capture_fps: float | None = None,
        frames_captured: int | None = None,
        frames_dropped: int | None = None,
        replay_reloads: int | None = None,
    ) -> None:
        """Sync monotonic capture FPS, drop totals, and replay reload count."""
        with self._lock:
            if capture_fps is not None:
                self._capture_fps = round(max(0.0, float(capture_fps)), 1)
            if frames_captured is not None:
                self._frames_captured = max(0, int(frames_captured))
            if frames_dropped is not None:
                self._frames_dropped = max(0, int(frames_dropped))
            if replay_reloads is not None:
                self._replay_reloads = max(0, int(replay_reloads))

    def reset(self) -> None:
        """Clear accumulated timings, timestamps, and counters."""
        with self._lock:
            for buf in self._samples.values():
                buf.clear()
            for key in self._ewma:
                self._ewma[key] = 0.0
            self._worker_ts.clear()
            self._ai_ts.clear()
            self._capture_fps = 0.0
            self._frames_captured = 0
            self._frames_dropped = 0
            self._replay_reloads = 0

    def snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        """Return a thread-safe compact snapshot of FPS, stage timings, and bottleneck."""
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            worker_fps = _compute_fps(self._worker_ts, ts)
            ai_fps = _compute_fps(self._ai_ts, ts)
            capture_fps = self._capture_fps
            dropped = self._frames_dropped
            captured = self._frames_captured
            replay_reloads = self._replay_reloads
            stage_ms = {k: round(v, 2) for k, v in self._ewma.items()}
            stage_p95_ms = {k: _compute_p95(v) for k, v in self._samples.items()}
        total = captured + dropped
        drop_rate_pct = round((dropped / float(total)) * 100.0, 1) if total > 0 else 0.0
        bottleneck = _classify_bottleneck(stage_ms, drop_rate_pct, replay_reloads)
        return {
            "capture_fps": capture_fps,
            "worker_fps": worker_fps,
            "ai_fps": ai_fps,
            "frames_dropped": dropped,
            "drop_rate_pct": drop_rate_pct,
            "replay_reloads": replay_reloads,
            "stage_ms": stage_ms,
            "stage_p95_ms": stage_p95_ms,
            "bottleneck": bottleneck,
        }
