#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Video Streaming & Telemetry WebSockets Router.

Provides real-time MJPEG live streaming and bi-directional WebSocket telemetry
channels with low-latency disconnect detection and viewer session management.
"""

import asyncio
import logging
import time
import uuid

from fastapi import APIRouter, HTTPException, Request, WebSocket

from dashboard.dependencies import (
    get_active_stream_manager,
    get_shutdown_event,
    is_shutting_down,
)
from dashboard.services.auth_middleware import (
    authenticate_websocket_ctx,
    is_websocket_view_allowed,
)
from dashboard.services.auth_service import Role
from dashboard.services.security_config import authorize_websocket

logger = logging.getLogger("intelligent_tracker.dashboard.routers.streaming")

router = APIRouter(tags=["Streaming"])


def _is_manager_stopped(mgr) -> bool:
    """Return True when the bound StreamManager has stopped or signaled teardown."""
    if mgr is None:
        return False
    stop_evt = getattr(mgr, "_stop_event", None)
    if stop_evt is not None and stop_evt.is_set():
        return True
    return not getattr(mgr, "is_running", True)


async def _wait_for_frame_or_shutdown(
    frame_event: asyncio.Event,
    shutdown_evt: asyncio.Event,
    timeout: float = 1.5,
    mgr=None,
) -> bool:
    """Wait for a new frame, shutdown signal, stream stop, or timeout without task-pair churn."""
    if shutdown_evt.is_set() or is_shutting_down() or _is_manager_stopped(mgr):
        return True
    if frame_event.is_set():
        return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, float(timeout))
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0.0:
            return shutdown_evt.is_set() or is_shutting_down() or _is_manager_stopped(mgr)
        try:
            await asyncio.wait_for(frame_event.wait(), timeout=min(remaining, 0.1))
            return shutdown_evt.is_set() or is_shutting_down() or _is_manager_stopped(mgr)
        except asyncio.TimeoutError:
            if shutdown_evt.is_set() or is_shutting_down() or _is_manager_stopped(mgr):
                return True


async def _stream_frame_generator(
    mgr,
    sub_id: str,
    request: Request,
    annotated: bool = True,
):
    """Yield multipart MJPEG frame chunks while client remains connected."""
    mgr.add_subscriber(sub_id, annotated=annotated)
    shutdown_evt = get_shutdown_event()
    loop = asyncio.get_running_loop()
    frame_event = asyncio.Event()
    register_waiter = getattr(mgr, "register_frame_waiter", None)
    unregister_waiter = getattr(mgr, "unregister_frame_waiter", None)
    if callable(register_waiter):
        register_waiter(loop, frame_event)
    try:
        while not is_shutting_down() and not shutdown_evt.is_set() and not _is_manager_stopped(mgr):
            if await request.is_disconnected():
                break
            mgr.heartbeat_subscriber(sub_id)
            frame_event.clear()
            jpeg_bytes = mgr.get_latest_frame_jpeg(annotated=annotated)
            if jpeg_bytes:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg_bytes + b"\r\n"
            if await _wait_for_frame_or_shutdown(frame_event, shutdown_evt, timeout=1.5, mgr=mgr):
                break
    except (asyncio.CancelledError, GeneratorExit):
        pass
    finally:
        if callable(unregister_waiter):
            unregister_waiter(loop, frame_event)
        mgr.remove_subscriber(sub_id)


@router.get("/stream/{camera_id}")
async def get_live_stream(camera_id: str, request: Request, annotated: bool = True):
    """Live MJPEG video streaming endpoint for a specific camera channel."""
    from fastapi.responses import StreamingResponse

    mgr = get_active_stream_manager(camera_id, conn=request)
    if not mgr:
        raise HTTPException(
            status_code=503,
            detail=f"Stream for camera '{camera_id}' not initialized",
        )
    sub_id = uuid.uuid4().hex
    return StreamingResponse(
        _stream_frame_generator(mgr, sub_id, request, annotated=annotated),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


async def _run_ws_sender(websocket: WebSocket, queue: asyncio.Queue) -> None:
    """Forward queued telemetry payloads to connected WebSocket client."""
    try:
        while True:
            data = await queue.get()
            await websocket.send_json(data)
    except Exception:
        pass


async def _run_ws_receiver(websocket: WebSocket, mgr, role: Role = Role.VIEW) -> None:
    """Handle incoming client commands (e.g. heatmap toggles, pings)."""
    try:
        while True:
            msg = await websocket.receive_json()
            action = msg.get("action")
            if action == "toggle_heatmap":
                if role != Role.ADMIN:
                    await websocket.send_json({
                        "type": "error",
                        "detail": "Admin privileges required",
                        "action": action,
                    })
                    continue
                res = mgr.toggle_heatmap()
                await websocket.send_json({"type": "heatmap_state", "enabled": res})
            elif action == "ping":
                await websocket.send_json({"type": "pong", "time": time.time()})
    except Exception:
        pass


async def _authorize_ws_connection(websocket: WebSocket):
    """Validate origin/token and RBAC view access; close socket and return None on deny."""
    allowed, reason = authorize_websocket(websocket)
    if not allowed:
        await websocket.close(code=1008, reason=reason)
        return None
    auth_ctx = authenticate_websocket_ctx(websocket)
    if not is_websocket_view_allowed(auth_ctx):
        await websocket.close(code=1008, reason="Authentication required")
        return None
    return auth_ctx


async def _run_ws_session(
    websocket: WebSocket, mgr, role: Role, queue: asyncio.Queue,
    stream_closed_evt: asyncio.Event, sync_listener,
) -> None:
    """Drive WS sender/receiver tasks until disconnect, server shutdown, or stream stop."""
    mgr.register_ws_subscriber(sync_listener)
    sender = asyncio.create_task(_run_ws_sender(websocket, queue))
    receiver = asyncio.create_task(_run_ws_receiver(websocket, mgr, role))
    shutdown_task = asyncio.create_task(get_shutdown_event().wait())
    closed_task = asyncio.create_task(stream_closed_evt.wait())
    try:
        done, pending = await asyncio.wait(
            [sender, receiver, shutdown_task, closed_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if closed_task in done and stream_closed_evt.is_set():
            try:
                await websocket.close(code=1012, reason="Stream restarted or stopped")
            except Exception:
                pass
    finally:
        shutdown_task.cancel()
        closed_task.cancel()
        mgr.unregister_ws_subscriber(sync_listener)


@router.websocket("/ws/{camera_id}")
async def websocket_telemetry_endpoint(websocket: WebSocket, camera_id: str):
    """WebSocket endpoint pushing real-time tracking, occupancy, and sighting telemetry."""
    auth_ctx = await _authorize_ws_connection(websocket)
    if auth_ctx is None:
        return
    await websocket.accept()
    mgr = get_active_stream_manager(camera_id, conn=websocket)
    if not mgr:
        await websocket.close(code=1013, reason="Service unavailable")
        return
    queue: asyncio.Queue = asyncio.Queue(maxsize=20)
    stream_closed_evt = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _enqueue_or_close(data):
        if isinstance(data, dict) and data.get("__ws_close__"):
            stream_closed_evt.set()
            return
        if not queue.full():
            queue.put_nowait(data)

    await _run_ws_session(
        websocket, mgr, auth_ctx.role, queue, stream_closed_evt,
        lambda data: loop.call_soon_threadsafe(_enqueue_or_close, data),
    )

