"""Role-scoped Process Monitor aggregation service (OBS-100, ADR-24)."""

import time
from typing import Any, Optional

from dashboard.services.auth_service import AuthContext, Role
from dashboard.services.recording_dvr_bridge import is_stream_dvr_owner

DEFAULT_JOB_STALL_THRESHOLD_S = 30.0
DEFAULT_AI_LAG_STALL_MS = 5000.0


def _wall_now() -> float:
    """Return Unix wall-clock epoch seconds (isolated for dual-clock AST safety)."""
    return time.time()


def _snapshot_pool_streams(pool: Any) -> dict[str, Any]:
    """Safely snapshot pool.streams without holding pool._lock during reads."""
    if pool is None or not hasattr(pool, "streams"):
        return {}
    lock = getattr(pool, "_lock", None)
    if lock is not None:
        with lock:
            return dict(pool.streams)
    return dict(pool.streams)


def _resolve_camera_profiler(stream: Any, telemetry: dict[str, Any]) -> dict[str, Any]:
    """Return StageProfiler snapshot for a camera stream, or telemetry fallback."""
    profiler = getattr(stream, "_stage_profiler", None) if stream is not None else None
    if profiler is None and stream is not None:
        worker = getattr(stream, "_worker", None)
        proc = getattr(worker, "_processor", None) if worker is not None else None
        profiler = getattr(proc, "profiler", None) if proc is not None else None
    if profiler is not None and hasattr(profiler, "snapshot"):
        return dict(profiler.snapshot())
    return {
        "capture_fps": round(float(telemetry.get("fps", 0.0) or 0.0), 1),
        "worker_fps": round(float(telemetry.get("worker_fps", 0.0) or 0.0), 1),
        "ai_fps": round(float(telemetry.get("ai_fps", 0.0) or 0.0), 1),
        "frames_dropped": 0,
        "drop_rate_pct": round(float(telemetry.get("drop_rate_pct", 0.0) or 0.0), 1),
        "replay_reloads": 0,
        "stage_ms": dict(telemetry.get("stage_ms") or {}),
        "stage_p95_ms": {},
        "bottleneck": "none",
    }


def _extract_dvr_pid_and_alive(dvr_svc: Any, dvr_id: str) -> tuple[Optional[int], Optional[bool]]:
    """Return (pid, proc_alive) from DvrService's RollingDvrWriter._proc if present."""
    sessions = getattr(dvr_svc, "_sessions", None)
    if not isinstance(sessions, dict):
        return None, None
    lock = getattr(dvr_svc, "_lock", None)
    if lock is not None:
        with lock:
            entry = sessions.get(dvr_id)
    else:
        entry = sessions.get(dvr_id)
    writer = entry.get("writer") if isinstance(entry, dict) else None
    proc = getattr(writer, "_proc", None) if writer is not None else None
    if proc is None:
        return None, None
    raw_pid = getattr(proc, "pid", None)
    pid = int(raw_pid) if raw_pid is not None else None
    poll_fn = getattr(proc, "poll", None)
    return pid, ((poll_fn() is None) if callable(poll_fn) else True)


