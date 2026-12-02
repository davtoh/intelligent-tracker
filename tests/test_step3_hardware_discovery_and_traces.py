#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Step 3 End-to-End Regression Suite: Hardware Discovery, Debug Runtime & Active Traces.

Covers:
- TRC-015: AsyncInferenceWorker handling None / partial returns from processor.step()
- TRC-017: StreamPoolCoordinator & CameraPoolQueryMixin resilience to list/malformed camera_configs
- TRC-018: Deterministic SQLite/EventBus teardown on CameraPool.__init__ and _init_runtime_services() errors
- Combined Step 3 hardware discovery & debug runtime contracts (OBS-049, OBS-079..082)
"""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.camera_pool import CameraPool
from dashboard.services.app_lifecycle_helpers import teardown_partial_runtime
from dashboard.services.async_inference_worker import (
    AsyncInferenceWorker,
    _merge_cached_step_result,
    _stamp_step_provenance,
    build_live_step_result,
)
from dashboard.services.camera_pool_queries import CameraPoolQueryMixin
from dashboard.services.debug_session import EventLoopStallWatchdog
from dashboard.services.stream_pool_coordinator import (
    StreamPoolCoordinator,
    _seed_initial_focused_camera,
    _start_enabled_streams,
)
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.pipeline import FrameStepResult
from intelligent_tracker.world import WorldGraph


class _DummyQueryHost(CameraPoolQueryMixin):
    """Minimal CameraPoolQueryMixin host for malformed config unit tests."""

    def __init__(self, camera_configs, streams=None) -> None:
        self._lock = threading.RLock()
        self._coordinator = SimpleNamespace(streams=streams or {}, get_stream=lambda _cid=None: None)
        self.camera_configs = camera_configs
        self.streams = streams or {}


class TestTRC015AsyncInferenceWorkerNoneSafety(unittest.TestCase):
    """TRC-015: Ensure None/partial step() results never raise AttributeError."""

    def test_execute_step_none_result_does_not_raise_or_overwrite_latest(self) -> None:
        """processor.step() returning None must be safely ignored without AttributeError."""
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        prior = FrameStepResult(frame=frame, timestamp=100.0, fps=12.0, frame_count=1)
        proc = MagicMock()
        proc.step.return_value = None

        worker = AsyncInferenceWorker(processor=proc, camera_id="cam_none")
        worker._latest_result = prior
        worker._execute_step(frame, wall_ts=101.0, mono_ts=10.0, seq=2)

        self.assertIs(worker.get_latest_result(), prior)
        proc.step.assert_called_once()

    def test_run_loop_survives_none_step_and_processes_next_frame(self) -> None:
        """Background worker thread must survive None step() and publish subsequent results."""
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        valid_res = FrameStepResult(frame=frame, timestamp=200.0, fps=15.0, frame_count=2)
        done = threading.Event()
        calls = {"n": 0}

        def _fake_step(_frame, timestamp=0.0, max_dim=1280):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            done.set()
            return valid_res

        proc = SimpleNamespace(step=_fake_step)
        worker = AsyncInferenceWorker(processor=proc, camera_id="cam_loop")
        worker.start()
        self.addCleanup(worker.stop)

        worker.submit(frame, timestamp=199.0, frame_seq=1, mono_timestamp=1.0)
        threading.Event().wait(0.05)
        worker.submit(frame, timestamp=200.0, frame_seq=2, mono_timestamp=2.0)
        self.assertTrue(done.wait(timeout=2.0), "Worker thread did not process second frame after None result")
        threading.Event().wait(0.05)

        latest = worker.get_latest_result()
        self.assertIsNotNone(latest)
        self.assertEqual(getattr(latest, "inference_frame_seq", None), 2)

    def test_stamp_step_provenance_none_and_partial_cached_merge(self) -> None:
        """_stamp_step_provenance(None) returns None; _merge_cached_step_result tolerates partial objects."""
        self.assertIsNone(_stamp_step_provenance(None, 1, 100.0, 5.0))

        frame = np.zeros((16, 16, 3), dtype=np.uint8)
        partial = SimpleNamespace(inference_frame_seq=7, inference_timestamp=500.0, _inference_monotonic_ts=20.0)
        worker = SimpleNamespace(get_latest_result=lambda: partial)
        merged = _merge_cached_step_result(
            worker, frame, mono_now=20.1, wall_now=500.1, frame_seq=8,
            decision=None, scheduler=None, camera_id="cam_p", is_armed=True,
        )
        self.assertIsInstance(merged, FrameStepResult)
        self.assertEqual(getattr(merged, "inference_frame_seq", None), 7)
        self.assertEqual(merged.tracks, {})
        self.assertEqual(merged.identifications, [])

    def test_execute_step_none_processor_is_noop(self) -> None:
        """AsyncInferenceWorker with processor=None must safely no-op."""
        frame = np.zeros((16, 16, 3), dtype=np.uint8)
        worker = AsyncInferenceWorker(processor=None, camera_id="cam_empty")
        worker._execute_step(frame, wall_ts=1.0, mono_ts=1.0, seq=1)
        self.assertIsNone(worker.get_latest_result())


class TestTRC017MalformedCameraConfigs(unittest.TestCase):
    """TRC-017: Guard coordinator and query mixin against list/non-dict camera_configs."""

    def test_coordinator_handles_list_and_non_dict_entries(self) -> None:
        """_seed_initial_focused_camera and _start_enabled_streams must not raise on list inputs."""
        pms = MagicMock()
        pms.focused_camera_id = None
        _seed_initial_focused_camera(pms, [{"id": "cam_0", "enabled": True}])
        pms.update.assert_not_called()

        coord = StreamPoolCoordinator(
            db_path="",
            base_config_path="configs/default.yaml",
            world_graph=WorldGraph(),
            processing_mode_service=pms,
        )
        # Top-level list must not raise AttributeError: 'list' object has no attribute 'items'
        _start_enabled_streams(coord, [{"id": "cam_0"}], autostart=True, reuse_existing=False)

        # Dict containing a list value (exact TRC-017 shape: {"cameras": [...]}) must skip non-dict entry
        _start_enabled_streams(
            coord,
            {"cameras": [{"id": "cam_0", "enabled": True}], "bad_str": "invalid"},
            autostart=True,
            reuse_existing=False,
        )
        self.assertEqual(coord.streams, {})

    def test_query_mixin_handles_malformed_camera_configs(self) -> None:
        """list_cameras() and get_active_usb_indices() tolerate list/non-dict camera_configs."""
        stream_stub = SimpleNamespace(is_running=True, source_override=0, _resolved_source=0, video_source=None)
        host_list = _DummyQueryHost(camera_configs=[{"id": "usb_0"}], streams={"usb_0": stream_stub})
        self.assertEqual(host_list.list_cameras(), [])
        self.assertEqual(host_list.get_active_usb_indices(), {0})

        host_mixed = _DummyQueryHost(
            camera_configs={"cameras": [{"id": "usb_0"}], "usb_0": ["not", "a", "dict"]},
            streams={"usb_0": stream_stub},
        )
        self.assertEqual(host_mixed.list_cameras(), [])
        self.assertEqual(host_mixed.get_active_usb_indices(), {0})


class TestTRC018DeterministicTeardownOnInitFailure(unittest.TestCase):
    """TRC-018: Ensure failed init closes TrackerDB/EventBus so TemporaryDirectory cleans up on Windows."""

    def test_camera_pool_init_failure_releases_db_handle_for_tempdir_cleanup(self) -> None:
        """If CameraPool.load_cameras() raises, TrackerDB & EventBus are closed before re-raising."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg = tmp / "cameras.json"
            cfg.write_text(json.dumps({"cameras": {}}), encoding="utf-8")
            db_path = tmp / "tracker.db"

            with patch.object(CameraPool, "load_cameras", side_effect=RuntimeError("boom in load_cameras")):
                with self.assertRaisesRegex(RuntimeError, "boom in load_cameras"):
                    CameraPool(config_file=str(cfg), db_path=str(db_path), autostart=False)

            # Exiting TemporaryDirectory() on Windows raises PermissionError [WinError 32] if tracker.db is still open.
            self.assertTrue(db_path.exists())

    def test_init_runtime_services_failure_rolls_back_pool_and_db(self) -> None:
        """If ScenarioManager fails inside _init_runtime_services(), pool and owned_db are closed cleanly."""
        import dashboard.app as app_module

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg = tmp / "cameras.json"
            cfg.write_text(json.dumps({"cameras": {}}), encoding="utf-8")
            scen = tmp / "scenarios.yaml"
            scen.write_text("zones: {}\ntripwires: {}\n", encoding="utf-8")
            db_path = tmp / "tracker.db"

            env = {
                "CAMERAS_CONFIG_PATH": str(cfg),
                "TRACKER_DB_PATH": str(db_path),
                "SCENARIOS_CONFIG_PATH": str(scen),
            }
            with patch.dict(os.environ, env, clear=False):
                with patch.object(app_module, "ScenarioManager", side_effect=RuntimeError("scenario boot error")):
                    with self.assertRaisesRegex(RuntimeError, "scenario boot error"):
                        app_module._init_runtime_services(app_module.create_app())

            self.assertTrue(db_path.exists())

    def test_teardown_partial_runtime_isolates_individual_cleanup_errors(self) -> None:
        """An error in pool.stop_all() must not prevent db.close() from running."""
        lifecycle = MagicMock()
        lifecycle.stop_sampler.side_effect = RuntimeError("sampler err")
        pool = MagicMock()
        pool.stop_all.side_effect = RuntimeError("pool err")
        db = MagicMock()

        teardown_partial_runtime(pool=pool, db=db, lifecycle_mgr=lifecycle)

        lifecycle.stop_sampler.assert_called_once()
        pool.stop_all.assert_called_once()
        db.close.assert_called_once()


