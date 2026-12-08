"""Non-blocking hardware attach watcher for offline physical cameras (OBS-133).

Polls the OS device registry (never ``cv2.VideoCapture``, so zero capture contention)
only while enabled cameras are stuck in a hardware-unavailable health state, and
invokes ``retry_camera_connection`` outside ``pool._lock`` once a new device attaches.
"""

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from dashboard.services.camera_diagnostics import CameraHealthManager

logger = logging.getLogger("intelligent_tracker.dashboard.services.hardware_watcher")

WATCHED_ERROR_CODES = frozenset({
    "NO_PHYSICAL_CAMERA_AVAILABLE",
    "DEVICE_UNAVAILABLE",
    "DEVICE_LOCKED",
    "PROBE_TIMEOUT",
})
DEFAULT_POLL_S = 5.0
DEFAULT_SETTLE_DELAY_S = 2.0
DEFAULT_ATTACH_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 5.0


def _default_poll_s() -> float:
    try:
        return max(0.5, float(os.getenv("IT_HARDWARE_WATCH_POLL_S", "") or DEFAULT_POLL_S))
    except ValueError:
        return DEFAULT_POLL_S


def _default_settle_delay_s() -> float:
    try:
        raw = os.getenv("IT_HARDWARE_WATCH_SETTLE_S", "").strip()
        return max(0.0, float(raw)) if raw else DEFAULT_SETTLE_DELAY_S
    except ValueError:
        return DEFAULT_SETTLE_DELAY_S


def _default_device_provider() -> list[dict[str, Any]]:
    from intelligent_tracker.camera_device import CameraDeviceHandler

    return CameraDeviceHandler.get_device_infos()


def _default_retry(pool: Any, camera_id: str) -> dict[str, Any]:
    from dashboard.services.camera_source_bootstrap import retry_camera_connection

    return retry_camera_connection(pool, camera_id)


class HardwareWatcher:
    """Background watcher that re-bootstraps offline cameras when a physical device attaches."""

    def __init__(
        self,
        pool: Any,
        poll_s: float | None = None,
        device_provider: Callable[[], list[dict[str, Any]]] | None = None,
        retry_fn: Callable[[Any, str], Any] | None = None,
        settle_delay_s: float | None = None,
        max_attach_retries: int = DEFAULT_ATTACH_RETRIES,
        retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pool = pool
        self._poll_s = _default_poll_s() if poll_s is None else max(0.01, float(poll_s))
        if settle_delay_s is not None:
            self._settle_delay_s = max(0.0, float(settle_delay_s))
        else:
            default_settle = _default_settle_delay_s()
            self._settle_delay_s = default_settle if poll_s is None else min(default_settle, self._poll_s)
        self._max_attach_retries = max(1, int(max_attach_retries))
        self._retry_backoff_s = max(0.0, float(retry_backoff_s))
        self._clock = clock
        self._device_provider = device_provider or _default_device_provider
        self._retry_fn = retry_fn or _default_retry
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: frozenset[tuple[str, str]] | None = None
        self._pending_retries = 0
        self._attach_attempt = 0
        self._next_retry_at: float | None = None

    def _failing_camera_ids(self) -> list[str]:
        with self._pool._lock:
            enabled = [cid for cid, cfg in self._pool.camera_configs.items() if cfg.get("enabled", True)]
        health = CameraHealthManager()
        return [cid for cid in enabled if health.get_health(cid).error_code in WATCHED_ERROR_CODES]

    def _snapshot_monikers(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (str(d.get("name", "")), str(d.get("device_path", ""))) for d in self._device_provider()
        )

    def _reset_retry_state(self) -> None:
        self._pending_retries = 0
        self._attach_attempt = 0
        self._next_retry_at = None

    def _retry_cameras(self, failing: list[str]) -> list[str]:
        from intelligent_tracker.camera_probe_guard import _DEFAULT_GUARD

        wedged = _DEFAULT_GUARD.is_wedged()
        health = CameraHealthManager()
        retried: list[str] = []
        for camera_id in failing:
            if wedged and health.get_health(camera_id).error_code == "PROBE_TIMEOUT":
                logger.debug("Skipping PROBE_TIMEOUT retry for '%s' while CameraProbeGuard is wedged.", camera_id)
                continue
            try:
                self._retry_fn(self._pool, camera_id)
                retried.append(camera_id)
            except Exception as exc:
                logger.warning("Hardware attach recovery failed for camera '%s': %s", camera_id, exc)
        return retried

    def tick(self) -> list[str]:
        """Run one poll; return camera ids a recovery retry was attempted for."""
        failing = self._failing_camera_ids()
        if not failing:
            self._baseline = None
            self._reset_retry_state()
            return []
        current = self._snapshot_monikers()
        previous, self._baseline = self._baseline, current
        if previous is not None and (current - previous):
            if self._settle_delay_s > 0 and self._stop_event.wait(self._settle_delay_s):
                return []
            retried = self._retry_cameras(failing)
            remaining = self._max_attach_retries - 1
            if remaining > 0 and self._failing_camera_ids():
                self._pending_retries, self._attach_attempt = remaining, 1
                self._next_retry_at = self._clock() + self._retry_backoff_s
            else:
                self._reset_retry_state()
            return retried

        if self._pending_retries > 0 and self._next_retry_at is not None and self._clock() >= self._next_retry_at:
            retried = self._retry_cameras(failing)
            self._pending_retries -= 1
            if self._pending_retries > 0 and self._failing_camera_ids():
                backoff = self._retry_backoff_s * (2 ** min(self._attach_attempt, 4))
                self._attach_attempt += 1
                self._next_retry_at = self._clock() + backoff
            else:
                self._reset_retry_state()
            return retried
        return []

    def _run(self) -> None:
        while not self._stop_event.wait(self._poll_s):
            try:
                self.tick()
            except Exception as exc:
                logger.debug("HardwareWatcher tick error: %s", exc)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="HardwareWatcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