class ProcessMonitorService:
    """Aggregates role-scoped video jobs, DVR rings, live AI scheduler, and host metrics."""

    def __init__(
        self,
        job_stall_threshold_s: float = DEFAULT_JOB_STALL_THRESHOLD_S,
        ai_lag_stall_ms: float = DEFAULT_AI_LAG_STALL_MS,
    ) -> None:
        self._job_stall_threshold_s = float(job_stall_threshold_s)
        self._ai_lag_stall_ms = float(ai_lag_stall_ms)

    def get_snapshot(
        self,
        auth: AuthContext,
        *,
        job_mgr: Any = None,
        dvr_svc: Any = None,
        pool: Any = None,
        mode_svc: Any = None,
        lifecycle_mgr: Any = None,
        stall_threshold_s: Optional[float] = None,
    ) -> dict[str, Any]:
        """Build a role-scoped process health snapshot."""
        now = _wall_now()
        threshold = self._job_stall_threshold_s if stall_threshold_s is None else float(stall_threshold_s)
        is_admin = auth.role == Role.ADMIN
        raw_jobs = job_mgr.list_jobs(created_by=None if is_admin else auth.subject) if job_mgr is not None else []
        jobs = [self._serialize_job(job, auth, now, threshold) for job in raw_jobs]
        streams = _snapshot_pool_streams(pool) if is_admin else {}
        dvr_rings = self._collect_dvr_rings(dvr_svc, streams=streams) if is_admin else []
        live_ai = (
            self._collect_live_ai(pool, mode_svc, lifecycle_mgr)
            if is_admin
            else {"mode": None, "cameras": [], "scheduler": None, "host": None}
        )
        return {
            "timestamp": now, "role": auth.role.value, "subject": auth.subject,
            "jobs": jobs, "dvr_rings": dvr_rings, "live_ai": live_ai,
            "summary": self._build_summary(jobs, dvr_rings, live_ai),
        }

    def cancel_job(self, job_id: str, auth: AuthContext, *, job_mgr: Any) -> dict[str, Any]:
        """Authorize and cancel a video job; raises LookupError (404) or PermissionError (403)."""
        job = job_mgr.get_job(job_id) if job_mgr is not None else None
        if job is None:
            raise LookupError(f"Job '{job_id}' not found")
        owner = getattr(job, "created_by", "system")
        if auth.role != Role.ADMIN and owner != auth.subject:
            raise PermissionError("Forbidden: cannot cancel another user's job")
        cancelled = bool(job_mgr.cancel_job(job_id, wait_timeout=2.0))
        status_str = job.status.value if hasattr(job.status, "value") else str(job.status)
        return {
            "status": "cancelling" if cancelled else status_str,
            "job_id": job_id, "cancelled": cancelled, "created_by": owner,
        }

    def _serialize_job(
        self, job: Any, auth: AuthContext, now: float, stall_threshold_s: float
    ) -> dict[str, Any]:
        status = job.status.value if hasattr(job.status, "value") else str(job.status)
        owner = str(getattr(job, "created_by", "system") or "system")
        last_prog, started_at, created_at = (
            getattr(job, "last_progress_at", None), getattr(job, "started_at", None), getattr(job, "created_at", None),
        )
        stall_seconds = 0.0
        if status == "running":
            ref_ts = last_prog if last_prog is not None else (started_at if started_at is not None else created_at)
            if ref_ts is not None:
                stall_seconds = round(max(0.0, now - float(ref_ts)), 2)
            health = "stalled" if stall_seconds >= stall_threshold_s else "healthy"
        else:
            health = "queued" if status == "pending" else status
        can_cancel = bool(status in ("pending", "running") and (auth.role == Role.ADMIN or owner == auth.subject))
        return {
            "job_id": job.job_id, "job_type": job.job_type, "filename": job.filename, "status": status,
            "progress": round(float(getattr(job, "progress", 0.0) or 0.0), 1),
            "stage": str(getattr(job, "stage", "") or ""), "created_by": owner, "pid": getattr(job, "pid", None),
            "created_at": created_at, "started_at": started_at, "completed_at": getattr(job, "completed_at", None),
            "last_progress_at": last_prog, "stall_seconds": stall_seconds,
            "health": health, "can_cancel": can_cancel, "error": getattr(job, "error", None),
        }

    def _collect_dvr_rings(self, dvr_svc: Any, streams: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        if dvr_svc is None or not hasattr(dvr_svc, "list_sessions"):
            return []
        stream_map = streams if isinstance(streams, dict) else {}
        rings: list[dict[str, Any]] = []
        for item in dvr_svc.list_sessions(active_only=False):
            dvr_id = str(item.get("dvr_id") or "")
            camera_id = str(item.get("camera_id") or "")
            pid, proc_alive = _extract_dvr_pid_and_alive(dvr_svc, dvr_id)
            active, using_fallback = bool(item.get("active", False)), bool(item.get("using_fallback", False))
            is_owner = bool(active and is_stream_dvr_owner(stream_map.get(camera_id), dvr_id))
            health = "stopped" if not active else ("healthy" if (using_fallback or proc_alive is True or pid is None) else "stalled")
            rings.append({
                "dvr_id": dvr_id, "camera_id": camera_id, "filename": item.get("filename", ""),
                "active": active, "using_fallback": using_fallback, "pid": pid,
                "segment_count": int(item.get("segment_count", 0) or 0),
                "ring_bytes": int(item.get("ring_bytes", 0) or 0),
                "max_storage_mb": float(item.get("max_storage_mb", 0.0) or 0.0),
                "duration_s": float(item.get("duration_s", 0.0) or 0.0),
                "started_at": item.get("started_at"), "health": health,
                "is_recording_owner": is_owner, "is_orphan": bool(active and not is_owner), "can_stop": active,
            })
        return rings

    def _collect_live_ai(self, pool: Any, mode_svc: Any, lifecycle_mgr: Any) -> dict[str, Any]:
        mode_state = mode_svc.get_state(pool=pool) if mode_svc is not None else {}
        cam_states = mode_state.get("camera_states") or {}
        streams = _snapshot_pool_streams(pool)
        cam_ids = sorted(set(cam_states.keys()) | set(streams.keys()))
        cameras = [self._serialize_camera_ai(cid, cam_states.get(cid) or {}, streams.get(cid)) for cid in cam_ids]
        host = lifecycle_mgr.get_diagnostics() if (lifecycle_mgr is not None and hasattr(lifecycle_mgr, "get_diagnostics")) else None
        return {"mode": mode_state.get("mode"), "cameras": cameras, "scheduler": mode_state.get("scheduler"), "host": host}

    def _serialize_camera_ai(self, cam_id: str, state: dict[str, Any], stream: Any) -> dict[str, Any]:
        telemetry = getattr(stream, "_latest_telemetry", None) if stream is not None else None
        telemetry = telemetry if isinstance(telemetry, dict) else {}
        is_running = bool(state.get("is_running", getattr(stream, "is_running", False) if stream else False))
        is_hibernating = bool(state.get("is_hibernating", False))
        lag_ms = float(telemetry.get("inference_lag_ms", 0.0) or 0.0)
        if not is_running:
            health = "stopped"
        elif is_hibernating:
            health = "hibernating"
        else:
            health = "stalled" if lag_ms >= self._ai_lag_stall_ms else "healthy"
        profiler = _resolve_camera_profiler(stream, telemetry)
        return {
            "camera_id": cam_id, "priority_tier": state.get("priority_tier") or telemetry.get("priority_tier") or "P2",
            "target_fps": float(state.get("target_fps", telemetry.get("target_fps", 0.0)) or 0.0),
            "fps": round(float(telemetry.get("fps", 0.0) or 0.0), 1), "inference_lag_ms": round(lag_ms, 1),
            "load_shed_stage": state.get("load_shed_stage") or telemetry.get("load_shed_stage") or "NORMAL",
            "is_running": is_running, "is_hibernating": is_hibernating,
            "is_recording": bool(state.get("is_recording", False)), "is_armed": bool(state.get("is_armed", False)),
            "subscriber_count": int(state.get("subscriber_count", 0) or 0), "health": health,
            "profiler": profiler,
        }

    def _build_summary(
        self, jobs: list[dict[str, Any]], dvr_rings: list[dict[str, Any]], live_ai: dict[str, Any]
    ) -> dict[str, int]:
        active_jobs = sum(1 for j in jobs if j["status"] in ("pending", "running"))
        stalled_jobs = sum(1 for j in jobs if j["health"] == "stalled")
        active_dvr = sum(1 for r in dvr_rings if r["active"])
        stalled_dvr = sum(1 for r in dvr_rings if r["health"] == "stalled")
        cameras = live_ai.get("cameras") or []
        active_ai = sum(1 for c in cameras if c["is_running"] and not c["is_hibernating"])
        stalled_ai = sum(1 for c in cameras if c["health"] == "stalled")
        return {
            "total_jobs": len(jobs), "active_jobs": active_jobs, "stalled_jobs": stalled_jobs,
            "active_dvr_rings": active_dvr, "stalled_dvr_rings": stalled_dvr,
            "active_ai_cameras": active_ai, "stalled_ai_cameras": stalled_ai,
            "stalled_count": stalled_jobs + stalled_dvr + stalled_ai,
        }


_default_process_monitor = ProcessMonitorService()


def get_process_monitor_service() -> ProcessMonitorService:
    """Return the process-wide ProcessMonitorService singleton."""
    return _default_process_monitor
