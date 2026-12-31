"""Live dashboard stream MP4 recording controller and StreamManager mixin."""

from datetime import datetime
import logging
import os
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable
import uuid

import numpy as np

from dashboard.services.live_recording_metadata import build_live_capture_report, capture_step_snapshot, create_live_stats, persist_live_video_metadata
from dashboard.services.recording_dvr_bridge import create_recording_writer, finalize_dvr_session, release_recording_writer
from dashboard.services.recording_transcode_helper import maybe_queue_h264_transcode
from intelligent_tracker.video import PipelineVideoWriter

logger = logging.getLogger("intelligent_tracker.stream_recording")

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_VALID_EXTS = (".mp4", ".avi", ".mkv", ".mov")
_STAT_CACHE_TTL_SEC = 0.5


def _wall_now() -> float: return time.time()
def _mono_now() -> float: return time.monotonic()
def _stat_file_size(path: str) -> int | None: return os.path.getsize(path) if os.path.exists(path) else None


def _resolve_default_videos_dir() -> str:
    """Resolve default recording directory without circular top-level imports."""
    env_dir = os.environ.get("TRACKER_VIDEOS_DIR")
    if env_dir:
        return env_dir
    try:
        from dashboard.dependencies import VIDEOS_DIR
        return VIDEOS_DIR
    except Exception:
        return os.path.join("data", "videos")


def sanitize_recording_filename(camera_id: str, filename: str | None) -> str:
    """Validate explicit filename or generate a unique safe MP4 filename."""
    safe_cam = re.sub(r"[^A-Za-z0-9_-]+", "_", camera_id or "cam").strip("_") or "cam"
    if filename is None:
        return f"{safe_cam}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.mp4"
    cleaned = str(filename).strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or not _SAFE_NAME_RE.match(cleaned):
        raise ValueError("Invalid recording filename")
    return cleaned if cleaned.lower().endswith(_VALID_EXTS) else f"{cleaned}.mp4"


def _idle_status(camera_id: str) -> dict[str, Any]:
    """Build default idle recording status dictionary."""
    return {
        "camera_id": camera_id, "is_recording": False, "status": "idle",
        "recording_id": None, "filename": None, "output_path": None, "codec": None,
        "fps": None, "width": None, "height": None, "frames_written": 0,
        "elapsed_s": 0.0, "size_bytes": 0, "annotated": True, "record_layers": True,
        "processing_mode": None, "deferred_job_id": None, "transcode_job_id": None,
    }


def _build_active_meta(camera_id: str, safe_name: str, out_path: str, dvr_id: str | None, fps: float, proc_mode: str | None, annotated: bool, record_layers: bool) -> dict[str, Any]:
    return {
        "recording_id": uuid.uuid4().hex[:12], "camera_id": camera_id,
        "filename": safe_name, "output_path": out_path, "dvr_id": dvr_id,
        "fps": float(fps), "annotated": False if proc_mode == "capture_only" else bool(annotated),
        "record_layers": False if proc_mode == "capture_only" else bool(record_layers),
        "status": "recording", "started_at": _wall_now(), "stopped_at": None,
        "processing_mode": proc_mode, "deferred_job_id": None,
    }


def _enqueue_deferred_recording(svc: Any, meta: dict[str, Any], camera_id: str) -> str | None:
    """Enqueue deferred VideoIndexer job outside StreamRecordingController._lock."""
    if svc is None or not meta.get("filename") or not hasattr(svc, "enqueue_deferred_indexing"):
        return None
    try:
        opts = {"video_path": meta["output_path"]} if meta.get("output_path") else None
        entry = svc.enqueue_deferred_indexing(
            meta["filename"], camera_id=camera_id,
            recording_id=meta.get("recording_id") or "", opts=opts,
        )
        return entry.get("job_id")
    except Exception as exc:
        logger.warning("Failed to enqueue deferred indexing for '%s': %s", meta.get("filename"), exc)
        return None


