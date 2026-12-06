#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Bounded Hardware Camera Probe Guard.

Executes native OS camera probes (DirectShow / Media Foundation / V4L2) inside a
daemon worker thread with an interruptible monotonic deadline so a wedged driver
or GPU/WDDM stall never freezes server startup or blocks Ctrl+C shutdown.
"""

import os
import threading
import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")

DEFAULT_CAMERA_PROBE_TIMEOUT_S = 8.0
_POLL_SLICE_S = 0.2
_HARDWARE_SOURCE_ALIASES = frozenset({"real", "auto", "physical", "hardware", "webcam"})


class CameraProbeTimeoutError(TimeoutError):
    """Raised when a hardware camera probe exceeds its deadline or is cancelled."""


def get_camera_probe_timeout_s() -> float:
    """Resolve configured camera hardware probe timeout in seconds (minimum 0.5s)."""
    raw = os.getenv("IT_CAMERA_PROBE_TIMEOUT_S", "").strip()
    if raw:
        try:
            return max(0.5, float(raw))
        except ValueError:
            pass
    return DEFAULT_CAMERA_PROBE_TIMEOUT_S


def is_hardware_camera_source(raw_source: Any) -> bool:
    """Return True when raw_source targets a local hardware camera index or auto alias."""
    if isinstance(raw_source, bool):
        return False
    if isinstance(raw_source, int):
        return True
    s_str = str(raw_source).strip()
    return s_str.isdigit() or s_str.lower() in _HARDWARE_SOURCE_ALIASES


class CameraProbeGuard:
    """Bounds native camera probes and fails fast if an earlier probe thread is wedged."""

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._wedged_thread: threading.Thread | None = None
        self._wedged_label: str = ""

    def is_wedged(self) -> bool:
        """Return True if a previously timed-out probe thread is still stuck in the driver."""
        with self._state_lock:
            if self._wedged_thread is not None and self._wedged_thread.is_alive():
                return True
            self._wedged_thread = None
            self._wedged_label = ""
            return False

    def reset(self) -> None:
        """Clear tracked wedged-thread state (intended for unit tests)."""
        with self._state_lock:
            self._wedged_thread = None
            self._wedged_label = ""

    def _check_not_wedged(self, label: str) -> None:
        """Fail fast if a previous timed-out probe thread is still stuck in the driver."""
        with self._state_lock:
            if self._wedged_thread is not None and self._wedged_thread.is_alive():
                raise CameraProbeTimeoutError(
                    f"Camera hardware probe skipped for '{label}': previous driver probe "
                    f"('{self._wedged_label}') is still blocked in the OS video driver "
                    f"(DirectShow/MSMF). Close conflicting camera apps or restart the server."
                )
            self._wedged_thread = None
            self._wedged_label = ""

    def _wait_interruptible(
        self,
        done: threading.Event,
        timeout_s: float,
        label: str,
        cancel_check: Callable[[], bool] | None,
    ) -> bool:
        """Wait for done event in short slices so Ctrl+C / shutdown cancels immediately."""
        deadline = time.monotonic() + timeout_s
        while not done.is_set():
            if cancel_check is not None and cancel_check():
                raise CameraProbeTimeoutError(
                    f"Camera hardware probe cancelled during shutdown for '{label}'."
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return False
            done.wait(timeout=min(_POLL_SLICE_S, remaining))
        return True

    def run(
        self,
        fn: Callable[..., T],
        *args: Any,
        timeout_s: float | None = None,
        label: str = "camera",
        cancel_check: Callable[[], bool] | None = None,
        **kwargs: Any,
    ) -> T:
        """Run fn(*args, **kwargs) in a daemon thread with an interruptible timeout."""
        self._check_not_wedged(label)
        effective_timeout = max(0.05, timeout_s) if timeout_s is not None else get_camera_probe_timeout_s()
        done = threading.Event()
        outcome: dict[str, Any] = {}

        def _worker() -> None:
            try:
                outcome["value"] = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=_worker, name=f"cam-probe-{label}", daemon=True)
        thread.start()

        if not self._wait_interruptible(done, effective_timeout, label, cancel_check):
            with self._state_lock:
                self._wedged_thread = thread
                self._wedged_label = label
            raise CameraProbeTimeoutError(
                f"Camera hardware probe timed out after {effective_timeout:.1f}s for '{label}' "
                f"(Windows DirectShow/MSMF driver lock or high GPU load). Registered offline so "
                f"startup can continue; press Ctrl+C to exit or retry from Cameras Manager."
            )

        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]


_DEFAULT_GUARD = CameraProbeGuard()


def run_bounded_camera_probe(
    fn: Callable[..., T],
    *args: Any,
    timeout_s: float | None = None,
    label: str = "camera",
    cancel_check: Callable[[], bool] | None = None,
    **kwargs: Any,
) -> T:
    """Execute a hardware camera probe using the process-wide CameraProbeGuard."""
    return _DEFAULT_GUARD.run(
        fn, *args, timeout_s=timeout_s, label=label, cancel_check=cancel_check, **kwargs
    )


def reset_camera_probe_guard() -> None:
    """Reset the process-wide CameraProbeGuard state (intended for unit tests)."""
    _DEFAULT_GUARD.reset()
