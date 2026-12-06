"""Milestone 1 tests: Entity serializer, DVR lock/disk/remux concurrency, sighting dedup, teardown & wipe guard."""

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.routers.analytics import _fetch_entity_details
from dashboard.services.admin_config_service import AdminConfigService
from dashboard.services.async_inference_worker import AsyncInferenceWorker, _merge_cached_step_result
from dashboard.services.live_recording_metadata import capture_step_snapshot, create_live_stats
from dashboard.services.recording_dvr_bridge import create_recording_writer
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.stream_manager import StreamManager
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.pipeline import FrameStepResult
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter, _stop_ffmpeg_process
from intelligent_tracker.video.writers import PipelineVideoWriter


def _make_fake_popen():
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.closed = False
    proc.stderr = MagicMock()
    proc.stderr.closed = False
    proc.stderr.read.return_value = b""
    proc.poll.return_value = None
    proc.wait.return_value = 0
    return proc


def _probe_lock_free(lock: threading.RLock) -> bool:
    result: list[bool] = []

    def _worker():
        acquired = lock.acquire(blocking=False)
        result.append(acquired)
        if acquired:
            lock.release()

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=2.0)
    return result == [True]


def _start_stub_inference_worker(case: unittest.TestCase) -> tuple[AsyncInferenceWorker, threading.Event]:
    """Start an AsyncInferenceWorker backed by a deterministic stub processor."""
    step_done = threading.Event()
    calls = [0]

    def _fake_step(frame, timestamp=0.0, max_dim=1280):
        calls[0] += 1
        step_done.set()
        return FrameStepResult(
            frame=frame,
            tracks={},
            analytics={"alerts": [{"type": "zone_breach", "step": calls[0]}]},
            identifications=[{"entity_id": 7, "entity_name": "Bob", "category": "person", "confidence": 0.91}],
            timestamp=timestamp,
            fps=10.0,
        )

    worker = AsyncInferenceWorker(SimpleNamespace(step=_fake_step))
    worker.start()
    case.addCleanup(worker.stop)
    return worker, step_done


