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

DEFAULT_CAMERA_PROBE_TIMEOUT_S = 15.0
DEFAULT_PROBE_RECOVERY_COOLDOWN_S = 30.0
_POLL_SLICE_S = 0.2
_HARDWARE_SOURCE_ALIASES = frozenset({"real", "auto", "physical", "hardware", "webcam"})
_ACTIVE_SCOPES = threading.local()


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


def get_probe_recovery_cooldown_s() -> float:
    """Resolve cooldown before clearing a stale wedged probe bucket (minimum 0.5s)."""
    raw = os.getenv("IT_CAMERA_PROBE_RECOVERY_COOLDOWN_S", "").strip()
    if raw:
        try:
            return max(0.5, float(raw))
        except ValueError:
            pass
    return DEFAULT_PROBE_RECOVERY_COOLDOWN_S


def _resolve_probe_scope(label: str, scope: str | None) -> str:
    """Map probe labels to isolated buckets: ``discover-usb``, explicit ``scope``, or ``hardware``."""
    if scope and scope.strip():
        return scope.strip()
    clean = (label or "camera").strip()
    if clean == "discover-usb":
        return "discover-usb"
    return "hardware"


def is_in_probe_scope(scope: str) -> bool:
    """Return True when the current thread is already running inside ``scope``."""
    active: set[str] | None = getattr(_ACTIVE_SCOPES, "names", None)
    return bool(active and scope in active)


def is_hardware_camera_source(raw_source: Any) -> bool:
    """Return True when raw_source targets a local hardware camera index or auto alias."""
    if isinstance(raw_source, bool):
        return False
    if isinstance(raw_source, int):
        return True
    s_str = str(raw_source).strip()
    return s_str.isdigit() or s_str.lower() in _HARDWARE_SOURCE_ALIASES


class CameraProbeGuard:
    """Bounds native camera probes per scope and clears stale wedged buckets automatically."""

    def __init__(self, recovery_cooldown_s: float | None = None) -> None:
        self._state_lock = threading.Lock()
        self._recovery_cooldown_s = recovery_cooldown_s
        self._wedged_by_scope: dict[str, tuple[threading.Thread, str, float]] = {}

    def _effective_cooldown_s(self) -> float:
        if self._recovery_cooldown_s is not None:
            return max(0.05, float(self._recovery_cooldown_s))
        return get_probe_recovery_cooldown_s()

    def _prune_stale_locked(self, now: float | None = None) -> None:
        """Clear wedged entries whose worker thread exited or exceeded recovery cooldown."""
        ts = time.monotonic() if now is None else now
        cooldown = self._effective_cooldown_s()
        stale = [
            key
            for key, (thread, _label, wedged_at) in self._wedged_by_scope.items()
            if (not thread.is_alive()) or ((ts - wedged_at) >= cooldown)
        ]
        for key in stale:
            self._wedged_by_scope.pop(key, None)

    def is_wedged(self, scope: str | None = None) -> bool:
        """Return True if the requested scope (or any scope when omitted) is actively wedged."""
        with self._state_lock:
            self._prune_stale_locked()
            if scope is not None:
                return _resolve_probe_scope(scope, scope) in self._wedged_by_scope
            return bool(self._wedged_by_scope)

    def reset(self, scope: str | None = None) -> None:
        """Clear tracked wedged-thread state for one scope or all scopes."""
        with self._state_lock:
            if scope is None:
                self._wedged_by_scope.clear()
            else:
                self._wedged_by_scope.pop(_resolve_probe_scope(scope, scope), None)

    def _check_not_wedged(self, label: str, scope_key: str) -> None:
        """Fail fast only when the same probe scope has an active wedged driver thread."""
        with self._state_lock:
            self._prune_stale_locked()
            entry = self._wedged_by_scope.get(scope_key)
            if entry is not None:
                _thread, wedged_label, _wedged_at = entry
                raise CameraProbeTimeoutError(
                    f"Camera hardware probe skipped for '{label}': previous driver probe "
                    f"('{wedged_label}') in scope '{scope_key}' is still blocked in the OS video driver "
                    f"(DirectShow/MSMF). Close conflicting camera apps or wait for recovery cooldown."
                )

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

    def _spawn_scoped_worker(
        self,
        fn: Callable[..., T],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        label: str,
        scope_key: str,
    ) -> tuple[threading.Thread, threading.Event, dict[str, Any]]:
        done = threading.Event()
        outcome: dict[str, Any] = {}

        def _worker() -> None:
            active: set[str] | None = getattr(_ACTIVE_SCOPES, "names", None)
            if active is None:
                active = set()
                _ACTIVE_SCOPES.names = active
            active.add(scope_key)
            try:
                outcome["value"] = fn(*args, **kwargs)
            except Exception as exc:
                outcome["error"] = exc
            finally:
                active.discard(scope_key)
                done.set()

        thread = threading.Thread(target=_worker, name=f"cam-probe-{label}", daemon=True)
        thread.start()
        return thread, done, outcome

    def run(
        self,
        fn: Callable[..., T],
        *args: Any,
        timeout_s: float | None = None,
        label: str = "camera",
        scope: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
        **kwargs: Any,
    ) -> T:
        """Run fn(*args, **kwargs) in a daemon thread with a scoped interruptible timeout."""
        scope_key = _resolve_probe_scope(label, scope)
        if is_in_probe_scope(scope_key):
            return fn(*args, **kwargs)
        self._check_not_wedged(label, scope_key)
        eff_timeout = max(0.05, timeout_s) if timeout_s is not None else get_camera_probe_timeout_s()
        thread, done, outcome = self._spawn_scoped_worker(fn, args, kwargs, label, scope_key)
        if not self._wait_interruptible(done, eff_timeout, label, cancel_check):
            with self._state_lock:
                self._wedged_by_scope[scope_key] = (thread, label, time.monotonic())
            raise CameraProbeTimeoutError(
                f"Camera hardware probe timed out after {eff_timeout:.1f}s for '{label}' "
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
    scope: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    **kwargs: Any,
) -> T:
    """Execute a hardware camera probe using the process-wide CameraProbeGuard."""
    return _DEFAULT_GUARD.run(
        fn, *args, timeout_s=timeout_s, label=label, scope=scope, cancel_check=cancel_check, **kwargs
    )


def reset_camera_probe_guard(scope: str | None = None) -> None:
    """Reset the process-wide CameraProbeGuard state (intended for unit tests)."""
    _DEFAULT_GUARD.reset(scope=scope)
