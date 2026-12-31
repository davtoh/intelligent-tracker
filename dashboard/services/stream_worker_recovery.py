#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - StreamWorker Fault Isolation & Error Placeholder Helpers.

Provides non-fatal exception isolation, consecutive error tracking, and
dual-buffer (annotated + raw) diagnostic error-card publishing for StreamWorker.
"""

import logging
import sys
import time
from typing import Any

from dashboard.services.async_inference_worker import build_live_step_result, build_worker_step_result
from dashboard.services.cached_replay_provider import reset_bundle_loop_state
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.diagnostic_bridge import capture_runtime_exception
from dashboard.services.recording_transcode_helper import get_active_recording_provenance
from dashboard.services.stream_worker_io import sync_profiler_sources
from intelligent_tracker.video.uri_redaction import redact_text_credentials

logger = logging.getLogger("intelligent_tracker.dashboard.worker.recovery")


def _clear_async_worker_cache(manager: Any, async_worker: Any = None) -> None:
    """Clear pending frame and cached inference result on stall/error transitions."""
    worker = async_worker if async_worker is not None else getattr(getattr(manager, "_worker", None), "_async_worker", None)
    if worker is None:
        worker = getattr(manager, "_async_worker", None)
    clear_fn = getattr(worker, "clear_latest_result", None) if worker is not None else None
    if callable(clear_fn):
        clear_fn()


def _apply_placeholder_state(
    manager: Any, placeholder: bytes | None, need_ann: bool, need_raw: bool,
    err_code: str, safe_msg: str, status: str, should_bcast: bool,
) -> dict[str, Any] | None:
    """Apply placeholder bytes and cleared telemetry under manager._lock; return copy if broadcast needed."""
    with manager._lock:
        if placeholder:
            if need_ann:
                manager._latest_jpeg = placeholder
            if need_raw:
                manager._latest_raw_jpeg = placeholder
        if hasattr(manager, "_latest_raw_frame"):
            manager._latest_raw_frame = None
        if getattr(manager, "_latest_telemetry", None):
            tel = manager._latest_telemetry
            tel["status"], tel["fps"], tel["active_tracks"] = status, 0.0, []
            tel["error_code"], tel["error_msg"] = err_code, safe_msg
            return dict(tel) if should_bcast else None
    return None


def publish_error_placeholders(
    manager: Any, err_code: str, err_msg: str,
    *, force: bool = False, status: str = "error", async_worker: Any = None,
) -> None:
    """Publish diagnostic error placeholder JPEG, clear stale tracks/cache, and broadcast telemetry."""
    _clear_async_worker_cache(manager, async_worker)
    safe_msg = redact_text_credentials(err_msg)
    with manager._lock:
        tel = getattr(manager, "_latest_telemetry", None)
        already = bool(tel and tel.get("status") in ("error", "stalled") and tel.get("status") == status)
        had_stale = bool(tel and (tel.get("active_tracks") or float(tel.get("fps") or 0.0) > 0.0))
        need_ann = force or getattr(manager, "_latest_jpeg", None) is None or not already
        need_raw = force or getattr(manager, "_latest_raw_jpeg", None) is None or not already
    placeholder = CameraHealthManager().create_error_placeholder_jpeg(
        manager.camera_id, name=getattr(manager, "name", manager.camera_id),
        width=int(getattr(manager, "width", 640) or 640), height=int(getattr(manager, "height", 480) or 480),
    ) if (need_ann or need_raw) else None
    should_notify = bool(placeholder or force or not already or had_stale)
    tel_copy = _apply_placeholder_state(manager, placeholder, need_ann, need_raw, err_code, safe_msg, status, should_notify)
    if tel_copy is not None and callable(bcast := getattr(manager, "_broadcast_telemetry", None)):
        bcast(tel_copy)
    if should_notify and callable(notify := getattr(manager, "notify_frame_ready", None)):
        notify()


def handle_worker_exception(
    manager: Any,
    exc: BaseException,
    consecutive_errors: int,
    *,
    stage: str = "frame_loop",
    error_threshold: int = 10,
) -> int:
    """Record a transient worker exception without crashing the StreamWorker thread."""
    consecutive_errors += 1
    camera_id = getattr(manager, "camera_id", "unknown")
    safe_exc = redact_text_credentials(exc)
    logged_exc: BaseException = exc if safe_exc == str(exc) else RuntimeError(safe_exc).with_traceback(exc.__traceback__)
    capture_runtime_exception(
        logged_exc,
        context={"thread_name": "StreamManagerWorker", "camera_id": camera_id, "stage": stage, "error_msg": safe_exc},
    )
    err_msg = f"Pipeline {stage} error: {safe_exc}"
    logger.warning(
        "StreamWorker [%s] transient error #%d (%s): %s",
        camera_id, consecutive_errors, stage, safe_exc,
    )
    CameraHealthManager().set_error(camera_id, err_msg, error_code="PIPELINE_ERROR")
    if consecutive_errors > error_threshold or getattr(manager, "_latest_jpeg", None) is None:
        publish_error_placeholders(
            manager, "PIPELINE_ERROR", err_msg, force=(consecutive_errors == error_threshold + 1)
        )
    manager._stop_event.wait(timeout=0.05)
    return consecutive_errors


def step_worker_vs_frame(
    worker: Any,
    vs: Any,
    async_worker: Any,
    processor: Any,
    replay: Any,
    frame_seq: int,
    last_loop_count: int,
    consecutive_empty: int,
    consecutive_errors: int,
) -> tuple[int, int, int, int]:
    """Read one VideoSource frame, handle loop wraps, and step the StreamWorker pipeline."""
    ret, frame = vs.read(timeout=1.0)
    if not ret or frame is None:
        consecutive_empty, _ = worker._handle_empty_frame(vs, consecutive_empty)
        return frame_seq, last_loop_count, consecutive_empty, consecutive_errors
    consecutive_empty, frame_seq = 0, frame_seq + 1
    raw_loops = getattr(vs, "loop_count", 0)
    vs_loops = raw_loops if isinstance(raw_loops, int) and not isinstance(raw_loops, bool) else 0
    if vs_loops > last_loop_count:
        last_loop_count = vs_loops
        if not replay.is_active():
            reset_bundle_loop_state(getattr(processor, "bundle", None), time.time(), reset_tracker=True)
    is_rec = bool(getattr(worker.manager, "is_recording", False))
    if hasattr(processor, "set_recording_provenance"):
        rec_fn, rec_start = get_active_recording_provenance(getattr(worker.manager, "_recording_controller", None))
        processor.set_recording_provenance(rec_fn, rec_start)
    sw_mod = sys.modules.get("dashboard.services.stream_worker")
    live_step_fn = getattr(sw_mod, "build_live_step_result", build_live_step_result)
    step_res = build_worker_step_result(
        worker.manager, async_worker, frame, frame_seq, worker._should_run_vision_step(is_rec),
        is_rec, step_fn=live_step_fn,
    )
    if step_res.frame_count % 30 == 1 or consecutive_errors > 0:
        vs_fps = float(getattr(vs, "measured_fps", getattr(vs, "_measured_fps", 0.0)) or 0.0)
        CameraHealthManager().set_online(worker.manager.camera_id, fps=vs_fps if vs_fps > 0 else (step_res.fps or 0.0))
    sync_profiler_sources(getattr(worker.manager, "_stage_profiler", None), vs, async_worker, replay)
    worker._process_single_frame(step_res)
    return frame_seq, last_loop_count, consecutive_empty, 0
