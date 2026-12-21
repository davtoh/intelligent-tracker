#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Multi-View WebSocket Session Manager.

Manages one `/ws/multiview` connection: replace-set subscriptions, StreamManager
subscriber leases (`annotated=False`), frame-waiter wakeups, latest-frame-wins
binary delivery with `SEND_TIMEOUT` slow-client skipping, `source_status`
change detection, pause/resume, and clean shutdown-event teardown.
"""

import asyncio
import contextlib
import time
from typing import Any
import uuid

from fastapi import WebSocket, WebSocketDisconnect

from dashboard.services.multiview.limits import MultiviewLimits, get_multiview_limits
from dashboard.services.multiview.protocol import (
    ProtocolError,
    pack_frame,
    parse_control_message,
)
from dashboard.services.multiview.session_helpers import (
    _build_hello_payload,
    _rebind_stream_leases,
    _resolve_stream,
    get_active_session_count,
    handle_missing_stream,
    release_session_slot,
    resolve_camera_status,
    try_acquire_session_slot,
    update_subscription_tier,
)
from dashboard.services.multiview.telemetry_sender import MultiviewTelemetrySender

__all__ = [
    "MultiviewSession",
    "get_active_session_count",
    "release_session_slot",
    "resolve_camera_status",
    "try_acquire_session_slot",
]


class MultiviewSession:
    """Async WebSocket session driving multiplexed camera thumbnail delivery."""

    def __init__(
        self,
        websocket: WebSocket,
        pool: Any = None,
        limits: MultiviewLimits | None = None,
        shutdown_event: asyncio.Event | None = None,
        session_id: str | None = None,
        stream_manager: Any = None,
    ) -> None:
        self._ws = websocket
        self._pool = pool
        self._stream_manager = stream_manager
        self._limits = limits or get_multiview_limits()
        self._shutdown_event = shutdown_event
        self._session_id = session_id or f"mv_{uuid.uuid4().hex[:12]}"
        self._active: dict[str, tuple[Any, int]] = {}
        self._desired: tuple[list[str], int, int] | None = None
        self._last_sent_seq: dict[str, int] = {}
        self._last_status: dict[str, str] = {}
        self._missing_since: dict[str, float] = {}
        self._restart_grace_s: float = float(getattr(self._limits, "restart_grace_s", 1.5))
        self._paused = False
        self._stopped = False
        self._slow_skips = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._frame_event: asyncio.Event | None = None
        self._send_lock: asyncio.Lock | None = None
        self._sender = MultiviewTelemetrySender()

    def _sub_id(self, camera_id: str) -> str:
        return f"{self._session_id}:{camera_id}"

    async def run(self) -> None:
        """Accept the WebSocket and run receive/send loops until disconnect or shutdown."""
        self._loop = asyncio.get_running_loop()
        self._frame_event = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._sender.bind_loop()
        await self._ws.accept()
        await self._send_json(_build_hello_payload(self._limits))

        tasks: set[asyncio.Task[Any]] = {
            asyncio.create_task(self._receive_loop()),
            asyncio.create_task(self._sender_loop()),
            asyncio.create_task(self._sender.writer_loop(self)),
        }
        shutdown_task: asyncio.Task[Any] | None = None
        if self._shutdown_event is not None:
            shutdown_task = asyncio.create_task(self._shutdown_event.wait())
            tasks.add(shutdown_task)

        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            self._stopped = True
            if shutdown_task is not None and shutdown_task in done:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        self._ws.close(code=1001, reason="Server shutting down"),
                        timeout=1.0,
                    )
            for task in pending:
                task.cancel()
            for task in pending:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(task, timeout=1.0)
        finally:
            self._stopped = True
            self._release_all_leases()

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._stopped or self._send_lock is None:
            return
        async with self._send_lock:
            try:
                await asyncio.wait_for(
                    self._ws.send_json(payload),
                    timeout=self._limits.send_timeout_s,
                )
            except (asyncio.TimeoutError, TimeoutError):
                self._slow_skips += 1
            except (WebSocketDisconnect, RuntimeError):
                pass

    async def _receive_loop(self) -> None:
        while not self._stopped:
            try:
                raw = await self._ws.receive_text()
            except (WebSocketDisconnect, RuntimeError):
                break
            try:
                msg = parse_control_message(raw, self._limits)
            except ProtocolError as exc:
                await self._send_json({"v": 1, "type": "error", "code": exc.code, "message": exc.message})
                continue
            await self._handle_control(msg)

    async def _handle_control(self, msg: dict[str, Any]) -> None:
        action = msg["action"]
        if action == "ping":
            await self._send_json({"v": 1, "type": "pong", "ts": time.time()})
        elif action == "unsubscribe_all":
            self._desired = None
            self._release_all_leases()
        elif action == "pause":
            self._paused = True
            self._release_all_leases()
        elif action == "resume":
            self._paused = False
            if self._desired is not None:
                cams, fps, width = self._desired
                self._apply_subscriptions(cams, fps, width)
        elif action == "subscribe":
            cams = msg["cameras"]
            fps = msg["max_fps"]
            width = msg["max_width"]
            self._desired = (cams, fps, width)
            accepted, rejected = self._apply_subscriptions(cams, fps, width)
            await self._send_json({
                "v": 1,
                "type": "subscribed",
                "accepted": accepted,
                "rejected": rejected,
                "layout": msg["layout"],
                "fps": fps,
                "width": width,
            })

    def _apply_subscriptions(self, cameras: list[str], fps: int, width: int) -> tuple[list[str], dict[str, str]]:
        """Replace active subscriptions with ``cameras`` and update thumbnail/subscriber leases."""
        target = set(cameras)
        for cam_id in list(self._active):
            if cam_id not in target:
                self._release_camera(cam_id)

        accepted: list[str] = []
        rejected: dict[str, str] = {}
        for cam_id in cameras:
            mgr, reason = _resolve_stream(cam_id, self._pool, self._stream_manager)
            if mgr is None:
                rejected[cam_id] = reason
                continue
            accepted.append(cam_id)
            if self._paused:
                continue
            tier = width
            cache = getattr(mgr, "thumbnail_cache", None)
            if cache is not None:
                tier = cache.acquire_lease(self._session_id, width, fps)
            update_subscription_tier(self, cam_id, mgr, tier)

        if self._frame_event is not None and not self._paused:
            self._frame_event.set()
        return accepted, rejected

    def _release_camera(self, cam_id: str) -> None:
        entry = self._active.pop(cam_id, None)
        self._last_sent_seq.pop(cam_id, None)
        self._missing_since.pop(cam_id, None)
        self._sender.clear_camera(cam_id)
        if entry is None:
            return
        mgr, _tier = entry
        cache = getattr(mgr, "thumbnail_cache", None)
        if cache is not None:
            cache.release_lease(self._session_id)
        if self._loop is not None and self._frame_event is not None:
            with contextlib.suppress(Exception):
                mgr.unregister_frame_waiter(self._loop, self._frame_event)
        with contextlib.suppress(Exception):
            mgr.remove_subscriber(self._sub_id(cam_id))

    def _release_all_leases(self) -> None:
        for cam_id in list(self._active):
            self._release_camera(cam_id)

    async def _sender_loop(self) -> None:
        assert self._frame_event is not None
        while not self._stopped:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._frame_event.wait(), timeout=1.0)
            self._frame_event.clear()
            if self._stopped or self._paused:
                continue
            for cam_id, (mgr, tier) in list(self._active.items()):
                await self._flush_camera(cam_id, mgr, tier)

    async def _flush_camera(self, cam_id: str, mgr: Any, tier: int) -> None:
        """Emit status/rebind updates, throttled telemetry, and latest unseen thumbnail."""
        if cam_id not in self._active:
            return
        resolved, _ = _resolve_stream(cam_id, self._pool, self._stream_manager)
        if cam_id not in self._active:
            return
        if resolved is None:
            handle_missing_stream(self, cam_id)
            return
        self._missing_since.pop(cam_id, None)

        rebound = resolved is not mgr
        if rebound:
            mgr = _rebind_stream_leases(self, cam_id, mgr, resolved)
            tier = self._active[cam_id][1]
        with contextlib.suppress(Exception):
            mgr.heartbeat_subscriber(self._sub_id(cam_id))

        status = resolve_camera_status(cam_id, mgr, self._pool)
        if rebound or status != self._last_status.get(cam_id):
            self._last_status[cam_id] = status
            self._sender.enqueue_json({
                "v": 1, "type": "source_status", "camera_id": cam_id,
                "status": status, "reason": "rebound" if rebound else "",
            })

        cache = getattr(mgr, "thumbnail_cache", None)
        slot = cache.get_latest(tier) if cache is not None else None
        if slot is None or slot.seq == self._last_sent_seq.get(cam_id) or self._sender.has_seq(cam_id, slot.seq):
            return
        self._sender.enqueue_frame(cam_id, slot.seq, pack_frame(cam_id, slot.seq, slot.ts_ms, slot.data))
        self._sender.maybe_enqueue_telemetry(cam_id, mgr, seq=slot.seq)
