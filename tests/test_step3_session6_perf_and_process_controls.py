"""Step 3 Session 6 tests: Full Realtime throughput scaling & ONNX session pooling."""

import os
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.services.multiview.thumbnail_cache import ThumbnailCache
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.services.stream_worker import StreamWorker
from dashboard.services.stream_worker_io import AsyncThumbnailDispatcher, resolve_raw_frame_ref
from intelligent_tracker import onnx_session_pool as pool_mod
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.detectors.onnx_detector import OnnxDetector
from intelligent_tracker.detectors.yunet import YuNetFaceDetector
from intelligent_tracker.matching._reid_cadence import ReidCadencePolicy, resolve_reid_cadence_intervals
from intelligent_tracker.matching.gallery import GalleryMatcher
from intelligent_tracker.pipeline import FrameStepResult, PipelineConfig
from intelligent_tracker.pipeline.analytics_scheduler import (
    AnalyticsScheduler,
    LoadShedStage,
    PriorityTier,
)
from intelligent_tracker.pipeline.bundle import build_reid
from intelligent_tracker.reid.dual import DualModelFeatureExtractor
from intelligent_tracker.reid.onnx_extractor import OnnxReIDExtractor
from intelligent_tracker.tracker import Track


def _make_fake_ort_session(input_shape=(1, 3, 640, 640), out_shape=(1, 84, 8400)):
    """Create a lightweight mock InferenceSession with provider/input/output metadata."""
    sess = MagicMock()
    sess.get_providers.return_value = ["CPUExecutionProvider"]
    inp = MagicMock(name="inp", shape=list(input_shape))
    inp.name = "images"
    out = MagicMock(name="out", shape=list(out_shape))
    out.name = "output0"
    sess.get_inputs.return_value, sess.get_outputs.return_value = [inp], [out]
    return sess


