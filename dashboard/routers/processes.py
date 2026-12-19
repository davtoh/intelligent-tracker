"""Thin DI router for the role-scoped Process Monitor (OBS-100)."""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from dashboard.dependencies import get_camera_pool, get_lifecycle_manager
from dashboard.services.auth_service import AuthContext, get_auth_service
from dashboard.services.dvr_service import get_dvr_service
from dashboard.services.process_monitor_service import (
    ProcessMonitorService,
    get_process_monitor_service,
)
from dashboard.services.processing_mode_service import get_processing_mode_service
from dashboard.services.video_jobs_service import get_video_job_manager

router = APIRouter(tags=["Process Monitor"])


def _resolve_request_auth(request: Request) -> AuthContext:
    """Resolve middleware-attached AuthContext without silent ADMIN escalation."""
    ctx = getattr(request.state, "auth", None)
    if ctx is not None:
        return ctx
    headers = getattr(request, "headers", None) or {}
    cookies = getattr(request, "cookies", None) or {}
    return get_auth_service().authenticate_request(headers, cookies)


def _resolve_dvr_service(request: Request):
    """Prefer app.state.dvr_service when attached, falling back to singleton."""
    return getattr(request.app.state, "dvr_service", None) or get_dvr_service()


@router.get("/api/processes")
async def get_processes_snapshot(
    request: Request,
    stall_threshold_s: Optional[float] = Query(None, ge=1.0, le=3600.0),
    pool=Depends(get_camera_pool),
    lifecycle_mgr=Depends(get_lifecycle_manager),
    job_mgr=Depends(get_video_job_manager),
    mode_svc=Depends(get_processing_mode_service),
    monitor_svc: ProcessMonitorService = Depends(get_process_monitor_service),
):
    """Return role-scoped snapshot of background jobs, DVR rings, live AI, and host metrics."""
    auth = _resolve_request_auth(request)
    dvr_svc = _resolve_dvr_service(request)
    return await asyncio.to_thread(
        monitor_svc.get_snapshot,
        auth,
        job_mgr=job_mgr,
        dvr_svc=dvr_svc,
        pool=pool,
        mode_svc=mode_svc,
        lifecycle_mgr=lifecycle_mgr,
        stall_threshold_s=stall_threshold_s,
    )


@router.post("/api/processes/jobs/{job_id}/cancel")
async def cancel_monitored_job(
    job_id: str,
    request: Request,
    job_mgr=Depends(get_video_job_manager),
    monitor_svc: ProcessMonitorService = Depends(get_process_monitor_service),
):
    """Cancel a running or pending job when caller is ADMIN or the job owner."""
    auth = _resolve_request_auth(request)
    try:
        return await asyncio.to_thread(monitor_svc.cancel_job, job_id, auth, job_mgr=job_mgr)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
