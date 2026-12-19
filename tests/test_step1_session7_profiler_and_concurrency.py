"""Unit & integration tests for Step 1 (Session 7) Milestone 2.

Covers StageProfiler metrics, FrameProcessor stage timings, telemetry optional
perf fields, ProcessMonitorService profiler payloads, ProcessMonitorPerf Node VM
rendering, StreamRecordingController buffer cap & lock-free writer calls,
RollingDvrWriter non-deadlocking release on stalled FFmpeg pipes, and
StreamManager.stop() teardown join timeout alignment.
"""

import ast
import inspect
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np

from dashboard.services.auth_service import AuthContext, Role
from dashboard.services.live_recording_metadata import capture_step_snapshot, create_live_stats
from dashboard.services.process_monitor_service import ProcessMonitorService
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.services.stream_telemetry import build_stream_telemetry
from dashboard.stream_manager import StreamManager
from intelligent_tracker.pipeline.bundle import PipelineBundle
from intelligent_tracker.pipeline.config import PipelineConfig
from intelligent_tracker.pipeline.frame_processor import FrameProcessor
from intelligent_tracker.pipeline.stage_profiler import StageProfiler
from intelligent_tracker.video.dvr_ring import _stop_ffmpeg_process

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestStageProfilerAndTelemetry(unittest.TestCase):
    """Tests for StageProfiler, FrameProcessor timings, telemetry, and monitor."""

    def test_stage_profiler_ewma_p95_fps_drops_and_bottleneck(self) -> None:
        prof = StageProfiler(window_size=20, ewma_alpha=0.5)
        for i in range(10):
            prof.record_worker_frame(now=100.0 + i * 0.05)
            prof.record_ai_frame(now=100.0 + i * 0.1)
            prof.record_stages({"detect_ms": 12.0 + i, "track_ms": 1.5, "encode_ms": 3.0})
        prof.update_source_stats(capture_fps=29.8, frames_captured=90, frames_dropped=10, replay_reloads=1)
        snap = prof.snapshot(now=100.9)
        self.assertEqual(snap["capture_fps"], 29.8)
        self.assertGreater(snap["worker_fps"], 15.0)
        self.assertGreater(snap["ai_fps"], 8.0)
        self.assertEqual(snap["drop_rate_pct"], 10.0)
        self.assertEqual(snap["bottleneck"], "frame_drops")
        self.assertGreater(snap["stage_p95_ms"]["detect_ms"], snap["stage_ms"]["detect_ms"] - 1.0)
        prof.update_source_stats(replay_reloads=3)
        self.assertEqual(prof.snapshot(now=100.9)["bottleneck"], "replay_reload")

    def test_stage_profiler_uses_monotonic_clock_only(self) -> None:
        src = (REPO_ROOT / "intelligent_tracker/pipeline/stage_profiler.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        time_calls = [
            f"{node.func.value.id}.{node.func.attr}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "time"
        ]
        self.assertTrue(time_calls)
        self.assertTrue(all(c == "time.monotonic" for c in time_calls), f"Unexpected clock calls: {time_calls}")

    def test_frame_processor_records_stage_timings_and_telemetry_exposes_them(self) -> None:
        det = SimpleNamespace(detect=lambda _f: [])
        trk = SimpleNamespace(update=lambda _d, timestamp=0.0: {}, tracks={})
        ana = SimpleNamespace(update=lambda _t, timestamp=0.0, current_frame=None: {}, zones={}, tripwires={})
        bundle = PipelineBundle(
            config=PipelineConfig(camera_id="cam_t"), detector=det, tracker=trk, analytics=ana,  # type: ignore[arg-type]
        )
        proc = FrameProcessor(bundle)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        proc.step(frame, timestamp=1700000000.0)
        snap = proc.profiler.snapshot()
        for key in ("detect_ms", "track_ms", "analytics_ms", "reid_ms"):
            self.assertIn(key, snap["stage_ms"])
        mgr = SimpleNamespace(
            camera_id="cam_t", overlays={}, analytics=ana, event_bus=None, homography=None,
            is_armed=False, _stage_profiler=proc.profiler,
        )
        tel = build_stream_telemetry(mgr, {}, 1700000000.0, 29.4, frame.shape, 1)
        self.assertEqual(tel["fps"], 29.4)
        self.assertIn("ai_fps", tel)
        self.assertIn("worker_fps", tel)
        self.assertIn("drop_rate_pct", tel)
        self.assertIn("stage_ms", tel)

    def test_process_monitor_surfaces_profiler_for_admin_only(self) -> None:
        prof = StageProfiler()
        prof.record_stages({"detect_ms": 14.5, "encode_ms": 2.0})
        prof.update_source_stats(capture_fps=30.0, frames_captured=100, frames_dropped=0, replay_reloads=1)
        stream = SimpleNamespace(
            _stage_profiler=prof, is_running=True,
            _latest_telemetry={"fps": 30.0, "inference_lag_ms": 12.0, "priority_tier": "P0"},
        )
        pool = SimpleNamespace(streams={"cam_01": stream}, _lock=threading.Lock())
        svc = ProcessMonitorService()
        admin_ctx = AuthContext(role=Role.ADMIN, subject="adm", auth_method="test", auth_mode="local", authenticated=True)
        view_ctx = AuthContext(role=Role.VIEW, subject="usr", auth_method="test", auth_mode="local", authenticated=True)
        admin_snap = svc.get_snapshot(admin_ctx, pool=pool)
        cam_entry = admin_snap["live_ai"]["cameras"][0]
        self.assertEqual(cam_entry["profiler"]["capture_fps"], 30.0)
        self.assertEqual(cam_entry["profiler"]["bottleneck"], "detect")
        view_snap = svc.get_snapshot(view_ctx, pool=pool)
        self.assertEqual(view_snap["live_ai"]["cameras"], [])