class TestOnnxSessionPoolAndThreadSafety(unittest.TestCase):
    """Verify shared ONNX session reuse, thread tuning, and concurrent YuNet/DualModel safety."""

    def setUp(self) -> None:
        pool_mod.clear_shared_onnx_sessions()
        self.addCleanup(pool_mod.clear_shared_onnx_sessions)

    def test_compute_onnx_thread_budget_bounds_and_env_overrides(self) -> None:
        with patch("os.cpu_count", return_value=16), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IT_ONNX_INTRA_THREADS", None)
            os.environ.pop("IT_ONNX_INTER_THREADS", None)
            self.assertEqual(pool_mod.compute_onnx_thread_budget(), (2, 1))
        with patch.dict(os.environ, {"IT_ONNX_INTRA_THREADS": "3", "IT_ONNX_INTER_THREADS": "2"}):
            self.assertEqual(pool_mod.compute_onnx_thread_budget(), (3, 2))
        self.assertEqual(pool_mod.compute_onnx_thread_budget(intra_op_num_threads=4, inter_op_num_threads=2), (4, 2))

    def test_shared_session_reuses_single_instance_under_concurrency(self) -> None:
        created: list[tuple[str, Any, list[str]]] = []
        created_lock = threading.Lock()

        def fake_ctor(model_path, sess_options=None, providers=None):
            time.sleep(0.02)
            sess = _make_fake_ort_session()
            with created_lock:
                created.append((model_path, sess_options, list(providers or [])))
            return sess

        with (
            patch("onnxruntime.get_available_providers", return_value=["CPUExecutionProvider"]),
            patch("onnxruntime.InferenceSession", side_effect=fake_ctor),
        ):
            results: list[object] = []
            threads = [
                threading.Thread(
                    target=lambda: results.append(
                        pool_mod.get_shared_onnx_session("models/shared_a.onnx", intra_op_num_threads=2, inter_op_num_threads=1)
                    )
                )
                for _ in range(5)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=2.0)

        self.assertEqual(len(created), 1)
        self.assertEqual(len(results), 5)
        self.assertTrue(all(r is results[0] for r in results))
        opts = created[0][1]
        self.assertEqual(opts.intra_op_num_threads, 2)
        self.assertEqual(opts.inter_op_num_threads, 1)
        stats = pool_mod.get_session_pool_stats()
        self.assertEqual(stats["cached_sessions"], 1)
        self.assertEqual(stats["misses"], 1)
        self.assertEqual(stats["hits"], 4)

    def test_onnx_detector_and_reid_share_pooled_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            det_path = os.path.join(tmp, "det.onnx")
            reid_path = os.path.join(tmp, "reid.onnx")
            open(det_path, "wb").close()
            open(reid_path, "wb").close()

            det_sess = _make_fake_ort_session((1, 3, 640, 640), (1, 84, 8400))
            reid_sess = _make_fake_ort_session((1, 3, 256, 128), (1, 512))
            ctor = MagicMock(side_effect=[det_sess, reid_sess])

            with (
                patch("onnxruntime.get_available_providers", return_value=["DirectMLExecutionProvider", "CPUExecutionProvider"]),
                patch("onnxruntime.InferenceSession", ctor),
            ):
                d1 = OnnxDetector(model_path=det_path, intra_op_num_threads=2, inter_op_num_threads=1)
                d2 = OnnxDetector(model_path=det_path, intra_op_num_threads=2, inter_op_num_threads=1)
                r1 = OnnxReIDExtractor(model_path=reid_path, intra_op_num_threads=2, inter_op_num_threads=1)
                r2 = OnnxReIDExtractor(model_path=reid_path, intra_op_num_threads=2, inter_op_num_threads=1)

            self.assertIs(d1.session, d2.session)
            self.assertIs(r1.session, r2.session)
            self.assertEqual(ctor.call_count, 2)
            self.assertIn("DirectMLExecutionProvider", d1.providers)

    def test_yunet_lock_serializes_set_input_size_and_detect_in_dual_model(self) -> None:
        yunet = YuNetFaceDetector.__new__(YuNetFaceDetector)
        yunet._lock = threading.Lock()
        yunet._fallback = None
        active_size = [None]
        errors: list[str] = []

        class _StatefulYn:
            def setInputSize(self, size):
                active_size[0] = size

            def detect(self, frame):
                expected = (frame.shape[1], frame.shape[0])
                time.sleep(0.005)
                if active_size[0] != expected:
                    errors.append(f"mismatch {active_size[0]} != {expected}")
                face = np.array([[4.0, 4.0, 12.0, 12.0, 0.95]], dtype=np.float32)
                return 1, face

        setattr(yunet, "_detector", _StatefulYn())
        primary = MagicMock()
        primary.embedding_dim = 512
        primary.extract_crop.return_value = np.ones(512, dtype=np.float32)
        dual = DualModelFeatureExtractor(primary_extractor=primary, face_detector=yunet)
        self.assertEqual(dual.embedding_dim, 2560)

        crops = [np.full((40 + i * 10, 30 + i * 8, 3), 120, dtype=np.uint8) for i in range(6)]
        vectors: list[np.ndarray] = []
        vec_lock = threading.Lock()

        def worker(crop):
            vec = dual.extract_crop(crop)
            with vec_lock:
                vectors.append(vec)

        threads = [threading.Thread(target=worker, args=(c,)) for c in crops]
        for t in threads: t.start()
        for t in threads: t.join(timeout=2.0)
        self.assertEqual((errors, len(vectors)), ([], 6))
        self.assertTrue(all(v.shape == (2560,) for v in vectors))


