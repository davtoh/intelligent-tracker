"""Non-blocking RTSP/network camera recovery watcher (OBS-178).

Polls TCP reachability (never ``cv2.VideoCapture``) for enabled network cameras
stuck in ``RTSP_TIMEOUT`` / ``NO_FRAMES_DECODED`` outside ``pool._lock`` with
bounded exponential backoff, resetting backoff immediately after a detected
OS sleep/suspend monotonic clock jump.
"""

from collections.abc import Callable
import logging
import os
import socket
import threading
import time
from typing import Any
from urllib.parse import urlparse
import weakref

from dashboard.services.camera_diagnostics import CameraHealthManager
from intelligent_tracker.video.uri_redaction import is_network_uri

logger = logging.getLogger("intelligent_tracker.dashboard.services.rtsp_recovery_watcher")

WATCHED_RTSP_ERROR_CODES = frozenset({"RTSP_TIMEOUT", "NO_FRAMES_DECODED"})
DEFAULT_POLL_S = 5.0
DEFAULT_BASE_BACKOFF_S = 3.0
DEFAULT_MAX_BACKOFF_S = 60.0
DEFAULT_MAX_RETRIES = 6
DEFAULT_RECOVERY_GRACE_S = 60.0
DEFAULT_SLEEP_JUMP_S = 20.0
DEFAULT_TCP_TIMEOUT_S = 1.5
_SCHEME_PORTS = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}


def _env_float(name: str, default: float, min_val: float = 0.05) -> float:
    try:
        raw = os.getenv(name, "").strip()
        return max(min_val, float(raw)) if raw else default
    except ValueError:
        return default


def parse_network_endpoint(source: Any) -> tuple[str, int] | None:
    """Extract ``(host, port)`` from an RTSP/HTTP camera URI without logging credentials."""
    if not is_network_uri(source):
        return None
    try:
        parsed = urlparse(str(source).strip())
        host = parsed.hostname
        if not host:
            return None
        port = parsed.port or _SCHEME_PORTS.get(parsed.scheme.lower(), 554)
        return host, int(port)
    except ValueError:
        return None


def default_tcp_probe(source: Any, timeout_s: float = DEFAULT_TCP_TIMEOUT_S) -> bool:
    """Probe network camera host/port reachability via a bounded TCP connect."""
    endpoint = parse_network_endpoint(source)
    if endpoint is None:
        return False
    host, port = endpoint
    try:
        with socket.create_connection((host, port), timeout=max(0.1, float(timeout_s))):
            return True
    except OSError:
        return False


def _default_retry(pool: Any, camera_id: str) -> dict[str, Any]:
    from dashboard.services.camera_source_bootstrap import retry_camera_connection

    return retry_camera_connection(pool, camera_id)


def _get_pool_stream(pool: Any, camera_id: str) -> Any | None:
    get_stream = getattr(pool, "get_stream", None)
    return get_stream(camera_id) if callable(get_stream) else None


def _read_telemetry_frame_count(stream_mgr: Any) -> int:
    telemetry = getattr(stream_mgr, "_latest_telemetry", None)
    if not isinstance(telemetry, dict):
        return 0
    fc = telemetry.get("frame_count")
    return fc if isinstance(fc, int) and not isinstance(fc, bool) else 0


def _snapshot_stream_state(pool: Any, camera_id: str) -> tuple[Any | None, int]:
    mgr = _get_pool_stream(pool, camera_id)
    if mgr is None:
        return None, 0
    try:
        ref = weakref.ref(mgr)
    except TypeError:
        ref = None
    return ref, _read_telemetry_frame_count(mgr)


