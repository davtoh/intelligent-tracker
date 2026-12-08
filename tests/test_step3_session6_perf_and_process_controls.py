"""Step 3 Session 6 tests: Full Realtime throughput scaling & ONNX session pooling."""

import os
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from intelligent_tracker import onnx_session_pool as pool_mod
from intelligent_tracker.detectors.onnx_detector import OnnxDetector
from intelligent_tracker.detectors.yunet import YuNetFaceDetector
from intelligent_tracker.pipeline.analytics_scheduler import (
    AnalyticsScheduler,
    LoadShedStage,
    PriorityTier,
)
from intelligent_tracker.reid.dual import DualModelFeatureExtractor
from intelligent_tracker.reid.onnx_extractor import OnnxReIDExtractor


def _make_fake_ort_session(input_shape=(1, 3, 640, 640), out_shape=(1, 84, 8400)):
    """Create a lightweight mock InferenceSession with provider/input/output metadata."""
    sess = MagicMock()
    sess.get_providers.return_value = ["CPUExecutionProvider"]
    inp = MagicMock()
    inp.name = "images"
    inp.shape = list(input_shape)
    out = MagicMock()
    out.name = "output0"
    out.shape = list(out_shape)
    sess.get_inputs.return_value = [inp]
    sess.get_outputs.return_value = [out]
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
            intra, inter = pool_mod.compute_onnx_thread_budget()
            self.assertEqual(intra, 2)
            self.assertEqual(inter, 1)

        with patch.dict(os.environ, {"IT_ONNX_INTRA_THREADS": "3", "IT_ONNX_INTER_THREADS": "2"}):
            intra, inter = pool_mod.compute_onnx_thread_budget()
            self.assertEqual((intra, inter), (3, 2))

        self.assertEqual(
            pool_mod.compute_onnx_thread_budget(intra_op_num_threads=4, inter_op_num_threads=2),
            (4, 2),
        )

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
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(vectors), 6)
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


if __name__ == "__main__":
    unittest.main()
