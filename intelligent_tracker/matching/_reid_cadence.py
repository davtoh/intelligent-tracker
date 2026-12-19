"""Per-track Re-ID extraction cadence policy for live multi-camera throughput scaling.

Decouples expensive DualModel Re-ID feature extraction from detection/tracking FPS
by caching per-track extraction timestamps and bounding boxes, while preserving
fast confirmation streaks, bbox-shift/scale invalidation, clock-wrap resets, and
periodic refresh for contradiction unbinding (``contradict_m``).
"""

import os
import threading
from typing import Any, Sequence

DEFAULT_LIVE_LOCKED_INTERVAL_S = 1.0
DEFAULT_LIVE_UNMATCHED_INTERVAL_S = 0.35
DEFAULT_BBOX_SHIFT_RATIO = 1.0


def _parse_non_negative_float(raw: Any, default: float) -> float:
    """Parse a non-negative float from config/env, falling back to ``default``."""
    if raw is None or raw == "":
        return float(default)
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return float(default)


def resolve_reid_cadence_intervals(reid_cfg: dict[str, Any] | None = None) -> tuple[float, float]:
    """Resolve ``(locked_interval_s, unmatched_interval_s)`` from env or config."""
    cfg = reid_cfg if isinstance(reid_cfg, dict) else {}
    locked_raw = os.environ.get("IT_REID_LOCKED_INTERVAL_S")
    if locked_raw is None:
        locked_raw = cfg.get("reid_locked_interval_s", cfg.get("locked_interval_s"))
    unmatched_raw = os.environ.get("IT_REID_UNMATCHED_INTERVAL_S")
    if unmatched_raw is None:
        unmatched_raw = cfg.get("reid_unmatched_interval_s", cfg.get("unmatched_interval_s"))
    return (
        _parse_non_negative_float(locked_raw, DEFAULT_LIVE_LOCKED_INTERVAL_S),
        _parse_non_negative_float(unmatched_raw, DEFAULT_LIVE_UNMATCHED_INTERVAL_S),
    )


def _bbox_shifted(
    prev_bbox: tuple[float, float, float, float],
    curr_bbox: Sequence[float],
    shift_ratio: float,
) -> bool:
    """Return True when center displacement or scale jump exceeds ``shift_ratio``."""
    if shift_ratio <= 0.0 or len(curr_bbox) < 4:
        return False
    px, py, pw, ph = prev_bbox
    cx, cy, cw, ch = float(curr_bbox[0]), float(curr_bbox[1]), float(curr_bbox[2]), float(curr_bbox[3])
    ref_dim = max(pw, ph, cw, ch, 1.0)
    prev_cx, prev_cy = px + pw * 0.5, py + ph * 0.5
    curr_cx, curr_cy = cx + cw * 0.5, cy + ch * 0.5
    dist = ((curr_cx - prev_cx) ** 2 + (curr_cy - prev_cy) ** 2) ** 0.5
    if dist > ref_dim * shift_ratio:
        return True
    prev_area = max(pw * ph, 1.0)
    curr_area = max(cw * ch, 1.0)
    area_ratio = max(curr_area / prev_area, prev_area / curr_area)
    return (area_ratio - 1.0) >= shift_ratio


class ReidCadencePolicy:
    """Per-track cadence controller gating Re-ID feature extraction calls."""

    def __init__(
        self,
        *,
        locked_interval_s: float = 0.0,
        unmatched_interval_s: float = 0.0,
        bbox_shift_ratio: float = DEFAULT_BBOX_SHIFT_RATIO,
    ) -> None:
        self.locked_interval_s = max(0.0, float(locked_interval_s))
        self.unmatched_interval_s = max(0.0, float(unmatched_interval_s))
        self.bbox_shift_ratio = max(0.0, float(bbox_shift_ratio))
        self._lock = threading.Lock()
        self._state: dict[int, tuple[float, tuple[float, float, float, float], bool]] = {}

    @property
    def is_enabled(self) -> bool:
        """Return True when either locked or unmatched throttling is configured."""
        return self.locked_interval_s > 0.0 or self.unmatched_interval_s > 0.0

    def should_extract(
        self,
        track_id: int,
        bbox: Sequence[float],
        now: float,
        *,
        is_locked: bool,
        has_pending_candidate: bool = False,
    ) -> bool:
        """Return True when ``track_id`` is due for a fresh Re-ID feature extraction."""
        interval = (
            self.locked_interval_s
            if is_locked
            else (0.0 if has_pending_candidate else self.unmatched_interval_s)
        )
        if interval <= 0.0:
            return True
        with self._lock:
            entry = self._state.get(int(track_id))
        if entry is None:
            return True
        last_ts, last_bbox, last_locked = entry
        if now < last_ts - 1e-6:
            self.reset()
            return True
        if last_locked and not is_locked:
            return True
        if _bbox_shifted(last_bbox, bbox, self.bbox_shift_ratio):
            return True
        return (now - last_ts) >= (interval - 1e-6)

    def record_extraction(
        self,
        track_id: int,
        bbox: Sequence[float],
        now: float,
        *,
        is_locked: bool,
    ) -> None:
        """Record a completed Re-ID extraction timestamp and bbox for ``track_id``."""
        if len(bbox) < 4:
            return
        box = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        with self._lock:
            self._state[int(track_id)] = (float(now), box, bool(is_locked))

    def prune_stale(self, active_track_ids: set[int]) -> None:
        """Drop cadence state for tracks no longer active in the tracker."""
        with self._lock:
            for tid in [t for t in self._state if t not in active_track_ids]:
                self._state.pop(tid, None)

    def reset(self) -> None:
        """Clear all per-track cadence history (e.g. on gallery reload or video loop)."""
        with self._lock:
            self._state.clear()


def should_skip_by_cadence(matcher: Any, track: Any, locked: Any, now: float) -> bool:
    """Apply cadence throttling for ``track``, restoring locked/session identity when skipped."""
    cadence = getattr(matcher, "_cadence", None)
    if cadence is None or not cadence.is_enabled:
        return False
    has_pending = track.track_id in matcher.hysteresis._candidates
    if cadence.should_extract(
        track.track_id, track.bbox, now, is_locked=(locked is not None), has_pending_candidate=has_pending,
    ):
        return False
    matcher._feature_buffer.mark_active(track.track_id, now)
    if locked is not None:
        matcher.hysteresis.apply_to_track(track, locked)
    else:
        matcher._feature_buffer.restore_track_identity(track)
    return True

