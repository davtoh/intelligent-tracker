import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def _wall_now() -> float:
    """Return current Unix wall-clock epoch seconds (isolated for dual-clock AST checks)."""
    return time.time()


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class JobType(str, Enum):
    TRANSCODE = "transcode"
    ANALYTICS = "analytics"


@dataclass
class VideoJob:
    """Represents the lifecycle state, progress, and metrics of an async video task."""
    job_id: str
    job_type: str
    filename: str
    status: JobStatus = JobStatus.PENDING
    progress: float = 0.0
    stage: str = "queued"
    metrics: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    created_at: float = field(default_factory=_wall_now)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    created_by: str = "system"
    pid: Optional[int] = None
    last_progress_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value if isinstance(self.status, JobStatus) else str(self.status)
        return data


def _acquire_job_slot(mgr: "VideoJobManager", job: VideoJob, stop_event: threading.Event) -> bool:
    """Acquire concurrency semaphore with responsive cancellation."""
    while not stop_event.is_set():
        if mgr.is_shutdown:
            break
        if mgr._semaphore.acquire(timeout=0.1):
            return True
    with mgr._lock:
        job.status, job.stage, job.completed_at = JobStatus.CANCELLED, "cancelled_before_start", _wall_now()
    return False


def _prune_history_unlocked(mgr: "VideoJobManager", max_history: int = 100) -> None:
    """Remove old completed, cancelled, or failed jobs when history exceeds capacity."""
    inactive = [
        j for j in mgr._jobs.values()
        if j.status in (JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.FAILED)
    ]
    if len(inactive) > max_history:
        inactive.sort(key=lambda j: j.completed_at or j.created_at)
        for j in inactive[: len(inactive) - max_history]:
            mgr._jobs.pop(j.job_id, None)
            mgr._stop_events.pop(j.job_id, None)
            mgr._threads.pop(j.job_id, None)


def _run_job_body(
    mgr: "VideoJobManager",
    job: VideoJob,
    stop_event: threading.Event,
    runner_fn: Callable[[VideoJob, threading.Event, Callable[[Dict[str, Any]], None]], Dict[str, Any]],
) -> None:
    """Execute runner_fn and update job completion/failure status."""
    with mgr._lock:
        if stop_event.is_set():
            job.status, job.stage, job.completed_at = JobStatus.CANCELLED, "cancelled_before_start", _wall_now()
            return
        now = _wall_now()
        job.status, job.started_at, job.last_progress_at, job.stage = JobStatus.RUNNING, now, now, "processing"

    def progress_callback(update: Dict[str, Any]) -> None:
        with mgr._lock:
            if "percent" in update:
                job.progress = min(100.0, max(0.0, float(update["percent"])))
            if "stage" in update:
                job.stage = str(update["stage"])
            job.last_progress_at = _wall_now()
            job.metrics.update(update)

    result = runner_fn(job, stop_event, progress_callback)
    with mgr._lock:
        if stop_event.is_set():
            job.status, job.stage = JobStatus.CANCELLED, "cancelled"
        else:
            job.status, job.progress, job.stage, job.result = JobStatus.COMPLETED, 100.0, "completed", result
        job.completed_at = _wall_now()


