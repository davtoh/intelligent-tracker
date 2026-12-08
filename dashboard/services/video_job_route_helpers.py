"""Transcode and job-manager route helpers extracted from dashboard/routers/video_jobs.py."""

import inspect
import logging
import os
import subprocess
from typing import Any, Callable, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from dashboard.services.recording_transcode_helper import find_active_recording_for_file

logger = logging.getLogger("intelligent_tracker.dashboard.routers.video_jobs")


def require_active_job_manager(job_mgr_getter: Callable[[], Any]) -> Any:
    """Return active VideoJobManager or raise HTTP 503 if shut down."""
    job_mgr = job_mgr_getter()
    if getattr(job_mgr, "is_shutdown", False) or getattr(job_mgr, "_is_shutdown", False):
        raise HTTPException(status_code=503, detail="Video job manager is shut down")
    return job_mgr


def _invoke_transcode_async(
    transcode_service: Any, kwargs: dict[str, Any], proc_holder: dict[str, Any], on_start: Callable[[int], None],
) -> None:
    """Invoke transcode_to_h264_async while tolerating narrower legacy mock signatures."""
    fn = transcode_service.transcode_to_h264_async
    try:
        params = inspect.signature(fn).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if accepts_var_kw or "proc_holder" in params:
            kwargs["proc_holder"] = proc_holder
        if accepts_var_kw or "on_process_start" in params:
            kwargs["on_process_start"] = on_start
    except (TypeError, ValueError):
        pass
    fn(**kwargs)


def submit_async_transcode(
    job_mgr: Any, safe_name: str, path: str, output_path: str, output_filename: str,
    target_resolution: Optional[str], *, transcode_service: Any, created_by: str = "system",
) -> JSONResponse:
    """Queue an asynchronous H.264 transcode job and return a 202 response."""
    def _runner(job, stop_event, progress_cb):
        proc_holder: dict[str, Any] = {}

        def _on_start(pid: int) -> None:
            if hasattr(job_mgr, "set_job_pid"):
                job_mgr.set_job_pid(job.job_id, pid)

        _invoke_transcode_async(
            transcode_service,
            {
                "input_path": path, "output_path": output_path, "target_resolution": target_resolution,
                "progress_callback": progress_cb, "stop_event": stop_event,
            },
            proc_holder,
            _on_start,
        )
        st = os.stat(output_path)
        return {
            "original_filename": safe_name, "output_filename": output_filename,
            "video_url": f"/videos/{output_filename}", "size_mb": round(st.st_size / (1024 * 1024), 2),
        }

    job = job_mgr.submit_job(
        job_type="transcode", filename=safe_name, runner_fn=_runner,
        initial_metrics={"output_filename": output_filename}, created_by=created_by,
    )
    return JSONResponse(status_code=202, content={
        "status": "accepted", "job_id": job.job_id, "job": job.to_dict(),
        "output_filename": output_filename, "video_url": f"/videos/{output_filename}",
    })


def run_sync_transcode(
    safe_name: str,
    path: str,
    output_path: str,
    output_filename: str,
    target_resolution: Optional[str],
    *,
    transcode_service: Any,
) -> dict[str, Any]:
    """Execute a synchronous H.264 transcode and return completion metadata."""
    try:
        transcode_service.transcode_to_h264(
            input_path=path,
            output_path=output_path,
            target_resolution=target_resolution,
            timeout=300.0,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="Transcoding timed out on large file.") from exc
    except Exception as exc:
        logger.error("Transcode failed for %s: %s", safe_name, exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    stat = os.stat(output_path)
    return {
        "status": "success",
        "original_filename": safe_name,
        "output_filename": output_filename,
        "video_url": f"/videos/{output_filename}",
        "size_mb": round(stat.st_size / (1024 * 1024), 2),
    }


def active_recording_conflict(safe_name: str, pool: Any = None, sm: Any = None) -> Optional[JSONResponse]:
    """Return HTTP 409 when an active DVR recording currently owns ``safe_name``."""
    active_rec = find_active_recording_for_file(safe_name, pool, sm)
    if active_rec is None:
        return None
    return JSONResponse(status_code=409, content={
        "error": "conflict",
        "message": f"Video '{safe_name}' is actively recording on camera '{active_rec['camera_id']}'.",
        "active_recording": active_rec,
    })


def transcode_conflict_or_cached(
    job_mgr: Any, safe_name: str, output_filename: str, output_path: str,
    force: bool, pool: Any = None, sm: Any = None,
) -> Optional[JSONResponse]:
    """Return 409 conflict or 200 cached response if transcode does not need to run."""
    rec_conflict = active_recording_conflict(safe_name, pool, sm)
    if rec_conflict is not None:
        return rec_conflict
    active_job = job_mgr.get_active_job_for_file(safe_name)
    if active_job is not None:
        return JSONResponse(status_code=409, content={
            "error": "conflict",
            "message": f"A {active_job.job_type} job is already active for video '{safe_name}'.",
            "active_job": active_job.to_dict(),
        })
    if not force and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
        stat = os.stat(output_path)
        return JSONResponse(status_code=200, content={
            "status": "success", "already_exists": True, "original_filename": safe_name,
            "output_filename": output_filename, "video_url": f"/videos/{output_filename}",
            "size_bytes": stat.st_size, "size_mb": round(stat.st_size / (1024 * 1024), 2),
        })
    return None
