#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Stream Subscriber Registry Service.
Manages viewer leases, TTL-based eviction, WebSocket push distribution,
and deep video source hibernation callbacks.
"""

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional
import uuid

logger = logging.getLogger(__name__)
WS_CLOSE_SENTINEL: Dict[str, Any] = {"__ws_close__": True, "code": 1012, "reason": "Stream restarted or stopped"}


def _prune_expired_and_count(registry: "StreamSubscriberRegistry") -> int:
    """Prune expired subscriber leases (caller must hold registry._lock) and return count."""
    now = time.monotonic()
    expired = [sid for sid, last_seen in registry._subscribers.items() if (now - last_seen) > registry.lease_ttl]
    for sid in expired:
        registry._subscribers.pop(sid, None)
        mode = registry._subscriber_modes.pop(sid, None)
        if mode is not None and len(registry._expired_modes) < 256:
            registry._expired_modes[sid] = mode
    return len(registry._subscribers) + len(registry._ws_subscribers)


class StreamSubscriberRegistry:
    """
    Self-healing leased subscriber registry for active camera streams.
    Tracks HTTP MJPEG viewers and WebSocket telemetry subscribers with
    time-to-live leases to prevent orphaned stream processing.
    """

    def __init__(
        self,
        resume_callback: Optional[Callable[[], None]] = None,
        lease_ttl: float = 3.0,
    ) -> None:
        self._subscribers: Dict[str, float] = {}
        self._subscriber_modes: Dict[str, Any] = {}
        self._expired_modes: Dict[str, Any] = {}
        self._ws_subscribers: List[Any] = []
        self._lock = threading.Lock()
        self.is_hibernating: bool = False
        self.resume_callback = resume_callback
        self.lease_ttl = lease_ttl

    def add_subscriber(
        self, sub_id: Optional[str] = None, annotated: bool = True, *, thumbnail_only: bool = False,
    ) -> str:
        """Register an active client subscriber (MJPEG, WS, or thumbnail-only lease)."""
        token = str(sub_id) if sub_id else uuid.uuid4().hex
        now = time.monotonic()
        with self._lock:
            self._subscribers[token] = now
            self._subscriber_modes[token] = "thumbnail" if thumbnail_only else bool(annotated)
            self._expired_modes.pop(token, None)

        if self.resume_callback is not None:
            try:
                self.resume_callback()
            except Exception as e:
                logger.debug("Subscriber resume callback failed: %s", e)
        return token

    def heartbeat_subscriber(self, sub_id: str) -> None:
        """Update last-seen timestamp, or re-register an expired active viewer lease."""
        should_resume = False
        with self._lock:
            if sub_id in self._subscribers:
                self._subscribers[sub_id] = time.monotonic()
            elif sub_id in self._expired_modes:
                self._subscribers[sub_id] = time.monotonic()
                self._subscriber_modes[sub_id] = self._expired_modes.pop(sub_id)
                should_resume = True
        if should_resume and self.resume_callback is not None:
            try:
                self.resume_callback()
            except Exception as e:
                logger.debug("Heartbeat resume callback failed: %s", e)

    def remove_subscriber(self, sub_id: Optional[str] = None) -> int:
        """Unregister an active client subscriber by token or pop one."""
        with self._lock:
            if sub_id:
                key = str(sub_id)
                self._subscribers.pop(key, None)
                self._subscriber_modes.pop(key, None)
                self._expired_modes.pop(key, None)
            elif self._subscribers:
                key = next(iter(self._subscribers))
                self._subscribers.pop(key, None)
                self._subscriber_modes.pop(key, None)
                self._expired_modes.pop(key, None)
            return _prune_expired_and_count(self)

    @property
    def subscriber_count(self) -> int:
        """Current number of active, non-expired subscribers."""
        with self._lock:
            return _prune_expired_and_count(self)

    @property
    def has_raw_subscribers(self) -> bool:
        """Return True when at least one non-expired raw MJPEG subscriber is active."""
        with self._lock:
            _prune_expired_and_count(self)
            return any(mode is False for mode in self._subscriber_modes.values())

    @property
    def has_annotated_subscribers(self) -> bool:
        """Return True when at least one non-expired annotated MJPEG subscriber is active."""
        with self._lock:
            _prune_expired_and_count(self)
            return any(mode is True for mode in self._subscriber_modes.values())

    def register_ws_subscriber(self, sub: Any) -> None:
        """Register an active WebSocket subscriber queue."""
        with self._lock:
            if sub not in self._ws_subscribers:
                self._ws_subscribers.append(sub)

        if self.resume_callback is not None:
            try:
                self.resume_callback()
            except Exception as e:
                logger.debug("WebSocket resume callback failed: %s", e)

    def unregister_ws_subscriber(self, sub: Any) -> None:
        """Unregister an active WebSocket subscriber."""
        with self._lock:
            if sub in self._ws_subscribers:
                self._ws_subscribers.remove(sub)

    def close_ws_subscribers(self, *, code: int = 1012, reason: str = "Stream stopped") -> int:
        """Notify and clear all active WebSocket listeners without holding locks across sends."""
        with self._lock:
            subs = list(self._ws_subscribers)
            self._ws_subscribers.clear()
        sentinel = {"__ws_close__": True, "code": int(code), "reason": str(reason)}
        for sub in subs:
            try:
                if hasattr(sub, "put_nowait"):
                    sub.put_nowait(sentinel)
                elif callable(sub):
                    sub(sentinel)
            except Exception:
                pass
        return len(subs)

    def broadcast_telemetry(self, telemetry: Dict[str, Any]) -> None:
        """Distribute telemetry to registered async queues, pruning dead subscribers."""
        with self._lock:
            subs = list(self._ws_subscribers)
        dead = []
        for sub in subs:
            try:
                if hasattr(sub, "put_nowait"):
                    sub.put_nowait(telemetry)
                elif callable(sub):
                    sub(telemetry)
            except Exception:
                dead.append(sub)
        if dead:
            with self._lock:
                for d in dead:
                    if d in self._ws_subscribers:
                        self._ws_subscribers.remove(d)


class StreamSubscriberMixin:
    """Mixin delegating subscriber lifecycle and telemetry distribution to _subscriber_registry."""

    def add_subscriber(
        self, sub_id: Optional[str] = None, annotated: bool = True, *, thumbnail_only: bool = False,
    ) -> str:
        """Register an active client subscriber with a leased token."""
        return self._subscriber_registry.add_subscriber(
            sub_id, annotated=annotated, thumbnail_only=thumbnail_only,
        )

    def heartbeat_subscriber(self, sub_id: str) -> None:
        """Update last-seen timestamp for an active leased subscriber."""
        self._subscriber_registry.heartbeat_subscriber(sub_id)

    def remove_subscriber(self, sub_id: Optional[str] = None) -> int:
        """Unregister an active client subscriber by token or pop one."""
        return self._subscriber_registry.remove_subscriber(sub_id)

    def _active_subscriber_count_unlocked(self) -> int:
        """Internal helper to prune expired subscriber leases and count active viewers."""
        return _prune_expired_and_count(self._subscriber_registry)

    @property
    def subscriber_count(self) -> int:
        """Current number of active, non-expired subscribers."""
        return self._subscriber_registry.subscriber_count

    @property
    def has_raw_subscribers(self) -> bool:
        """Return True when at least one non-expired raw MJPEG subscriber is active."""
        return self._subscriber_registry.has_raw_subscribers

    @property
    def has_annotated_subscribers(self) -> bool:
        """Return True when at least one non-expired annotated MJPEG subscriber is active."""
        return self._subscriber_registry.has_annotated_subscribers

    @property
    def is_hibernating(self) -> bool:
        """Returns True if the stream is currently hibernating due to zero subscribers."""
        return self._subscriber_registry.is_hibernating

    @is_hibernating.setter
    def is_hibernating(self, val: bool) -> None:
        self._subscriber_registry.is_hibernating = bool(val)

    _is_hibernating = is_hibernating

    def register_ws_subscriber(self, sub: Any) -> None:
        """Register an active WebSocket subscriber queue."""
        self._subscriber_registry.register_ws_subscriber(sub)

    def unregister_ws_subscriber(self, sub: Any) -> None:
        """Unregister an active WebSocket subscriber."""
        self._subscriber_registry.unregister_ws_subscriber(sub)

    def close_ws_subscribers(self, *, code: int = 1012, reason: str = "Stream stopped") -> int:
        """Notify and clear all active WebSocket telemetry listeners."""
        return self._subscriber_registry.close_ws_subscribers(code=code, reason=reason)

    def _broadcast_telemetry(self, telemetry: Dict[str, Any]) -> None:
        """Distribute telemetry to registered async queues."""
        self._subscriber_registry.broadcast_telemetry(telemetry)
