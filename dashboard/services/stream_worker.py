"""Intelligent Tracker - Stream Worker Service.

Executes the continuous frame ingestion, FrameProcessor vision stepping,
overlay encoding, and telemetry distribution loop.
"""

import logging
import os
import time
from typing import Any

import cv2
import numpy as np

from dashboard.services.async_inference_worker import AsyncInferenceWorker
from dashboard.services.cached_replay_provider import CachedReplayProvider
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.recording_transcode_helper import get_active_recording_provenance
from dashboard.services.multiview.thumbnail_cache import maybe_update_manager_thumbnail
from dashboard.services.stream_worker_io import AsyncThumbnailDispatcher, bind_stage_profiler, record_worker_timings, resolve_raw_frame_ref
from dashboard.services.stream_telemetry import (
    _build_tripwires_data, _build_zones_data, _extract_recent_alerts,
    _extract_track_telemetry, _resolve_detector_telemetry, build_stream_telemetry,
)
from dashboard.services.stream_worker_recovery import build_live_step_result, handle_worker_exception, publish_error_placeholders, step_worker_vs_frame
from intelligent_tracker.video.uri_redaction import redact_source_uri
from intelligent_tracker.pipeline import FrameProcessor, FrameStepResult, PipelineBundle, PipelineConfig

logger = logging.getLogger("intelligent_tracker.dashboard.worker")

__all__ = [
    "StreamWorker",
    "build_live_step_result",
    "build_stream_telemetry",
    "_build_tripwires_data",
    "_build_zones_data",
    "_extract_recent_alerts",
    "_extract_track_telemetry",
    "_resolve_detector_telemetry",
    "maybe_update_manager_thumbnail",
]


def _diagnose_source_error(vs: Any) -> tuple[str, str]:
    """Diagnose source failure root cause for health manager reporting."""
    safe_src = redact_source_uri(vs.source)
    if getattr(vs, "is_file", False) and not os.path.exists(str(vs.source)):
        return "FILE_NOT_FOUND", f"Video file not found: {safe_src}"
    if getattr(vs, "is_webcam", False) and not getattr(vs, "_is_connected", False):
        return "DEVICE_LOCKED", f"Camera device #{safe_src} is locked or unavailable"
    if getattr(vs, "is_rtsp", False) and not getattr(vs, "_is_connected", False):
        return "RTSP_TIMEOUT", f"RTSP connection timed out: {safe_src}"
    return "NO_FRAMES_DECODED", "No video frames could be decoded from source"