class TestEntitySerializerAndDvrConcurrency(unittest.TestCase):
    """Verify AUD-01..AUD-05 and AUD-12 runtime concurrency and serialization contracts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)

    def test_fetch_entity_details_strips_ndarray_embeddings(self) -> None:
        db = TrackerDB(str(self.tmp_dir / "tracker.db"))
        self.addCleanup(db.close)
        eid = db.add_entity("Alice", category="person")
        emb = np.ones((2560,), dtype=np.float32)
        db.add_signature(eid, emb)

        details = _fetch_entity_details(db, eid)
        encoded = json.dumps(details)
        parsed = json.loads(encoded)
        self.assertEqual(parsed["name"], "Alice")
        self.assertEqual(len(parsed["signatures"]), 1)
        sig = parsed["signatures"][0]
        self.assertNotIn("embedding", sig)
        self.assertNotIn("feature_vector", sig)
        self.assertEqual(sig["dim"], 2560)

    def test_stream_recording_start_and_auto_finalize_keep_lock_free(self) -> None:
        start_lock_free: list[bool] = []
        release_lock_free: list[bool] = []

        class _FakeAutoLimitWriter:
            def __init__(self, out_path, **kwargs):
                start_lock_free.append(_probe_lock_free(ctrl._lock))
                self.is_open = True
                self.needs_finalize = False
                self.output_path = out_path
                self.frames = 0

            def write(self, _frame):
                self.frames += 1
                if self.frames >= 2:
                    self.is_open = False
                    self.needs_finalize = True
                return True

            def release(self):
                release_lock_free.append(_probe_lock_free(ctrl._lock))
                self.needs_finalize = False

            def snapshot(self):
                return {"width": 64, "height": 48, "fps": 10.0, "frames_written": self.frames}

        ctrl = StreamRecordingController(
            "cam_lock", output_dir=str(self.tmp_dir), writer_factory=_FakeAutoLimitWriter, auto_transcode=False,
        )
        ctrl.start(filename="lock_test.mp4", resolution=(64, 48), max_frames=2)
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        ctrl.write_frame(frame)
        ctrl.write_frame(frame)

        self.assertEqual(start_lock_free, [True])
        self.assertEqual(release_lock_free, [True])
        self.assertFalse(ctrl.is_recording)

    def test_rolling_dvr_write_sets_needs_finalize_without_blocking_release(self) -> None:
        cfg = DvrRingConfig(
            dvr_id="dvr_lim", dvr_dir=self.tmp_dir / ".dvr" / "dvr_lim",
            output_path=self.tmp_dir / "out.mp4", fps=10.0, resolution=(64, 48),
            ffmpeg_bin="ffmpeg", max_frames=1,
        )
        with patch("intelligent_tracker.video.dvr_ring.subprocess.Popen", return_value=_make_fake_popen()):
            writer = RollingDvrWriter(cfg)
        with patch.object(writer, "release", wraps=writer.release) as spy_rel:
            ok = writer.write(np.zeros((48, 64, 3), dtype=np.uint8))
            self.assertTrue(ok)
            self.assertTrue(writer.needs_finalize)
            self.assertFalse(writer.is_open)
            spy_rel.assert_not_called()
        with patch("intelligent_tracker.video.dvr_ring.remux_hls_to_mp4", return_value=True):
            writer.release()
        self.assertFalse(writer.needs_finalize)

    def test_stop_ffmpeg_process_kills_on_terminate_timeout(self) -> None:
        proc = _make_fake_popen()
        proc.wait.side_effect = [
            subprocess.TimeoutExpired("ffmpeg", 15),
            subprocess.TimeoutExpired("ffmpeg", 5),
            0,
        ]
        _stop_ffmpeg_process(proc, None)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()

    def test_dvr_manifest_is_cached_without_per_frame_disk_glob(self) -> None:
        cfg = DvrRingConfig(
            dvr_id="dvr_cache", dvr_dir=self.tmp_dir / ".dvr" / "dvr_cache",
            output_path=self.tmp_dir / "cache.mp4", fps=10.0, resolution=(64, 48),
            ffmpeg_bin="ffmpeg",
        )
        with patch("intelligent_tracker.video.dvr_ring.subprocess.Popen", return_value=_make_fake_popen()):
            writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        first = writer.dvr_manifest()
        self.assertEqual(first["dvr_id"], "dvr_cache")
        with patch.object(writer, "_enforce_cap_and_sync") as spy_sync:
            for _ in range(25):
                m = writer.dvr_manifest()
                self.assertEqual(m["dvr_id"], "dvr_cache")
            spy_sync.assert_not_called()

    def test_failed_remux_does_not_persist_orphan_live_capture_run(self) -> None:
        db = TrackerDB(str(self.tmp_dir / "remux.db"))
        self.addCleanup(db.close)
        cfg = DvrRingConfig(
            dvr_id="dvr_fail", dvr_dir=self.tmp_dir / ".dvr" / "dvr_fail",
            output_path=self.tmp_dir / "missing_remux.mp4", fps=10.0, resolution=(64, 48),
            ffmpeg_bin="ffmpeg",
        )
        with patch("intelligent_tracker.video.dvr_ring.subprocess.Popen", return_value=_make_fake_popen()):
            dvr_writer = RollingDvrWriter(cfg)

        def _fake_create(*args, **kwargs):
            return dvr_writer, "dvr_fail"

        ctrl = StreamRecordingController("cam_remux", output_dir=str(self.tmp_dir), db_getter=lambda: db, auto_transcode=False)
        with patch("dashboard.services.stream_recording.create_recording_writer", side_effect=_fake_create):
            ctrl.start(filename="missing_remux.mp4", resolution=(64, 48))
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        step = FrameStepResult(frame=frame, tracks={}, analytics={}, identifications=[], timestamp=time.time(), fps=10.0)
        ctrl.write_frame(frame, step_res=step)
        with patch("intelligent_tracker.video.dvr_ring.remux_hls_to_mp4", return_value=False):
            meta = ctrl.stop()
        self.assertIsNone(meta.get("report_run_id"))
        self.assertTrue(meta.get("remux_failed"))
        self.assertEqual(db.list_video_runs(), [])

    def test_dvr_disabled_uses_pipeline_video_writer(self) -> None:
        cfg_svc = AdminConfigService(settings_path=self.tmp_dir / "settings.yaml")
        cfg_svc.update_settings({"dvr": {"enabled": False}})
        with patch("dashboard.services.admin_config_service.get_admin_config_service", return_value=cfg_svc):
            writer, dvr_id = create_recording_writer(
                "cam_nodvr", str(self.tmp_dir / "plain.mp4"),
                fps=10.0, resolution=(64, 48), max_frames=5, max_duration_s=None,
                writer_factory=PipelineVideoWriter,
            )
        self.addCleanup(writer.release)
        self.assertIsNone(dvr_id)
        self.assertIsInstance(writer, PipelineVideoWriter)

    def test_async_inference_and_live_metadata_deduplicate_cached_sightings_and_alerts(self) -> None:
        worker, step_done = _start_stub_inference_worker(self)

        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        worker.submit(frame, timestamp=1000.0)
        self.assertTrue(step_done.wait(timeout=2.0))
        time.sleep(0.05)

        stats = create_live_stats()
        recorded: list[dict] = []
        meta = {"fps": 10.0}
        for i in range(1, 6):
            merged = _merge_cached_step_result(worker, frame, float(i), 1000.0 + i * 0.1, i, None, None, "cam_0", False)
            capture_step_snapshot(merged, frame, meta, recorded, stats)

        self.assertEqual(stats["frames_processed"], 5)
        self.assertEqual(stats["total_sightings"], 1)
        self.assertEqual(len(stats["alerts"]), 1)

        step_done.clear()
        worker.submit(frame, timestamp=1001.0)
        self.assertTrue(step_done.wait(timeout=2.0))
        time.sleep(0.05)
        merged2 = _merge_cached_step_result(worker, frame, 6.0, 1001.0, 6, None, None, "cam_0", False)
        capture_step_snapshot(merged2, frame, meta, recorded, stats)
        self.assertEqual(stats["total_sightings"], 2)
        self.assertEqual(len(stats["alerts"]), 2)

    def test_stream_manager_stop_joins_at_least_1_5s_before_bundle_close(self) -> None:
        order: list[str] = []
        join_timeouts: list[float] = []
        mgr = StreamManager.__new__(StreamManager)
        mgr._running = True
        mgr._stop_event = threading.Event()
        mgr.camera_id = "cam_stop"
        mgr.video_source = None
        mgr.notify_frame_ready = lambda: None
        mgr._recording_controller = None

        fake_thread = MagicMock()
        fake_thread.is_alive.return_value = True

        def _fake_join(timeout=None):
            join_timeouts.append(float(timeout or 0.0))
            order.append("join")

        fake_thread.join.side_effect = _fake_join
        mgr._thread = fake_thread
        mgr._pipeline_bundle = SimpleNamespace(close=lambda: order.append("bundle_close"))
        mgr.event_pipeline = None

        mgr.stop()
        self.assertEqual(order, ["join", "bundle_close"])
        self.assertGreaterEqual(join_timeouts[0], 1.5)

    def test_wipe_videos_guarded_against_active_recordings_and_transcodes(self) -> None:
        dvr_active = SimpleNamespace(list_sessions=lambda active_only=True: [{"dvr_id": "d1"}])
        dvr_idle = SimpleNamespace(list_sessions=lambda active_only=True: [])
        pool_recording = SimpleNamespace(streams={"cam_0": SimpleNamespace(is_recording=True)})
        pool_idle = SimpleNamespace(streams={"cam_0": SimpleNamespace(is_recording=False)})
        jobs_transcoding = SimpleNamespace(list_jobs=lambda active_only=True: [SimpleNamespace(job_type="transcode")])
        jobs_idle = SimpleNamespace(list_jobs=lambda active_only=True: [])

        svc_dvr = AdminConfigService(settings_path=self.tmp_dir / "s1.yaml", dvr_service=dvr_active, camera_pool=pool_idle, video_job_manager=jobs_idle)
        with self.assertRaises(ValueError):
            svc_dvr.wipe_custom_data(["videos"], "WIPE", base_dir=self.tmp_dir)

        svc_rec = AdminConfigService(settings_path=self.tmp_dir / "s2.yaml", dvr_service=dvr_idle, camera_pool=pool_recording, video_job_manager=jobs_idle)
        with self.assertRaises(ValueError):
            svc_rec.wipe_custom_data(["videos"], "WIPE", base_dir=self.tmp_dir)

        svc_job = AdminConfigService(settings_path=self.tmp_dir / "s3.yaml", dvr_service=dvr_idle, camera_pool=pool_idle, video_job_manager=jobs_transcoding)
        with self.assertRaises(ValueError):
            svc_job.wipe_custom_data(["videos"], "WIPE", base_dir=self.tmp_dir)

        svc_ok = AdminConfigService(settings_path=self.tmp_dir / "s4.yaml", dvr_service=dvr_idle, camera_pool=pool_idle, video_job_manager=jobs_idle)
        res = svc_ok.wipe_custom_data(["videos"], "WIPE", base_dir=self.tmp_dir)
        self.assertEqual(res["status"], "ok")


if __name__ == "__main__":
    unittest.main()
