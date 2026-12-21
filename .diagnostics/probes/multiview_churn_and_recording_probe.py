#!/usr/bin/env python3
"""Diagnostic Probe: multiview_churn_and_recording_probe.

Verifies Session 6 Step 1 multiview & DVR runtime seams in isolation:
1. 3x3 -> 1x1 -> 4x4 -> 2x2 subscription churn delivers frames at every tier transition
   even when source frame_seq has not advanced.
2. Slow-client WebSocket send_bytes timeout cancels cleanly without stalling or leaking _send_lock.
3. Stream-restart grace window suppresses transient offline/removed and expires cleanly after grace.
4. Wall-clock CFR DVR recording duration matches elapsed wall clock within ±10% under lagging input.
"""

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class _FakeThumbnailCache:
    """Deterministic multi-tier thumbnail cache returning a fixed-seq JPEG slot per tier."""

    def __init__(self, jpeg_bytes: bytes, seq: int = 10) -> None:
        self._jpeg = jpeg_bytes
        self._seq = seq
        self._leases: dict[str, int] = {}

    def acquire_lease(self, session_id: str, width: int, _fps: int) -> int:
        tier = 320 if width <= 320 else (480 if width <= 480 else (640 if width <= 640 else 1280))
        self._leases[session_id] = tier
        return tier

    def release_lease(self, session_id: str) -> None:
        self._leases.pop(session_id, None)

    def get_latest(self, _tier: int) -> Any:
        return SimpleNamespace(seq=self._seq, ts_ms=int(time.time() * 1000), data=self._jpeg)