class StreamWorker:
    """Collaborator executing continuous background video pipeline loop."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager
        self._processor: FrameProcessor | None = None
        self._async_worker: AsyncInferenceWorker | None = None
        self._thumb_dispatcher = AsyncThumbnailDispatcher(manager)

    def _get_processor(self) -> FrameProcessor:
        """Lazily build and synchronize the canonical FrameProcessor."""
        if self._processor is None:
            bundle = getattr(self.manager, "_pipeline_bundle", None)
            if bundle is None:
                m = self.manager
                bundle = PipelineBundle(
                    config=PipelineConfig(camera_id=getattr(m, "camera_id", "default")),
                    db=getattr(m, "db", None), video_source=getattr(m, "video_source", None),
                    detector=getattr(m, "detector", None), tracker=getattr(m, "tracker", None),
                    analytics=getattr(m, "analytics", None), reid_extractor=getattr(m, "reid_extractor", None),
                    gallery_matcher=getattr(m, "gallery_matcher", None), rsac_manager=getattr(m, "rsac_manager", None),
                    active_learning=getattr(m, "active_learning", None), enrollment_manager=getattr(m, "enrollment_manager", None),
                    event_bus=getattr(m, "event_bus", None), event_pipeline=getattr(m, "event_pipeline", None),
                    world_graph=getattr(m, "world_graph", None), world_bridge=getattr(m, "world_bridge", None),
                    world_rule_engine=getattr(m, "world_rule_engine", None), confidence_engine=getattr(m, "confidence_engine", None),
                )
            self._processor = FrameProcessor(bundle, topology=getattr(self.manager, "topology", None))

        self._processor.topology = getattr(self.manager, "topology", None)
        bundle = self._processor.bundle
        bundle.detector = getattr(self.manager, "detector", bundle.detector)
        bundle.tracker = getattr(self.manager, "tracker", bundle.tracker)
        bundle.analytics = getattr(self.manager, "analytics", bundle.analytics)
        bundle.gallery_matcher = getattr(self.manager, "gallery_matcher", bundle.gallery_matcher)
        bundle.event_bus = getattr(self.manager, "event_bus", bundle.event_bus)
        bundle.world_bridge = getattr(self.manager, "world_bridge", bundle.world_bridge)
        bind_stage_profiler(self.manager, self._processor)
        return self._processor

    def _should_run_vision_step(self, is_recording: bool) -> bool:
        """Return True when FrameProcessor.step() AI inference should execute."""
        svc = getattr(self.manager, "_processing_mode_service", None)
        if svc is None:
            return True
        is_armed = bool(getattr(self.manager, "is_armed", False))
        return bool(svc.should_run_vision_step(self.manager.camera_id, is_recording=is_recording, is_armed=is_armed))

    def _should_hibernate(self, is_recording: bool, frame_count: int) -> bool:
        """Evaluate subscriber-count and ProcessingModeService hibernation rules."""
        sub_count = int(getattr(self.manager, "subscriber_count", 0))
        svc = getattr(self.manager, "_processing_mode_service", None)
        if svc is None:
            return sub_count <= 0 and not is_recording and frame_count > 0
        in_pool = bool(getattr(self.manager, "_in_camera_pool", False))
        mode = getattr(svc, "mode", "focus_only")
        focused = getattr(svc, "focused_camera_id", None)
        is_unfocused = bool(in_pool and mode == "focus_only" and focused and self.manager.camera_id != focused)
        should_hib = svc.should_hibernate_camera(
            self.manager.camera_id,
            subscriber_count=sub_count,
            is_recording=is_recording,
            in_camera_pool=in_pool,
            is_armed=bool(getattr(self.manager, "is_armed", False)),
        )
        return bool(should_hib and (frame_count > 0 or mode == "paused" or is_unfocused))

    def run(self) -> None:
        """Continuous pipeline loop executing FrameProcessor, overlays, and telemetry."""
        if not self.manager.video_source:
            return
        processor = self._get_processor()
        svc = getattr(self.manager, "_processing_mode_service", None)
        replay = CachedReplayProvider(getattr(self.manager, "db", None), self.manager.video_source, processor=processor)
        self._async_worker = async_worker = AsyncInferenceWorker(processor, replay_provider=replay, scheduler=getattr(svc, "scheduler", None), camera_id=self.manager.camera_id, is_armed=bool(getattr(self.manager, "is_armed", False)), is_armed_getter=lambda: bool(getattr(self.manager, "is_armed", False)))
        self._thumb_dispatcher.start()
        async_worker.start()
        consecutive_empty, consecutive_errors, frame_seq, last_loop_count = 0, 0, 0, 0
        try:
            while self.manager._running and not self.manager._stop_event.is_set():
                hib_frames = 0 if consecutive_errors > 0 else max(int(getattr(processor, "frame_count", 0) or 0), frame_seq)
                if self._handle_hibernation(self.manager.video_source, hib_frames):
                    continue
                try:
                    with self.manager.video_source as vs:
                        while self.manager._running and not self.manager._stop_event.is_set():
                            hib_frames = 0 if consecutive_errors > 0 else max(int(getattr(processor, "frame_count", 0) or 0), frame_seq)
                            if self._handle_hibernation(vs, hib_frames):
                                continue
                            try:
                                frame_seq, last_loop_count, consecutive_empty, consecutive_errors = step_worker_vs_frame(
                                    self, vs, async_worker, processor, replay,
                                    frame_seq, last_loop_count, consecutive_empty, consecutive_errors,
                                )
                            except Exception as exc:
                                consecutive_errors = handle_worker_exception(self.manager, exc, consecutive_errors, stage="frame_step")
                except Exception as exc:
                    consecutive_errors = handle_worker_exception(self.manager, exc, consecutive_errors, stage="source_enter")
        finally:
            self._thumb_dispatcher.stop()
            async_worker.stop()
            self._async_worker = None

    def _process_single_frame(self, step_res: FrameStepResult) -> None:
        """Store raw frame, encode needed overlays, and broadcast telemetry."""
        svc = getattr(self.manager, "_processing_mode_service", None)
        is_capture_only = getattr(svc, "mode", None) == "capture_only"
        has_raw = getattr(self.manager, "has_raw_subscribers", True)
        has_ann = getattr(self.manager, "has_annotated_subscribers", True)
        recorder = getattr(self.manager, "_recording_controller", None)
        is_rec = bool(recorder is not None and recorder.is_recording)
        raw_ref = resolve_raw_frame_ref(step_res.frame, needs_copy=bool(has_raw or has_ann or is_rec))
        with self.manager._lock:
            self.manager._latest_raw_frame = raw_ref
            raw_missing = getattr(self.manager, "_latest_raw_jpeg", None) is None
            ann_missing = getattr(self.manager, "_latest_jpeg", None) is None
        t_enc = time.perf_counter()
        if is_capture_only or has_raw or raw_missing: self._encode_raw_frame(step_res.frame)
        rec_needs_ann = bool(is_rec and getattr(recorder, "needs_annotated_frames", True))
        annotated = None
        if is_capture_only or (not has_ann and not rec_needs_ann):
            with self.manager._lock:
                if getattr(self.manager, "_latest_raw_jpeg", None) is not None: self.manager._latest_jpeg = self.manager._latest_raw_jpeg
        elif has_ann or rec_needs_ann or ann_missing:
            annotated = self._encode_annotated_frame(step_res.frame, step_res.tracks, step_res.fps)
        enc_ms = (time.perf_counter() - t_enc) * 1000.0
        if is_rec and recorder is not None:
            recorder.write_frame(step_res.frame, annotated, step_res=step_res, zones=_build_zones_data(self.manager.analytics), tripwires=_build_tripwires_data(self.manager.analytics))
        self._thumb_dispatcher.submit(annotated if annotated is not None else step_res.frame, step_res.frame_count, step_res.timestamp, mono_s=time.monotonic())
        vs = getattr(self.manager, "video_source", None)
        vs_fps = float(getattr(vs, "measured_fps", getattr(vs, "_measured_fps", 0.0)) or 0.0)
        t_tel = time.perf_counter()
        telemetry = self._build_telemetry(step_res.tracks, step_res.timestamp, vs_fps if vs_fps > 0 else (step_res.fps or 0.0), step_res.frame.shape, step_res.frame_count, step_res=step_res)
        with self.manager._lock: self.manager._latest_telemetry = telemetry
        self.manager._broadcast_telemetry(telemetry)
        record_worker_timings(getattr(self.manager, "_stage_profiler", None), enc_ms, (time.perf_counter() - t_tel) * 1000.0)
        if callable(notify := getattr(self.manager, "notify_frame_ready", None)): notify()

    def _handle_hibernation(self, vs: Any, frame_count: int) -> bool:
        """Pause video capture if zero viewers are connected or mode requires hibernation."""
        is_recording = bool(getattr(self.manager, "is_recording", False))
        if self._should_hibernate(is_recording, frame_count):
            if not self.manager._is_hibernating:
                self.manager._is_hibernating = True
                if hasattr(vs, "pause"):
                    vs.pause()
                with self.manager._lock:
                    if self.manager._latest_telemetry:
                        self.manager._latest_telemetry["fps"] = 0.0
                        self.manager._latest_telemetry["status"] = "hibernating"
            self.manager._stop_event.wait(timeout=0.2)
            return True

        if self.manager._is_hibernating:
            self.manager._is_hibernating = False
            if hasattr(vs, "resume"):
                vs.resume()
            with self.manager._lock:
                if self.manager._latest_telemetry:
                    self.manager._latest_telemetry["status"] = "online"
        return False

    def _handle_empty_frame(self, vs: Any, consecutive_empty: int) -> tuple[int, bool]:
        """Handle missing frames, clear cached tracks on stall, and broadcast error placeholders."""
        consecutive_empty += 1
        if consecutive_empty >= 4:
            err_code, err_msg = _diagnose_source_error(vs)
            CameraHealthManager().set_error(self.manager.camera_id, err_msg, error_code=err_code)
            publish_error_placeholders(self.manager, err_code, err_msg, async_worker=getattr(self, "_async_worker", None))
            self.manager._stop_event.wait(timeout=0.5)
            return consecutive_empty, True

        self.manager._stop_event.wait(timeout=0.04)
        return consecutive_empty, True

    def _process_vision_pipeline(self, frame: np.ndarray, curr_t: float) -> dict[int, Any]:
        """Delegate single-frame CV stepping to canonical FrameProcessor."""
        proc = self._get_processor()
        if hasattr(proc, "set_recording_provenance"):
            rec_fn, rec_start = get_active_recording_provenance(getattr(self.manager, "_recording_controller", None))
            proc.set_recording_provenance(rec_fn, rec_start)
        return proc.step(frame, timestamp=curr_t, max_dim=1280).tracks

    def _encode_raw_frame(self, frame: np.ndarray) -> None:
        """Compress clean un-annotated frame to JPEG for client-side canvas viewports."""
        ret, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if ret:
            with self.manager._lock:
                self.manager._latest_raw_jpeg = buf.tobytes()

    def _encode_annotated_frame(
        self, frame: np.ndarray, tracks: dict[int, Any], measured_fps: float,
    ) -> np.ndarray:
        """Render floating overlays and compress annotated frame to JPEG."""
        annotated = self.manager._overlay_renderer.render(
            frame=frame,
            tracks=tracks,
            overlays=self.manager.overlays,
            camera_id=self.manager.camera_id,
            measured_fps=measured_fps,
            start_time=self.manager.start_time,
            analytics=self.manager.analytics,
            rsac_manager=self.manager.rsac_manager,
            homography=self.manager.homography,
            draw_heatmap=self.manager.draw_heatmap,
        )
        ret, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if ret:
            with self.manager._lock:
                self.manager._latest_jpeg = buf.tobytes()
        return annotated

    def _build_telemetry(
        self,
        tracks: dict[int, Any],
        curr_t: float,
        measured_fps: float,
        shape: tuple[int, ...],
        frame_count: int,
        *,
        step_res: Any = None,
    ) -> dict[str, Any]:
        """Construct comprehensive telemetry payload with ground plane projections."""
        return build_stream_telemetry(
            self.manager, tracks, curr_t, measured_fps, shape, frame_count, step_res=step_res
        )