class TestConcurrencyAndPerfUi(unittest.TestCase):
    """Tests for buffer cap, lock-free recording status, DVR kill, stop timeout, and UI."""

    def test_recorded_frames_cap_bounds_in_memory_list(self) -> None:
        frames: list[dict[str, object]] = []
        stats = create_live_stats()
        img = np.zeros((100, 120, 3), dtype=np.uint8)
        trk = SimpleNamespace(to_dict=lambda: {"track_id": 1, "bbox": [10, 10, 20, 20], "label": "person"})
        for idx in range(15):
            step = SimpleNamespace(frame=img, tracks={1: trk}, detections=[], identifications=[], analytics={}, timestamp=float(idx))
            capture_step_snapshot(step, img, {"fps": 10.0}, frames, stats, max_recorded_frames=5)
        self.assertIsInstance(frames, list)
        self.assertEqual(len(frames), 5)
        self.assertEqual(frames[-1]["frame"], 14)

    def test_recording_controller_reads_writer_outside_lock(self) -> None:
        with tempfile.TemporaryDirectory(prefix="it_rec_lock_") as tmp:
            ctrl = StreamRecordingController("cam_l", output_dir=tmp, auto_transcode=False)
            events: list[str] = []

            class _SpyLock:
                def __init__(self) -> None:
                    self.depth = 0
                def __enter__(self) -> "_SpyLock":
                    self.depth += 1
                    return self
                def __exit__(self, *_a: object) -> None:
                    self.depth -= 1

            spy = _SpyLock()
            ctrl._lock = spy  # type: ignore[assignment]

            class _LockSpyWriter:
                frames_written = 0
                @property
                def is_open(self) -> bool:
                    events.append(f"open:{spy.depth}")
                    return True
                def snapshot(self) -> dict[str, object]:
                    events.append(f"snap:{spy.depth}")
                    return {"frames_written": 0, "is_open": True}

            ctrl._writer = _LockSpyWriter()  # type: ignore[assignment]
            ctrl._active_meta = {"recording_id": "r1", "processing_mode": "focus_only", "annotated": True}
            self.assertTrue(ctrl.is_recording)
            self.assertTrue(ctrl.needs_annotated_frames)
            self.assertEqual(ctrl.status()["frames_written"], 0)
            self.assertEqual(events, ["open:0", "open:0", "snap:0", "open:0"])

    def test_stop_ffmpeg_process_terminates_stalled_pipe_without_deadlock(self) -> None:
        io_lock = threading.Lock()
        io_lock.acquire()
        terminated = threading.Event()
        fake_proc = MagicMock()
        fake_proc.stdin = MagicMock()
        fake_proc.stderr = MagicMock()
        fake_proc.terminate.side_effect = lambda: terminated.set()
        fake_proc.wait.return_value = 0

        def _release_after_term() -> None:
            if terminated.wait(timeout=1.5):
                io_lock.release()

        unblocker = threading.Thread(target=_release_after_term, daemon=True)
        unblocker.start()
        t0 = time.monotonic()
        _stop_ffmpeg_process(fake_proc, None, io_lock=io_lock)
        elapsed = time.monotonic() - t0
        unblocker.join(timeout=1.0)
        self.assertTrue(terminated.is_set(), "terminate() must fire when io_lock is held by stalled writer")
        self.assertLess(elapsed, 2.0)

    def test_stream_manager_stop_join_timeout_exceeds_worker_teardown(self) -> None:
        src = inspect.getsource(StreamManager.stop)
        tree = ast.parse(src.lstrip())
        timeouts = [
            float(kw.value.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"
            for kw in node.keywords
            if kw.arg == "timeout" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float))
        ]
        self.assertTrue(timeouts, "StreamManager.stop() must pass explicit join(timeout=...)")
        self.assertGreaterEqual(max(timeouts), 2.2)

    def test_process_monitor_perf_js_renders_bottlenecks_and_stages(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")
        js_src = (REPO_ROOT / "dashboard/static/js/process_monitor_perf.js").read_text(encoding="utf-8")
        driver = (
            "const vm = require('vm');\n"
            "const els = { 'pm-perf-list': { innerHTML: '' } };\n"
            "const ctx = { window: {}, document: { getElementById: (id) => els[id] || null } };\n"
            f"vm.runInNewContext({json.dumps(js_src)}, ctx);\n"
            "ctx.window.ProcessMonitorPerf.render({ cameras: [{ camera_id: 'cam_01', inference_lag_ms: 250, "
            "profiler: { capture_fps: 30, worker_fps: 18, ai_fps: 9, drop_rate_pct: 12.5, replay_reloads: 3, "
            "bottleneck: 'replay_reload', stage_ms: { detect_ms: 14.2, track_ms: 1.1, reid_ms: 2.0, analytics_ms: 0.8, encode_ms: 4.5, telemetry_ms: 0.6 }, "
            "stage_p95_ms: { detect_ms: 22.0 } } }] });\n"
            "const html = els['pm-perf-list'].innerHTML;\n"
            "if (!html.includes('Cap 30.0 / Wkr 18.0 / AI 9.0 FPS')) throw new Error('missing fps trio');\n"
            "if (!html.includes('replay reload')) throw new Error('missing bottleneck badge');\n"
            "if (!html.includes('det 14.2ms')) throw new Error('missing stage chip');\n"
            "if (!html.includes('is-crit')) throw new Error('missing crit severity');\n"
            "console.log('OK');\n"
        )
        proc = subprocess.run([node, "-"], input=driver, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