class VideoJobManager:
    """
    Thread-safe ledger and execution coordinator for offline video processing jobs.
    Enforces per-video mutual exclusion, system-wide concurrency limits,
    and responsive, interruptible cancellation.
    """

    def __init__(self, max_concurrent: int = 2):
        self._max_concurrent = max_concurrent
        self._semaphore = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self._jobs: Dict[str, VideoJob] = {}
        self._stop_events: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._is_shutdown = False

    @property
    def is_shutdown(self) -> bool:
        """Return True if shutdown() has been requested on this manager."""
        with self._lock:
            return self._is_shutdown

    def submit_job(
        self,
        job_type: str,
        filename: str,
        runner_fn: Callable[[VideoJob, threading.Event, Callable[[Dict[str, Any]], None]], Dict[str, Any]],
        initial_metrics: Optional[Dict[str, Any]] = None,
        created_by: str = "system",
    ) -> VideoJob:
        """Submit a new video job. Raises ValueError if a job is already active for this video file."""
        safe_name = os.path.basename(filename)
        owner = str(created_by or "system")
        with self._lock:
            if self._is_shutdown:
                raise RuntimeError("VideoJobManager is shut down")
            active = self._get_active_job_for_file_unlocked(safe_name)
            if active is not None:
                raise ValueError(f"Job '{active.job_id}' is already active for video '{safe_name}'")
            job_id = f"job_{uuid.uuid4().hex[:12]}"
            job = VideoJob(
                job_id=job_id, job_type=job_type, filename=safe_name,
                metrics=initial_metrics or {}, created_by=owner,
            )
            self._jobs[job_id] = job
            self._stop_events[job_id] = threading.Event()
            _prune_history_unlocked(self)

        worker_thread = threading.Thread(
            target=self._execute_job, args=(job.job_id, runner_fn), daemon=True, name=f"VideoWorker-{job.job_id}",
        )
        with self._lock:
            self._threads[job.job_id] = worker_thread
        worker_thread.start()
        return job

    def set_job_pid(self, job_id: str, pid: Optional[int]) -> bool:
        """Record the active OS subprocess PID associated with a running job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            job.pid = int(pid) if pid is not None else None
            job.last_progress_at = _wall_now()
            return True

    def _execute_job(
        self,
        job_id: str,
        runner_fn: Callable[[VideoJob, threading.Event, Callable[[Dict[str, Any]], None]], Dict[str, Any]],
    ) -> None:
        """Internal worker wrapper executing outside the ledger lock."""
        with self._lock:
            job, stop_event = self._jobs.get(job_id), self._stop_events.get(job_id)
        if not job or not stop_event or not _acquire_job_slot(self, job, stop_event):
            return
        try:
            _run_job_body(self, job, stop_event, runner_fn)
        except Exception as e:
            logger.error("Job %s execution failed: %s", job_id, e, exc_info=True)
            with self._lock:
                if stop_event.is_set():
                    job.status, job.stage = JobStatus.CANCELLED, "cancelled"
                else:
                    job.status, job.stage, job.error = JobStatus.FAILED, "failed", str(e)
                job.completed_at = _wall_now()
        finally:
            self._semaphore.release()

    def get_job(self, job_id: str) -> Optional[VideoJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def _get_active_job_for_file_unlocked(self, filename: str) -> Optional[VideoJob]:
        safe_name = os.path.basename(filename)
        for job in self._jobs.values():
            if job.filename == safe_name and job.status in (JobStatus.PENDING, JobStatus.RUNNING):
                return job
        return None

    def get_active_job_for_file(self, filename: str) -> Optional[VideoJob]:
        with self._lock:
            return self._get_active_job_for_file_unlocked(filename)

    def list_jobs(
        self,
        filename: Optional[str] = None,
        active_only: bool = False,
        created_by: Optional[str] = None,
    ) -> List[VideoJob]:
        with self._lock:
            safe_name = os.path.basename(filename) if filename else None
            results = []
            for job in self._jobs.values():
                if safe_name and job.filename != safe_name:
                    continue
                if active_only and job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
                    continue
                if created_by is not None and job.created_by != created_by:
                    continue
                results.append(job)
            return sorted(results, key=lambda j: j.created_at, reverse=True)

    def cancel_job(self, job_id: str, wait_timeout: float = 2.0) -> bool:
        """Signals cancellation to an active job and optionally waits for worker thread exit."""
        with self._lock:
            job = self._jobs.get(job_id)
            stop_event = self._stop_events.get(job_id)
            thread = self._threads.get(job_id)
            if not job or not stop_event:
                return False
            if job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
                return False
            stop_event.set()
            job.stage = "cancelling"

        # Wait outside lock for worker thread to exit and release handles
        if wait_timeout > 0 and thread and thread.is_alive():
            thread.join(timeout=wait_timeout)
        return True

    def cancel_active_job_for_file(self, filename: str, wait_timeout: float = 2.0) -> bool:
        with self._lock:
            job = self._get_active_job_for_file_unlocked(filename)
            if not job:
                return False
            job_id = job.job_id
        return self.cancel_job(job_id, wait_timeout=wait_timeout)

    def shutdown(self) -> None:
        """Gracefully signals all active jobs to terminate."""
        with self._lock:
            self._is_shutdown = True
            for ev in self._stop_events.values():
                ev.set()


# Module-level singleton
_default_manager: Optional[VideoJobManager] = None
_manager_lock = threading.Lock()


def get_video_job_manager() -> VideoJobManager:
    """Retrieve or initialize the global VideoJobManager singleton."""
    global _default_manager
    with _manager_lock:
        if _default_manager is None:
            _default_manager = VideoJobManager(max_concurrent=2)
        return _default_manager


def reset_video_job_manager() -> None:
    """Shut down and clear the global VideoJobManager singleton for clean re-init."""
    global _default_manager
    with _manager_lock:
        if _default_manager is not None:
            _default_manager.shutdown()
            _default_manager = None