class TestStep3CombinedHardwareAndDebugContracts(unittest.TestCase):
    """Combined sanity assertions linking Step 3 M1/M2/M3 contracts."""

    def test_virtual_device_moniker_and_scheduler_lag_contracts(self) -> None:
        """Virtual moniker/GoPro filtering and scheduler-aware lag clamping stay active."""
        self.assertTrue(CameraDeviceHandler.is_virtual_device("GoPro Webcam"))
        self.assertTrue(CameraDeviceHandler.is_virtual_device("Custom Cam", device_path="@device_sw_{1234}"))
        self.assertFalse(CameraDeviceHandler.is_virtual_device("USB2.0 UVC PC Camera", device_path="@device_pnp_usb"))

        frame = np.zeros((16, 16, 3), dtype=np.uint8)
        cached = FrameStepResult(frame=frame, timestamp=100.0, fps=10.0, frame_count=1)
        setattr(cached, "inference_frame_seq", 1)
        setattr(cached, "inference_timestamp", 100.0)
        setattr(cached, "_inference_monotonic_ts", 10.0)
        worker = SimpleNamespace(
            replay_provider=None,
            get_latest_result=lambda: cached,
            submit=MagicMock(),
            clear_latest_result=MagicMock(),
        )
        decision = SimpleNamespace(
            should_run=False,
            priority_tier="P1_ARMED_IDLE",
            target_fps=1.0,
            motion_active=False,
            load_shed_stage="NORMAL",
        )
        scheduler = SimpleNamespace(should_schedule_frame=lambda *a, **k: decision)
        step = build_live_step_result(
            worker, frame, now=10.6, frame_seq=2, run_vision=True,
            scheduler=scheduler, camera_id="cam_1", wall_now=100.6,
        )
        self.assertEqual(getattr(step, "inference_lag_ms", None), 0.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            wd = EventLoopStallWatchdog(Path(tmpdir) / "fault.log", stall_threshold_ms=500.0)
            self.assertEqual(wd._stall_threshold_ms, 500.0)


if __name__ == "__main__":
    unittest.main()