class TestAnalyticsSchedulerThroughputScaling(unittest.TestCase):
    """Verify CPU-core-aware AnalyticsScheduler scaling and non-false-ELEVATED shedding."""

    def test_cpu_core_aware_defaults_and_env_overrides(self) -> None:
        with patch("os.cpu_count", return_value=12), patch.dict(os.environ, {}, clear=False):
            for key in ("SCHEDULER_MAX_CONCURRENT_INFERENCES", "SCHEDULER_GLOBAL_FPS_BUDGET", "SCHEDULER_P2_FULL_REALTIME_FPS"):
                os.environ.pop(key, None)
            sched = AnalyticsScheduler()
            self.assertEqual(sched.max_concurrent_inferences, 6)
            self.assertEqual(sched.global_fps_budget, 90.0)
            self.assertEqual(sched.p2_full_realtime_fps, 5.0)

        with patch.dict(
            os.environ,
            {"SCHEDULER_MAX_CONCURRENT_INFERENCES": "3", "SCHEDULER_GLOBAL_FPS_BUDGET": "45.0", "SCHEDULER_P2_FULL_REALTIME_FPS": "6.5"},
        ):
            sched = AnalyticsScheduler()
            self.assertEqual(sched.max_concurrent_inferences, 3)
            self.assertEqual(sched.global_fps_budget, 45.0)
            self.assertEqual(sched.p2_full_realtime_fps, 6.5)

    def test_slot_saturation_under_low_latency_does_not_trip_elevated(self) -> None:
        sched = AnalyticsScheduler(max_concurrent_inferences=3, global_fps_budget=45.0)
        frame = np.zeros((72, 128, 3), dtype=np.uint8)

        # Fill all 3 concurrent slots with low-latency inference history (<100ms).
        sched.record_inference_start("cam_0", now=1.0)
        sched.record_inference_end("cam_0", latency_ms=25.0, now=1.02)
        for idx in range(3):
            sched.record_inference_start(f"cam_{idx}", now=1.05)

        summary = sched.get_summary(now=1.05)
        self.assertEqual(summary["active_inferences"], 3)
        self.assertEqual(summary["load_shed_stage"], LoadShedStage.NORMAL.value)

        # Release one slot -> P2 full_realtime gets 5.0 FPS without false shedding.
        sched.record_inference_end("cam_2", latency_ms=28.0, now=1.08)
        decision = sched.should_schedule_frame("cam_bg", frame, now=1.10, mode="full_realtime")
        self.assertEqual(decision.load_shed_stage, LoadShedStage.NORMAL)
        self.assertEqual(decision.priority_tier, PriorityTier.P2)
        self.assertEqual(decision.target_fps, 5.0)
        self.assertTrue(decision.should_run)

    def test_high_rolling_fps_utilization_still_triggers_elevated_shedding(self) -> None:
        sched = AnalyticsScheduler(max_concurrent_inferences=4, global_fps_budget=10.0)
        frame = np.zeros((72, 128, 3), dtype=np.uint8)
        for idx in range(18):
            t = 10.0 + idx * 0.05
            sched.record_inference_start("cam_busy", now=t)
            sched.record_inference_end("cam_busy", latency_ms=20.0, now=t + 0.01)

        decision = sched.should_schedule_frame("cam_bg", frame, now=11.0, mode="full_realtime")
        self.assertEqual(decision.load_shed_stage, LoadShedStage.ELEVATED)
        self.assertFalse(decision.should_run)
        self.assertEqual(decision.target_fps, 0.0)