class StreamRecordingController:
    """Thread-safe controller managing per-camera MP4 recording via PipelineVideoWriter."""

    def __init__(
        self, camera_id: str, output_dir: str | None = None, writer_factory: Any = None,
        db_getter: Callable[[], Any] | None = None, mode_service_getter: Callable[[], Any] | None = None,
        auto_transcode: bool = True, job_mgr_getter: Callable[[], Any] | None = None,
    ) -> None:
        self.camera_id = camera_id
        self._explicit_output_dir = output_dir is not None
        self.output_dir, self._writer_factory = output_dir or _resolve_default_videos_dir(), writer_factory or PipelineVideoWriter
        self._db_getter, self._mode_service_getter = db_getter, mode_service_getter
        self._auto_transcode, self._job_mgr_getter = bool(auto_transcode), job_mgr_getter
        self._lock, self._starting, self._stop_requested = threading.RLock(), False, False
        self._writer: PipelineVideoWriter | None = None
        self._active_meta: dict[str, Any] | None = None
        self._last_meta: dict[str, Any] | None = None
        self._stat_cache: tuple[str, float, int | None] | None = None
        self._recorded_frames: list[dict[str, Any]] = []
        self._live_stats: dict[str, Any] = {}

    def _current_processing_mode(self) -> tuple[Any, str | None]:
        """Return (ProcessingModeService | None, active mode string | None)."""
        svc = self._mode_service_getter() if callable(self._mode_service_getter) else None
        mode = getattr(svc, "mode", None) if svc is not None else None
        return svc, mode

    @property
    def is_recording(self) -> bool:
        """Return True while a recording writer is active and open (proc.poll outside _lock)."""
        with self._lock: writer = self._writer
        return writer is not None and bool(writer.is_open)

    @property
    def needs_annotated_frames(self) -> bool:
        """Return True when active recording requires OpenCV-burned annotated frames."""
        with self._lock: writer, meta = self._writer, self._active_meta
        if writer is None or meta is None or not writer.is_open: return False
        return meta.get("processing_mode") != "capture_only" and bool(meta.get("annotated", True))

    def start(
        self, *, filename: str | None = None, fps: float = 20.0,
        resolution: tuple[int, int] = (640, 480), annotated: bool = True,
        record_layers: bool = True, max_frames: int | None = None,
        max_duration_s: float | None = None, output_dir: str | None = None,
    ) -> dict[str, Any]:
        """Start MP4 recording for the camera stream."""
        _, proc_mode = self._current_processing_mode()
        with self._lock:
            if (self._writer is not None and self._writer.is_open) or self._starting:
                raise RuntimeError(f"Camera '{self.camera_id}' is already recording")
            target_dir = output_dir if (output_dir and not self._explicit_output_dir) else self.output_dir
            safe_name = sanitize_recording_filename(self.camera_id, filename)
            out_path = os.path.join(target_dir, safe_name)
            self._starting, self._stop_requested = True, False
        try:
            os.makedirs(target_dir, exist_ok=True)
            writer, dvr_id = create_recording_writer(
                self.camera_id, out_path, fps=float(fps), resolution=resolution,
                max_frames=max_frames, max_duration_s=max_duration_s, writer_factory=self._writer_factory,
            )
        except Exception:
            with self._lock:
                self._starting, self._stop_requested = False, False
            raise
        aborted = False
        with self._lock:
            self._starting = False
            if self._stop_requested:
                self._stop_requested, aborted = False, True
            else:
                self._writer = writer
                self._active_meta = _build_active_meta(self.camera_id, safe_name, out_path, dvr_id, fps, proc_mode, annotated, record_layers)
                self._recorded_frames, self._live_stats, self._stat_cache = [], create_live_stats(overlays_getter=getattr(self, "_overlays_getter", None)), None
        if not aborted: return self.status()
        release_recording_writer(writer, {"dvr_id": dvr_id})
        finalize_dvr_session({"dvr_id": dvr_id})
        raise RuntimeError(f"Recording start aborted for camera '{self.camera_id}'")

    def write_frame(
        self, raw_frame: np.ndarray, annotated_frame: np.ndarray | None = None, step_res: Any = None,
        *, zones: list[dict[str, Any]] | None = None, tripwires: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Write raw or annotated frame to active recording outside _lock and auto-finalize on limit."""
        svc, curr_mode = self._current_processing_mode()
        with self._lock:
            writer, active_meta = self._writer, self._active_meta
            if writer is None or active_meta is None:
                return False
            is_capture_only = curr_mode == "capture_only" or active_meta.get("processing_mode") == "capture_only"
            use_ann = (not is_capture_only) and active_meta.get("annotated", True) and annotated_frame is not None
            frame_to_write = annotated_frame if (use_ann and annotated_frame is not None) else raw_frame
        written = writer.write(frame_to_write)
        with self._lock:
            if self._writer is not writer or self._active_meta is not active_meta:
                return written
            if written and step_res is not None and not is_capture_only and active_meta.get("record_layers", True):
                capture_step_snapshot(step_res, frame_to_write, active_meta, self._recorded_frames, self._live_stats, zones=zones, tripwires=tripwires, cfr_frames_written=getattr(writer, "frames_written", None))
            should_finalize = (not writer.is_open) or bool(getattr(writer, "needs_finalize", False))
            finalized = self._finalize_locked(status="completed", curr_mode=curr_mode) if should_finalize else None
        if finalized is not None:
            w_fin, meta, should_defer, recorded_frames, stats = finalized
            self._post_finalize_outside_lock(svc, meta, should_defer, recorded_frames, stats, writer=w_fin)
        return written

    def _persist_live_capture_run(
        self, meta: dict[str, Any], frames: list[dict[str, Any]], stats: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Persist buffered live-capture track stream as a TrackerDB video run."""
        if not meta.get("record_layers", True):
            return None
        db = self._db_getter() if callable(self._db_getter) else None
        if db is None or not meta.get("filename") or not stats.get("frames_processed"):
            return None
        report = build_live_capture_report(self.camera_id, meta, frames, stats)
        config = {"detector": "live_pipeline", "sample_rate": 1, "confidence": 0.4, "camera_id": self.camera_id}
        try:
            from dashboard.services.video_report_store import save_report_run
            return save_report_run(
                filename=meta["filename"], report=report, config=config, frame_detections=frames,
                source_resolution=report["source_resolution"], source_fps=report["source_fps"],
                db=db, run_type="live_capture", started_at=meta.get("started_at"), epoch_source="live_capture",
            )
        except Exception as exc:
            logger.warning("Failed to persist live_capture run for '%s': %s", meta.get("filename"), exc)
            return None

    def _finalize_locked(
        self, status: str, curr_mode: str | None = None,
    ) -> tuple[Any, dict[str, Any], bool, list[dict[str, Any]], dict[str, Any]]:
        """Detach active writer and snapshot metadata/frames under lock (no release/I/O)."""
        meta = dict(self._active_meta or _idle_status(self.camera_id))
        recorded_frames = list(self._recorded_frames)
        stats = dict(self._live_stats)
        self._recorded_frames, self._live_stats = [], {}
        writer, self._writer = self._writer, None
        if writer is not None and hasattr(writer, "snapshot"):
            meta.update(writer.snapshot())
        final_mode = curr_mode or meta.get("processing_mode")
        is_capture_only = final_mode == "capture_only" or meta.get("processing_mode") == "capture_only"
        meta.update({"status": status, "is_recording": False, "stopped_at": _wall_now(), "processing_mode": final_mode})
        if is_capture_only:
            meta["annotated"] = False
            meta["record_layers"] = False
        self._active_meta = None
        self._last_meta = meta
        self._stat_cache = None
        return writer, dict(meta), is_capture_only, recorded_frames, stats

    def _post_finalize_outside_lock(
        self, svc: Any, meta: dict[str, Any], should_defer: bool,
        recorded_frames: list[dict[str, Any]], stats: dict[str, Any], writer: Any = None,
    ) -> None:
        """Release writer, finalize DVR, and persist run strictly outside _lock."""
        updates: dict[str, Any] = release_recording_writer(writer, meta)
        finalize_dvr_session(meta)
        persist_live_video_metadata(self._db_getter, meta, stats)
        out_path = meta.get("output_path")
        output_exists = bool(out_path and os.path.exists(out_path))
        remux_failed = (meta.get("remux_ok") is False) or (bool(meta.get("dvr_id")) and not output_exists)
        can_persist = (not remux_failed) and (output_exists or self._writer_factory is not PipelineVideoWriter)
        if should_defer:
            job_id = _enqueue_deferred_recording(svc, meta, self.camera_id)
            if job_id: updates["deferred_job_id"] = job_id
        elif can_persist:
            run_rec = self._persist_live_capture_run(meta, recorded_frames, stats)
            if run_rec and run_rec.get("run_id"): updates["report_run_id"] = run_rec["run_id"]
        else:
            updates["remux_failed"] = True
        job_mgr = self._job_mgr_getter() if callable(self._job_mgr_getter) else None
        transcode_job_id = maybe_queue_h264_transcode(meta, job_mgr=job_mgr, enabled=self._auto_transcode)
        if transcode_job_id: updates["transcode_job_id"] = transcode_job_id
        if updates:
            meta.update(updates)
            with self._lock:
                if self._last_meta and self._last_meta.get("recording_id") == meta.get("recording_id"): self._last_meta.update(updates)

    def stop(self) -> dict[str, Any]:
        """Stop an active recording and return finalized file telemetry."""
        svc, curr_mode = self._current_processing_mode()
        with self._lock:
            if self._writer is None:
                raise RuntimeError(f"No active recording for camera '{self.camera_id}'")
            writer, meta, should_defer, recorded_frames, stats = self._finalize_locked(status="stopped", curr_mode=curr_mode)
        self._post_finalize_outside_lock(svc, meta, should_defer, recorded_frames, stats, writer=writer)
        return meta

    def finalize_if_active(self) -> dict[str, Any] | None:
        """Idempotently finalize any active recording during stream teardown."""
        svc, curr_mode = self._current_processing_mode()
        with self._lock:
            if self._writer is None:
                if self._starting: self._stop_requested = True
                return None
            writer, meta, should_defer, recorded_frames, stats = self._finalize_locked(status="stopped", curr_mode=curr_mode)
        self._post_finalize_outside_lock(svc, meta, should_defer, recorded_frames, stats, writer=writer)
        return meta

    def status(self) -> dict[str, Any]:
        """Return active, last completed, or idle recording status snapshot (I/O outside _lock)."""
        now_m = _mono_now()
        with self._lock:
            writer, active_meta = self._writer, (dict(self._active_meta) if self._active_meta is not None else None)
            last_meta, cached = (dict(self._last_meta) if self._last_meta is not None else None), self._stat_cache
        if writer is not None and active_meta is not None:
            from dashboard.services.recording_dvr_bridge import build_active_recording_status, tick_stalled_recording_watchdog
            if tick_stalled_recording_watchdog(self):
                with self._lock: last_meta = dict(self._last_meta) if self._last_meta is not None else None
            else: return build_active_recording_status(self, writer, active_meta)
        if last_meta is None: return _idle_status(self.camera_id)
        out_path = str(last_meta.get("output_path") or "")
        if out_path and cached is not None and cached[0] == out_path and (now_m - cached[1]) < _STAT_CACHE_TTL_SEC:
            if cached[2] is not None: last_meta["size_bytes"] = cached[2]
            return last_meta
        if out_path:
            size_bytes = _stat_file_size(out_path)
            with self._lock: self._stat_cache = (out_path, now_m, size_bytes)
            if size_bytes is not None: last_meta["size_bytes"] = size_bytes
        return last_meta


class StreamRecordingMixin:
    """Mixin exposing stream recording lifecycle methods on StreamManager."""

    if TYPE_CHECKING:
        video_source: Any
        cfg: dict[str, Any]
        width: int
        height: int
        _recording_controller: StreamRecordingController
        _lock: Any
        _is_hibernating: bool
        _latest_telemetry: dict[str, Any]
        def _resume_video_source(self) -> None: ...

    @property
    def is_recording(self) -> bool:
        """Return True while the stream is actively recording to MP4."""
        controller = getattr(self, "_recording_controller", None)
        return bool(controller is not None and controller.is_recording)

    def start_recording(self, **kwargs: Any) -> dict[str, Any]:
        """Start MP4 recording and wake a hibernating video source if needed."""
        from intelligent_tracker.video._dvr_ffmpeg_helpers import resolve_recording_fps
        if not isinstance(self.cfg, dict): cfg_fps = 20.0
        else: cfg_fps = self.cfg.get("video", {}).get("framerate", 20.0)
        if kwargs.get("fps") is None: kwargs["fps"] = resolve_recording_fps(self.video_source, fallback_fps=float(cfg_fps))
        kwargs.setdefault("resolution", (self.width, self.height))
        res = self._recording_controller.start(**kwargs)
        with self._lock:
            self._is_hibernating = False
            if self._latest_telemetry and self._latest_telemetry.get("status") == "hibernating": self._latest_telemetry["status"] = "online"
        self._resume_video_source()
        return res

    def stop_recording(self) -> dict[str, Any]: return self._recording_controller.stop()
    def get_recording_status(self) -> dict[str, Any]: return self._recording_controller.status()
