#!/usr/bin/env python3
"""Unit tests for Step 3 Milestone 2: debug runtime contention, stall watchdog, AI lag, and replay cache."""

import asyncio
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

from dashboard import server
from dashboard.routers.streaming import _wait_for_frame_or_shutdown
from dashboard.services.async_inference_worker import AsyncInferenceWorker, build_live_step_result
from dashboard.services.debug_session import (
    StructuredJsonlHandler,
    install_debug_runtime,
    prepare_debug_session_env,
    uninstall_debug_runtime,
)
from dashboard.services.debug_watchdog import EventLoopStallWatchdog
from dashboard.services.file_detection_replay import FileDetectionReplayProvider
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.pipeline import FrameStepResult
from intelligent_tracker.pipeline.analytics_scheduler import AnalyticsScheduler


class _StubProcessor:
    """Fast synthetic processor for paced inference lag tests."""

    def step(self, frame: np.ndarray, timestamp: float = 0.0, max_dim: int | None = None) -> FrameStepResult:
        return FrameStepResult(frame=frame, tracks={}, timestamp=timestamp, fps=15.0, frame_count=1)


class TestStep3DebugPerfAndLag(unittest.TestCase):
    """Verify OBS-049 debug runtime overhead, stall watchdog, scheduler-aware lag, and replay refresh."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.addCleanup(uninstall_debug_runtime)

    def test_prepare_debug_session_env_asyncio_debug_opt_in(self) -> None:
        debug_dir = self.tmp_dir / "dbg_env"
        base_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONASYNCIODEBUG", "IT_ASYNCIO_DEBUG")}
        with patch.dict(os.environ, base_env, clear=True):
            env_default = prepare_debug_session_env(debug_dir, clean=False)
            self.assertNotIn("PYTHONASYNCIODEBUG", env_default)
            self.assertNotIn("PYTHONASYNCIODEBUG", os.environ)

            env_flag = prepare_debug_session_env(debug_dir, clean=False, asyncio_debug=True)
            self.assertEqual(env_flag["PYTHONASYNCIODEBUG"], "1")
            self.assertEqual(os.environ["PYTHONASYNCIODEBUG"], "1")

        env_from_var = dict(base_env, IT_ASYNCIO_DEBUG="1")
        with patch.dict(os.environ, env_from_var, clear=True):
            env_inherited = prepare_debug_session_env(debug_dir, clean=False)
            self.assertEqual(env_inherited["PYTHONASYNCIODEBUG"], "1")

    def test_server_debug_console_log_level_and_verbose_override(self) -> None:
        debug_dir = self.tmp_dir / "srv_dbg"
        args_default = server.parse_args(["--local", "--debug", "--no-reload", "--debug-dir", str(debug_dir)])
        self.assertFalse(args_default.asyncio_debug)
        self.assertFalse(args_default.verbose_console)

        captured_kwargs: list[dict] = []
        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(server.process_supervisor, "assign_to_job_object"),
            patch.object(server, "preflight_port_check", return_value=True),
            patch.object(server.uvicorn, "run", side_effect=lambda app, **kw: captured_kwargs.append(kw)),
        ):
            server.main(["--local", "--debug", "--no-reload", "--debug-dir", str(debug_dir)])
            server.main(["--local", "--debug", "--verbose-console", "--no-reload", "--debug-dir", str(debug_dir)])

        self.assertEqual(captured_kwargs[0]["log_level"], "info")
        self.assertEqual(captured_kwargs[1]["log_level"], "debug")

    def test_structured_jsonl_handler_burst_throttling_and_console_clamp(self) -> None:
        jsonl_path = self.tmp_dir / "events.jsonl"
        handler = StructuredJsonlHandler(jsonl_path, level=logging.WARNING, burst_window_s=5.0, burst_limit=4)
        self.addCleanup(handler.close)

        rec = logging.LogRecord("test.burst", logging.WARNING, __file__, 10, "Repeated warning", (), None)
        for _ in range(10):
            handler.emit(rec)
        handler.close()

        lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 4)
        self.assertEqual(handler.dropped_count, 6)

        root = logging.getLogger()
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(logging.DEBUG)
        root.addHandler(stream_handler)
        self.addCleanup(root.removeHandler, stream_handler)
        with patch.dict(os.environ, {"IT_VERBOSE_CONSOLE": "0"}, clear=False):
            install_debug_runtime(self.tmp_dir / "clamp_dbg")
            self.assertEqual(stream_handler.level, logging.INFO)
            self.assertEqual(logging.getLogger("watchfiles").level, logging.WARNING)

    def test_event_loop_stall_watchdog_detects_stall_and_stops_cleanly(self) -> None:
        fault_log = self.tmp_dir / "faulthandler.log"

        async def _exercise() -> tuple[int, float, float]:
            loop = asyncio.get_running_loop()
            wd = EventLoopStallWatchdog(
                fault_log,
                loop=loop,
                interval_s=0.05,
                stall_threshold_ms=30.0,
                throttle_s=0.0,
            )
            started = wd.start(loop=loop)
            self.assertTrue(started)
            try:
                # Block the event loop briefly via a synchronous spin while watchdog probes it
                blocker_done = threading.Event()
                timer = threading.Timer(0.12, blocker_done.set)
                timer.start()
                try:
                    blocker_done.wait(timeout=0.3)
                finally:
                    timer.cancel()
                await asyncio.sleep(0.08)
            finally:
                t_stop = time.monotonic()
                wd.stop(timeout=1.0)
                stop_ms = (time.monotonic() - t_stop) * 1000.0
            return wd.stall_count, wd.last_stall_ms, stop_ms

        stall_count, last_stall_ms, stop_ms = asyncio.run(_exercise())
        self.assertGreaterEqual(stall_count, 1)
        self.assertGreaterEqual(last_stall_ms, 30.0)
        self.assertLess(stop_ms, 500.0)
        self.assertTrue(fault_log.is_file())
        self.assertIn("EventLoopStallWatchdog", fault_log.read_text(encoding="utf-8"))

    def test_scheduler_aware_inference_lag_paced_vs_stalled(self) -> None:
        scheduler = AnalyticsScheduler()
        worker = AsyncInferenceWorker(_StubProcessor(), scheduler=scheduler, camera_id="cam_synth")
        frame = np.zeros((120, 160, 3), dtype=np.uint8)

        worker._execute_step(frame, wall_ts=1700000000.0, mono_ts=10.0, seq=1)
        cached = worker.get_latest_result()
        self.assertIsNotNone(cached)
        self.assertIsNotNone(getattr(cached, "_inference_done_mono_ts", None))
        self.assertGreaterEqual(getattr(cached, "_inference_duration_ms", -1.0), 0.0)

        # Within P0 15 FPS cadence (66.7ms): lag should be well under 80ms
        res_ok = build_live_step_result(
            worker, frame, now=10.060, frame_seq=3, run_vision=True,
            scheduler=scheduler, camera_id="cam_synth", mode="focus_only", is_focused=True,
        )
        self.assertLess(getattr(res_ok, "inference_lag_ms", 999.0), 80.0)

        # Stalled >= 180ms beyond P0 15 FPS cadence (66.7ms + 193.3ms = 260ms): triggers lag badge threshold
        res_stalled = build_live_step_result(
            worker, frame, now=10.260, frame_seq=9, run_vision=True,
            scheduler=scheduler, camera_id="cam_synth", mode="focus_only", is_focused=True,
        )
        self.assertGreaterEqual(getattr(res_stalled, "inference_lag_ms", 0.0), 180.0)

    def test_file_detection_replay_detects_cross_connection_pragma_data_version(self) -> None:
        db_path = str(self.tmp_dir / "cross_conn_replay.db")
        db_reader = TrackerDB(db_path)
        db_writer = TrackerDB(db_path)
        self.addCleanup(db_reader.close)
        self.addCleanup(db_writer.close)

        vs = type("VS", (), {"is_file": True, "source": "sample_clip.mp4", "source_fps": 30.0})()
        provider = FileDetectionReplayProvider(db_reader, vs, empty_retry_ttl_s=60.0)
        self.assertFalse(provider.ensure_loaded())

        # Write from a separate SQLite connection (simulating VideoIndexer / video_report_store)
        db_writer.save_video_run(
            video_filename="sample_clip.mp4",
            report={"total_frames": 10},
            frame_detections=[{"frame": 0, "time": 0.0, "tracks": [{"id": 1, "bbox": [10, 10, 30, 30]}]}],
            source_fps=30.0,
            source_resolution=[640, 480],
        )

        # Reader connection must detect PRAGMA data_version bump immediately despite 60s empty TTL
        self.assertTrue(provider.ensure_loaded())
        step = provider.build_step_result(np.zeros((480, 640, 3), dtype=np.uint8), now=1700000001.0, frame_seq=1)
        self.assertIsNotNone(step)
        assert step is not None
        self.assertEqual(getattr(step, "inference_lag_ms", -1.0), 0.0)
        self.assertEqual(len(step.tracks), 1)

    def test_streaming_wait_for_frame_or_shutdown_wakes_on_frame_and_shutdown(self) -> None:
        async def _run() -> tuple[bool, bool]:
            frame_evt = asyncio.Event()
            shutdown_evt = asyncio.Event()
            frame_evt.set()
            r_frame = await _wait_for_frame_or_shutdown(frame_evt, shutdown_evt, timeout=0.5)

            frame_evt.clear()
            loop = asyncio.get_running_loop()
            loop.call_later(0.03, shutdown_evt.set)
            r_shutdown = await _wait_for_frame_or_shutdown(frame_evt, shutdown_evt, timeout=0.5)
            return r_frame, r_shutdown

        r_frame, r_shutdown = asyncio.run(_run())
        self.assertFalse(r_frame)
        self.assertTrue(r_shutdown)


if __name__ == "__main__":
    unittest.main()
