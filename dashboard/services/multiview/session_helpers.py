#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Multi-View Session Helpers.

Extracted session-slot accounting, stream resolution, tier-switch reset,
and stream-restart grace-window helpers keeping `session.py <= 349L`.
"""

import contextlib
import threading
import time
from typing import Any

from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.multiview.limits import MultiviewLimits
from dashboard.services.multiview.protocol import PROTOCOL_VERSION

_session_lock = threading.Lock()
_active_sessions = 0


def try_acquire_session_slot(max_sessions: int) -> bool:
    """Atomically reserve a concurrent session slot if below ``max_sessions``."""
    global _active_sessions
    with _session_lock:
        if _active_sessions >= max(0, int(max_sessions)):
            return False
        _active_sessions += 1
        return True


def release_session_slot() -> None:
    """Release a previously acquired concurrent session slot."""
    global _active_sessions
    with _session_lock:
        if _active_sessions > 0:
            _active_sessions -= 1


def get_active_session_count() -> int:
    """Return current number of active multiview WebSocket sessions."""
    with _session_lock:
        return _active_sessions


def resolve_camera_status(camera_id: str, mgr: Any, pool: Any = None) -> str:
    """Resolve canonical multiview status for ``camera_id``."""
    if pool is not None:
        cfg = getattr(pool, "camera_configs", {}).get(camera_id)
        if isinstance(cfg, dict) and not cfg.get("enabled", True):
            return "disabled"
    if getattr(mgr, "is_hibernating", False):
        return "hibernating"
    health = CameraHealthManager().get_health(camera_id)
    if getattr(mgr, "_source_error", False) or health.status == "error":
        return "error"
    if health.status in ("reconnecting", "hibernating", "disabled", "offline"):
        return health.status
    if getattr(mgr, "is_running", False) or health.status == "online":
        return "online"
    return "offline"


def _resolve_stream(camera_id: str, pool: Any, stream_manager: Any) -> tuple[Any | None, str]:
    """Look up StreamManager for ``camera_id`` without aliasing primary_stream."""
    if pool is not None:
        mgr = pool.get_stream(camera_id)
        if mgr is not None:
            return mgr, ""
        cfg = getattr(pool, "camera_configs", {}).get(camera_id)
        if isinstance(cfg, dict) and not cfg.get("enabled", True):
            return None, "disabled"
        return None, "unknown_camera"
    if stream_manager is not None and getattr(stream_manager, "camera_id", None) == camera_id:
        return stream_manager, ""
    return None, "unknown_camera"


def _build_hello_payload(limits: MultiviewLimits) -> dict[str, Any]:
    """Construct the initial server->client ``hello`` control message."""
    return {
        "v": 1,
        "type": "hello",
        "protocol": PROTOCOL_VERSION,
        "limits": {
            "max_subscriptions": limits.max_subscriptions,
            "max_sessions": limits.max_sessions,
            "send_timeout_s": limits.send_timeout_s,
        },
        "layouts": {
            k: {"max_fps": v[0], "max_width": v[1]}
            for k, v in limits.layout_caps.items()
        },
    }


def _add_multiview_subscriber(mgr: Any, sub_id: str) -> None:
    """Register a thumbnail-only multiview lease without forcing full-res raw JPEG encodes."""
    try:
        mgr.add_subscriber(sub_id, annotated=False, thumbnail_only=True)
    except TypeError:
        mgr.add_subscriber(sub_id, annotated=False)


def _rebind_stream_leases(session: Any, cam_id: str, old_mgr: Any, new_mgr: Any) -> Any:
    """Migrate subscriber lease and frame waiter from a restarted StreamManager to ``new_mgr``."""
    width = session._desired[2] if session._desired else 640
    fps = session._desired[1] if session._desired else 15
    if getattr(old_mgr, "thumbnail_cache", None) is not None:
        old_mgr.thumbnail_cache.release_lease(session._session_id)
    if session._loop is not None and session._frame_event is not None:
        with contextlib.suppress(Exception):
            old_mgr.unregister_frame_waiter(session._loop, session._frame_event)
    with contextlib.suppress(Exception):
        old_mgr.remove_subscriber(session._sub_id(cam_id))
    tier = width
    if getattr(new_mgr, "thumbnail_cache", None) is not None:
        tier = new_mgr.thumbnail_cache.acquire_lease(session._session_id, width, fps)
    _add_multiview_subscriber(new_mgr, session._sub_id(cam_id))
    if session._loop is not None and session._frame_event is not None:
        new_mgr.register_frame_waiter(session._loop, session._frame_event)
    session._active[cam_id] = (new_mgr, tier)
    session._last_sent_seq.pop(cam_id, None)
    session._sender.clear_camera(cam_id)
    return new_mgr


def update_subscription_tier(session: Any, cam_id: str, mgr: Any, tier: int) -> None:
    """Update active subscription tier, resetting sent-seq cache when the tier changes."""
    prev_entry = session._active.get(cam_id)
    if prev_entry is None:
        _add_multiview_subscriber(mgr, session._sub_id(cam_id))
        if session._loop is not None and session._frame_event is not None:
            mgr.register_frame_waiter(session._loop, session._frame_event)
    elif prev_entry[1] != tier:
        session._last_sent_seq.pop(cam_id, None)
        session._sender.clear_camera(cam_id)
    session._active[cam_id] = (mgr, tier)


def is_camera_restart_candidate(pool: Any, cam_id: str) -> bool:
    """Return True when ``cam_id`` is still configured & enabled (transient restart)."""
    if pool is None:
        return False
    configs = getattr(pool, "camera_configs", None)
    if not isinstance(configs, dict):
        return False
    cfg = configs.get(cam_id)
    return isinstance(cfg, dict) and bool(cfg.get("enabled", True))


def handle_missing_stream(session: Any, cam_id: str) -> bool:
    """Apply a brief restart grace window before emitting ``offline/removed`` and releasing.

    Returns True when the camera is still within its restart grace window (caller should
    keep the subscription alive and retry on the next tick).
    """
    grace_s = float(getattr(session, "_restart_grace_s", 1.5) or 0.0)
    if grace_s > 0.0 and is_camera_restart_candidate(session._pool, cam_id):
        now = time.monotonic()
        first_missing = session._missing_since.get(cam_id)
        if first_missing is None:
            session._missing_since[cam_id] = now
            return True
        if (now - first_missing) < grace_s:
            return True
    session._missing_since.pop(cam_id, None)
    if session._last_status.get(cam_id) != "offline":
        session._last_status[cam_id] = "offline"
        session._sender.enqueue_json({
            "v": 1,
            "type": "source_status",
            "camera_id": cam_id,
            "status": "offline",
            "reason": "removed",
        })
    session._release_camera(cam_id)
    return False