class _StubStreamManager:
    """Minimal StreamManager stub supporting MultiviewSession leases and frame flushing."""

    def __init__(self, jpeg_bytes: bytes) -> None:
        self.thumbnail_cache = _FakeThumbnailCache(jpeg_bytes)
        self.is_running = True
        self.is_hibernating = False
        self.is_armed = True

    def add_subscriber(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def remove_subscriber(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def heartbeat_subscriber(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def register_frame_waiter(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def unregister_frame_waiter(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def get_latest_telemetry(self) -> dict[str, Any]:
        return {"status": "online", "priority_tier": "P1", "target_fps": 8.0, "armed": True}


class _CaptureWebSocket:
    """In-memory WebSocket capturing sent JSON and binary frames."""

    def __init__(self) -> None:
        self.json_messages: list[dict[str, Any]] = []
        self.binary_frames: list[bytes] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.json_messages.append(payload)

    async def send_bytes(self, data: bytes) -> None:
        self.binary_frames.append(data)


def _build_churn_session(cams: list[str]) -> tuple[Any, _CaptureWebSocket]:
    """Create an isolated MultiviewSession wired to stub streams and capture WS."""
    from dashboard.services.multiview.session import MultiviewSession

    streams = {cid: _StubStreamManager(b"\xff\xd8\xff\xd9" + cid.encode()) for cid in cams}
    pool = SimpleNamespace(
        camera_configs={cid: {"enabled": True} for cid in cams},
        get_stream=lambda cid: streams.get(cid),
    )
    ws = _CaptureWebSocket()
    session = MultiviewSession(ws, pool=pool, session_id="churn_probe")
    session._loop = asyncio.get_running_loop()
    session._frame_event = asyncio.Event()
    session._send_lock = asyncio.Lock()
    session._sender.bind_loop()
    return session, ws


async def _check_subscription_churn(failures: list[str]) -> dict[str, Any]:
    """Verify 3x3 -> 1x1 -> 4x4 -> 2x2 subscription churn delivers frames on every transition."""
    from dashboard.services.multiview.telemetry_sender import _send_frame_without_cancel

    cams = ["cam_01", "cam_02", "cam_03", "cam_04"]
    session, ws = _build_churn_session(cams)
    transitions = [
        ("3x3", cams, 480),
        ("1x1", ["cam_01"], 1280),
        ("4x4", cams, 320),
        ("2x2", ["cam_01", "cam_02"], 640),
    ]
    delivered: dict[str, int] = {}
    try:
        for layout, target_cams, width in transitions:
            before = len(ws.binary_frames)
            await session._handle_control({
                "action": "subscribe", "layout": layout,
                "cameras": target_cams, "max_fps": 10, "max_width": width,
            })
            for cid, (mgr, tier) in list(session._active.items()):
                await session._flush_camera(cid, mgr, tier)
            for cid, (seq, payload) in list(session._sender._pending_frames.items()):
                await _send_frame_without_cancel(session, cid, seq, payload)
            session._sender._pending_frames.clear()
            sent = len(ws.binary_frames) - before
            delivered[layout] = sent
            if sent < len(target_cams):
                failures.append(f"Layout {layout} delivered {sent}/{len(target_cams)} frames after churn")
    finally:
        session._stopped = True
        session._release_all_leases()
    return {"churn_delivered": delivered}


async def _check_slow_client_skip(failures: list[str]) -> dict[str, Any]:
    """Verify slow-client send_bytes cancels on timeout without stalling or leaking _send_lock."""
    from dashboard.services.multiview.telemetry_sender import _send_frame_without_cancel

    cancelled = False
    delivered_after = 0

    async def _hanging_send(_payload: bytes) -> None:
        nonlocal cancelled
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            cancelled = True
            raise

    async def _fast_send(_payload: bytes) -> None:
        nonlocal delivered_after
        delivered_after += 1

    session = SimpleNamespace(
        _stopped=False,
        _send_lock=asyncio.Lock(),
        _ws=SimpleNamespace(send_bytes=_hanging_send),
        _limits=SimpleNamespace(send_timeout_s=0.03),
        _slow_skips=0,
        _last_sent_seq={},
        _active={"cam_01": (None, 640)},
    )
    await _send_frame_without_cancel(session, "cam_01", 1, b"frame1")
    if session._slow_skips != 1 or not cancelled or session._send_lock.locked():
        failures.append(
            f"Slow-client skip invariant failed: skips={session._slow_skips}, cancelled={cancelled}, locked={session._send_lock.locked()}"
        )
    session._ws = SimpleNamespace(send_bytes=_fast_send)
    await _send_frame_without_cancel(session, "cam_01", 2, b"frame2")
    if delivered_after != 1 or session._last_sent_seq.get("cam_01") != 2:
        failures.append("Session failed to recover and deliver frame after slow-client skip")
    return {"slow_skips": session._slow_skips, "recovered_after_skip": delivered_after == 1}


def _check_restart_grace_recovery(failures: list[str]) -> dict[str, Any]:
    """Verify transient missing stream stays active during grace and releases after expiry."""
    from dashboard.services.multiview.limits import get_multiview_limits
    from dashboard.services.multiview.session import MultiviewSession
    from dashboard.services.multiview.session_helpers import handle_missing_stream

    pool = SimpleNamespace(camera_configs={"cam_01": {"enabled": True}}, get_stream=lambda _cid: None)
    session = MultiviewSession(MagicMock(), pool=pool, limits=get_multiview_limits(), session_id="grace_probe")
    session._restart_grace_s = 0.2
    session._active["cam_01"] = (MagicMock(), 640)
    session._sender = MagicMock()

    in_grace = handle_missing_stream(session, "cam_01")
    if not in_grace or "cam_01" not in session._active or session._sender.enqueue_json.called:
        failures.append("Restart grace window did not suppress transient offline/removed")

    session._missing_since["cam_01"] = time.monotonic() - 1.0
    after_grace = handle_missing_stream(session, "cam_01")
    if after_grace or "cam_01" in session._active or session._sender.enqueue_json.call_count != 1:
        failures.append("Restart grace window did not release stream and emit offline after expiry")
    return {"grace_suppressed": bool(in_grace), "grace_expired_released": not after_grace}


def _check_wall_clock_cfr_ratio(failures: list[str]) -> dict[str, Any]:
    """Verify wall-clock CFR frame pacing yields 1x duration within ±10% under lagging input."""
    from intelligent_tracker.video._dvr_ffmpeg_helpers import compute_cfr_repeat_count

    target_fps, elapsed_s, src_fps = 20.0, 4.0, 8.0
    total_written = 0
    t0 = 1000.0
    steps = int(elapsed_s * src_fps)
    for idx in range(steps + 1):
        now_m = t0 + (idx / src_fps)
        total_written += compute_cfr_repeat_count(
            fps=target_fps,
            frames_written=total_written,
            first_frame_mono=t0,
            now_mono=now_m,
        )
    playback_s = total_written / target_fps
    ratio = playback_s / elapsed_s
    if not (0.90 <= ratio <= 1.10):
        failures.append(f"Wall-clock CFR duration ratio {ratio:.3f} outside [0.90, 1.10]")
    return {"cfr_duration_ratio": round(ratio, 4), "frames_written": total_written}


def run_probe() -> dict[str, Any]:
    """Run all Session 6 multiview churn, slow-client, restart grace, and CFR DVR checks."""
    failures: list[str] = []
    details: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="it_mv_churn_"):
        details.update(asyncio.run(_check_subscription_churn(failures)))
        details.update(asyncio.run(_check_slow_client_skip(failures)))
        details.update(_check_restart_grace_recovery(failures))
        details.update(_check_wall_clock_cfr_ratio(failures))

    status = "error" if failures else "ok"
    summary = (
        f"Multiview churn & recording probe failed ({len(failures)} issue(s))"
        if failures
        else "Multiview churn & recording probe passed (3x3->1x1->4x4->2x2 churn, slow-client skip, restart grace, 1x CFR ratio)."
    )
    return {"status": status, "summary": summary, "details": {**details, "failures": failures}}


if __name__ == "__main__":
    result = run_probe()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)