class TestReidCadenceAndBundleWiring(unittest.TestCase):
    """Verify per-track Re-ID cadence throttling, contradiction unbinding, and build_reid wiring."""

    def test_locked_track_skips_refreshes_reloads_and_preserves_contradict_m(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = TrackerDB(os.path.join(tmp.name, "cadence.db"))
        self.addCleanup(db.close)
        alice_id, bob_id = db.add_entity("Alice", category="person"), db.add_entity("Bob", category="person")
        v_alice = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        v_bob = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
        db.add_signature(alice_id, v_alice)
        db.add_signature(bob_id, v_bob)
        ext = MagicMock(embedding_dim=4)
        ext.extract.return_value = v_alice
        matcher = GalleryMatcher(
            db=db, extractor=ext, min_track_hits=1, hysteresis_k=1, hysteresis_contradict_m=2,
            reid_locked_interval_s=1.0, reid_unmatched_interval_s=0.35, feature_history_len=1,
        )
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        trk = Track(track_id=7, bbox=(10, 10, 40, 60), label="person", confidence=0.95)
        trk.hits, trk.state = 3, "confirmed"
        matcher.match_tracks({7: trk}, frame, timestamp=10.0)
        self.assertEqual((ext.extract.call_count, getattr(trk, "entity_id", None)), (1, alice_id))
        setattr(trk, "entity_id", None)
        matcher.match_tracks({7: trk}, frame, timestamp=10.4)
        self.assertEqual((ext.extract.call_count, getattr(trk, "entity_id", None)), (1, alice_id))
        matcher.reload_gallery()
        matcher.match_tracks({7: trk}, frame, timestamp=10.5)
        self.assertEqual(ext.extract.call_count, 2)
        ext.extract.return_value = v_bob
        matcher.match_tracks({7: trk}, frame, timestamp=11.6)
        locked = matcher.hysteresis.get_locked(7)
        assert locked is not None
        self.assertEqual((ext.extract.call_count, locked.entity_id), (3, alice_id))
        matcher.match_tracks({7: trk}, frame, timestamp=12.7)
        self.assertEqual((ext.extract.call_count, matcher.hysteresis.get_locked(7)), (4, None))

    def test_cadence_bbox_shift_clock_wrap_and_build_reid_wiring(self) -> None:
        policy = ReidCadencePolicy(locked_interval_s=1.0, unmatched_interval_s=0.35, bbox_shift_ratio=1.0)
        policy.record_extraction(1, (10, 10, 40, 40), 5.0, is_locked=True)
        self.assertFalse(policy.should_extract(1, (15, 12, 40, 40), 5.2, is_locked=True))
        self.assertTrue(policy.should_extract(1, (120, 10, 40, 40), 5.2, is_locked=True))
        self.assertTrue(policy.should_extract(1, (10, 10, 40, 40), 1.0, is_locked=True))
        policy.record_extraction(2, (0, 0, 20, 20), 2.0, is_locked=False)
        policy.prune_stale({1})
        self.assertNotIn(2, policy._state)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = TrackerDB(os.path.join(tmp.name, "bundle_reid.db"))
        self.addCleanup(db.close)
        cfg = PipelineConfig(camera_id="cam_b", reid_model="mock", raw_config={})
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IT_REID_LOCKED_INTERVAL_S", None)
            os.environ.pop("IT_REID_UNMATCHED_INTERVAL_S", None)
            _, matcher = build_reid(cfg, db)
            assert matcher is not None
            self.assertEqual((matcher._cadence.locked_interval_s, matcher._cadence.unmatched_interval_s), (1.0, 0.35))
        with patch.dict(os.environ, {"IT_REID_LOCKED_INTERVAL_S": "2.5", "IT_REID_UNMATCHED_INTERVAL_S": "0.5"}):
            self.assertEqual(resolve_reid_cadence_intervals({}), (2.5, 0.5))


class TestStreamWorkerIoAndRecordingStatCache(unittest.TestCase):
    """Verify AsyncThumbnailDispatcher, idle zero-copy raw frame ref, and recording stat TTL."""

    def test_async_thumbnail_dispatcher_encodes_off_thread_and_stops(self) -> None:
        mgr = MagicMock(camera_id="cam_thumb", thumbnail_cache=ThumbnailCache("cam_thumb"))
        disp = AsyncThumbnailDispatcher(mgr)
        disp.start()
        self.addCleanup(disp.stop)
        frame = np.full((64, 96, 3), 180, dtype=np.uint8)
        self.assertFalse(disp.submit(frame, 1, 100.0))
        mgr.thumbnail_cache.acquire_lease("mv1", 320, 30.0)
        self.assertTrue(disp.submit(frame, 2, 100.1))
        deadline = time.monotonic() + 2.0
        while mgr.thumbnail_cache.get_latest(320) is None and time.monotonic() < deadline:
            time.sleep(0.01)
        slot = mgr.thumbnail_cache.get_latest(320)
        assert slot is not None
        self.assertEqual(slot.seq, 2)
        disp.stop(timeout=1.0)
        self.assertIsNone(disp._thread)

    def test_idle_stream_worker_skips_frame_copy_and_imencode(self) -> None:
        mgr = MagicMock(
            _lock=threading.Lock(), _stop_event=threading.Event(), _latest_raw_jpeg=b"raw", _latest_jpeg=b"ann",
            has_raw_subscribers=False, has_annotated_subscribers=False,
            _processing_mode_service=MagicMock(mode="full_realtime", scheduler=None),
            _recording_controller=MagicMock(is_recording=False), thumbnail_cache=ThumbnailCache("cam_idle"),
            camera_id="cam_idle", start_time=0.0, overlays={}, draw_heatmap=False,
            analytics=None, rsac_manager=None, event_bus=None, homography=None,
        )
        mgr.get_recording_status.return_value = {"is_recording": False}
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        step_res = FrameStepResult(frame=frame, tracks={}, frame_count=5, timestamp=2.0, fps=15.0)
        with patch("dashboard.services.stream_worker.cv2.imencode") as enc:
            StreamWorker(mgr)._process_single_frame(step_res)
        self.assertIs(mgr._latest_raw_frame, frame)
        self.assertIsNot(resolve_raw_frame_ref(frame, needs_copy=True), frame)
        enc.assert_not_called()

    def test_recording_status_caches_stat_and_invalidates_on_finalize(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mp4_path = os.path.join(tmp.name, "clip.mp4")
        with open(mp4_path, "wb") as fh: fh.write(b"0" * 128)
        ctrl = StreamRecordingController("cam_rec", output_dir=tmp.name, auto_transcode=False)
        ctrl._last_meta = {"camera_id": "cam_rec", "is_recording": False, "output_path": mp4_path, "size_bytes": 0}
        with (
            patch("dashboard.services.stream_recording.time.monotonic", side_effect=[10.0, 10.1, 10.2, 10.8]),
            patch("dashboard.services.stream_recording._stat_file_size", wraps=lambda p: os.path.getsize(p)) as stat_spy,
        ):
            for _ in range(3): self.assertEqual(ctrl.status()["size_bytes"], 128)
            self.assertEqual(stat_spy.call_count, 1)
            self.assertEqual(ctrl.status()["size_bytes"], 128)
            self.assertEqual(stat_spy.call_count, 2)


if __name__ == "__main__":
    unittest.main()