class RtspRecoveryWatcher:
    """Background exponential-backoff watcher for network/RTSP camera recovery."""

    def __init__(
        self,
        pool: Any,
        poll_s: float | None = None,
        probe_fn: Callable[[Any], bool] | None = None,
        retry_fn: Callable[[Any, str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        base_backoff_s: float = DEFAULT_BASE_BACKOFF_S,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
        sleep_jump_s: float = DEFAULT_SLEEP_JUMP_S,
        recovery_grace_s: float = DEFAULT_RECOVERY_GRACE_S,
    ) -> None:
        self._pool = pool
        self._poll_s = _env_float("IT_RTSP_RECOVERY_POLL_S", DEFAULT_POLL_S, 0.5) if poll_s is None else max(0.01, float(poll_s))
        self._probe_fn = probe_fn or default_tcp_probe
        self._retry_fn = retry_fn or _default_retry
        self._clock = clock
        self._base_backoff_s = max(0.0, float(base_backoff_s))
        self._max_backoff_s = max(self._base_backoff_s, float(max_backoff_s))
        self._max_retries = max(1, int(max_retries))
        self._sleep_jump_s = max(1.0, float(sleep_jump_s))
        self._recovery_grace_s = max(0.0, float(recovery_grace_s))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._backoff: dict[str, tuple[int, float]] = {}
        self._pending_recovery: dict[str, tuple[float, Any | None, int]] = {}
        self._last_tick_mono: float | None = None

    def _is_recovery_confirmed(self, camera_id: str, health: Any, now_mono: float) -> bool:
        if getattr(health, "status", None) != "online":
            return False
        fps = getattr(health, "fps", 0.0)
        if isinstance(fps, (int, float)) and not isinstance(fps, bool) and fps > 0.0:
            return True
        retried_at, prev_ref, prev_fc = self._pending_recovery[camera_id]
        mgr = _get_pool_stream(self._pool, camera_id)
        if mgr is not None:
            is_new_mgr = prev_ref is None or prev_ref() is not mgr
            first_frame = getattr(getattr(mgr, "video_source", None), "_first_frame_read", None) is True
            cur_fc = _read_telemetry_frame_count(mgr)
            if (is_new_mgr and (first_frame or cur_fc > 0)) or (not is_new_mgr and cur_fc > prev_fc):
                return True
        return (now_mono - retried_at) >= self._recovery_grace_s

    def _snapshot_failing_network_cameras(self, now_mono: float) -> list[tuple[str, str]]:
        with self._pool._lock:
            candidates = [
                (cid, str(cfg.get("source", "")))
                for cid, cfg in self._pool.camera_configs.items()
                if cfg.get("enabled", True) and is_network_uri(cfg.get("source"))
            ]
        candidate_ids = {cid for cid, _ in candidates}
        health = CameraHealthManager()
        failing: list[tuple[str, str]] = []
        for cid, src in candidates:
            report = health.get_health(cid)
            if report.error_code in WATCHED_RTSP_ERROR_CODES:
                self._pending_recovery.pop(cid, None)
                failing.append((cid, src))
            elif cid in self._pending_recovery:
                if self._is_recovery_confirmed(cid, report, now_mono):
                    self._pending_recovery.pop(cid, None)
                    self._backoff.pop(cid, None)
            else:
                self._backoff.pop(cid, None)
        for cid in list(self._backoff):
            if cid not in candidate_ids:
                self._backoff.pop(cid, None)
        for cid in list(self._pending_recovery):
            if cid not in candidate_ids:
                self._pending_recovery.pop(cid, None)
        return failing

    def _schedule_backoff(self, camera_id: str, attempts: int, now_mono: float) -> None:
        delay = min(self._max_backoff_s, self._base_backoff_s * (2 ** min(attempts - 1, 6)))
        self._backoff[camera_id] = (attempts, now_mono + delay)

    def tick(self) -> list[str]:
        """Run one recovery poll outside ``pool._lock``; return retried camera IDs."""
        now_mono = self._clock()
        woke_from_sleep = (
            self._last_tick_mono is not None and (now_mono - self._last_tick_mono) >= self._sleep_jump_s
        )
        self._last_tick_mono = now_mono
        if woke_from_sleep:
            logger.info("Detected monotonic clock jump; resetting RTSP recovery backoff.")
            self._backoff.clear()
            self._pending_recovery.clear()
        failing = self._snapshot_failing_network_cameras(now_mono)
        if not failing:
            return []
        retried: list[str] = []
        for camera_id, source in failing:
            if self._stop_event.is_set():
                break
            attempts, next_at = self._backoff.get(camera_id, (0, 0.0))
            if attempts >= self._max_retries or (attempts > 0 and now_mono < next_at):
                continue
            reachable = False
            try:
                reachable = bool(self._probe_fn(source))
            except Exception as exc:
                logger.debug("RTSP probe error for camera '%s': %s", camera_id, exc)
            next_attempts = attempts + 1
            self._schedule_backoff(camera_id, next_attempts, now_mono)
            if not reachable:
                continue
            prev_ref, prev_fc = _snapshot_stream_state(self._pool, camera_id)
            try:
                self._retry_fn(self._pool, camera_id)
                self._pending_recovery[camera_id] = (now_mono, prev_ref, prev_fc)
                retried.append(camera_id)
            except Exception as exc:
                logger.warning("RTSP recovery retry failed for camera '%s': %s", camera_id, exc)
        return retried

    def _run(self) -> None:
        while not self._stop_event.wait(self._poll_s):
            try:
                self.tick()
            except Exception as exc:
                logger.debug("RtspRecoveryWatcher tick error: %s", exc)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive(): return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="RtspRecoveryWatcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive(): thread.join(timeout=timeout)
