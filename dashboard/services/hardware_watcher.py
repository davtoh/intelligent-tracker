"""Non-blocking hardware attach watcher for offline physical cameras (OBS-133).

Polls the OS device registry (never ``cv2.VideoCapture``, so zero capture contention)
only while enabled cameras are stuck in a hardware-unavailable health state, and
invokes ``retry_camera_connection`` outside ``pool._lock`` once a new device attaches.
"""

import logging
import os
import threading
from collections.abc import Callable
from typing import Any

from dashboard.services.camera_diagnostics import CameraHealthManager

logger = logging.getLogger("intelligent_tracker.dashboard.services.hardware_watcher")

WATCHED_ERROR_CODES = frozenset({"NO_PHYSICAL_CAMERA_AVAILABLE", "DEVICE_UNAVAILABLE", "DEVICE_LOCKED"})
DEFAULT_POLL_S = 5.0


def _default_poll_s() -> float:
    try:
        return max(0.5, float(os.getenv("IT_HARDWARE_WATCH_POLL_S", "") or DEFAULT_POLL_S))
    except ValueError:
        return DEFAULT_POLL_S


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
    ) -> None:
        self._pool = pool
        self._poll_s = _default_poll_s() if poll_s is None else max(0.01, float(poll_s))
        self._device_provider = device_provider or _default_device_provider
        self._retry_fn = retry_fn or _default_retry
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: frozenset[tuple[str, str]] | None = None

    def _failing_camera_ids(self) -> list[str]:
        with self._pool._lock:
            enabled = [cid for cid, cfg in self._pool.camera_configs.items() if cfg.get("enabled", True)]
        health = CameraHealthManager()
        return [cid for cid in enabled if health.get_health(cid).error_code in WATCHED_ERROR_CODES]

    def _snapshot_monikers(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (str(d.get("name", "")), str(d.get("device_path", ""))) for d in self._device_provider()
        )

    def tick(self) -> list[str]:
        """Run one poll; return camera ids a recovery retry was attempted for."""
        failing = self._failing_camera_ids()
        if not failing:
            self._baseline = None
            return []
        current = self._snapshot_monikers()
        previous, self._baseline = self._baseline, current
        if previous is None or not (current - previous):
            return []
        for camera_id in failing:
            try:
                self._retry_fn(self._pool, camera_id)
            except Exception as exc:
                logger.warning("Hardware attach recovery failed for camera '%s': %s", camera_id, exc)
        return failing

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
