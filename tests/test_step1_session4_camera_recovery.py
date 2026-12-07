"""Unit tests for Session 4 Step 1 Milestone 2: Hardware 'real' Non-Blocking Save,
Recovery, Active-Stream Test Preview & Diagnostics UI Retry.
"""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.camera_pool import CameraPool
from dashboard.routers.camera_diagnostics import probe_camera_channel, release_camera_device
from dashboard.routers.cameras import update_camera
from dashboard.schemas import CameraUpdateRequest
from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.camera_diagnostics import CameraHealthManager, _find_active_pool_snapshot
from dashboard.services.camera_source_bootstrap import _record_probe_error
from dashboard.services.stream_worker import StreamWorker


def _build_diag_ui_vm_harness(js_source: str) -> str:
    """Build a minimal Node VM script testing CameraDiagnosticsUI retry recovery."""
    return (
        "const vm = require('vm');\n"
        "const calls = []; const switched = [];\n"
        "const banner = { id: 'active-camera-error-banner', style: { display: 'flex' }, innerHTML: '', querySelector: () => null };\n"
        "const activeSelect = { value: 'cam_real', options: [{ value: 'cam_real' }] };\n"
        "const wrapper = { appendChild: () => {} };\n"
        "const ctx = {\n"
        "  window: { showToast: () => {}, switchCamera: (id) => switched.push(id) },\n"
        "  document: {\n"
        "    addEventListener: () => {}, createElement: () => banner,\n"
        "    getElementById: (id) => ({ 'video-wrapper': wrapper, 'active-camera-error-banner': banner, 'active-camera-select': activeSelect }[id] || null),\n"
        "  },\n"
        "  setInterval: () => 0,\n"
        "  fetch: async (url, opts) => {\n"
        "    calls.push({ url, method: (opts && opts.method) || 'GET' });\n"
        "    if (url.endsWith('/retry')) return { ok: true, json: async () => ({ status: 'online' }) };\n"
        "    return { ok: true, json: async () => ({ camera_id: 'cam_real', status: 'error', error_code: 'NO_PHYSICAL_CAMERA_AVAILABLE', last_error: 'No camera' }) };\n"
        "  },\n"
        "};\n"
        f"vm.createContext(ctx); vm.runInContext({json.dumps(js_source)}, ctx);\n"
        "vm.runInContext(`(async () => {\n"
        "  await window.CameraDiagnosticsUI.checkActiveCameraHealth();\n"
        "  const hasRetryBtn = document.getElementById('active-camera-error-banner').innerHTML.includes('btn-banner-retry');\n"
        "  const res = await window.CameraDiagnosticsUI.retryCameraConnection('cam_real');\n"
        "  globalThis.__out = { hasRetryBtn, res, bannerDisplay: document.getElementById('active-camera-error-banner').style.display };\n"
        "})();`, ctx);\n"
        "setTimeout(() => { console.log(JSON.stringify({ out: ctx.__out, calls, switched })); }, 20);\n"
    )


class TestSession4CameraRecovery(unittest.TestCase):
    """Covers OBS-097, OBS-098, OBS-099, OBS-105, TRC-019, and TRC-020."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._cfg_path = os.path.join(self._tmpdir.name, "cameras.json")
        self._db_path = os.path.join(self._tmpdir.name, "tracker.db")
        CameraHealthManager()._reports.clear()
        self.addCleanup(CameraHealthManager()._reports.clear)

    def test_update_camera_offloads_to_thread_without_blocking_event_loop(self):
        """OBS-105: update_camera must offload blocking pool.update_camera via asyncio.to_thread."""
        worker_tid = []
        main_tid = threading.get_ident()

        def slow_update(**_kwargs):
            worker_tid.append(threading.get_ident())
            time.sleep(0.12)
            return True

        pool = SimpleNamespace(
            camera_configs={"cam_real": {"id": "cam_real", "source": "real"}},
            update_camera=slow_update,
        )
        ticks = 0

        async def _run():
            nonlocal ticks

            async def ticker():
                nonlocal ticks
                for _ in range(4):
                    await asyncio.sleep(0.02)
                    ticks += 1

            req = CameraUpdateRequest(source="real")
            res, _ = await asyncio.gather(update_camera("cam_real", req, pool=pool), ticker())
            return res

        res = asyncio.run(_run())
        self.assertEqual(res["status"], "success")
        self.assertEqual(len(worker_tid), 1)
        self.assertNotEqual(worker_tid[0], main_tid)
        self.assertGreaterEqual(ticks, 2)

    def test_update_camera_restarts_errored_camera_with_unchanged_source(self):
        """OBS-097: Re-saving an errored 'real' camera triggers restart_stream outside pool._lock."""
        with open(self._cfg_path, "w", encoding="utf-8") as fh:
            json.dump([{"id": "cam_real", "name": "USB", "source": "real", "enabled": False}], fh)

        pool = CameraPool(config_file=self._cfg_path, db_path="", autostart=False)
        self.addCleanup(pool.stop_all)
        pool.camera_configs["cam_real"]["enabled"] = True
        CameraHealthManager().set_error("cam_real", "No physical camera", error_code="NO_PHYSICAL_CAMERA_AVAILABLE")

        lock_held = []
        restarted = []

        def fake_restart(cam_id, cfg):
            restarted.append((cam_id, cfg.get("source")))
            acquired = pool._lock.acquire(blocking=False)
            if acquired:
                pool._lock.release()
            lock_held.append(not acquired)

        pool._coordinator.restart_stream = fake_restart
        self.assertTrue(pool.update_camera("cam_real", source="real"))
        self.assertEqual(restarted, [("cam_real", "real")])
        self.assertEqual(lock_held, [False])

    def test_config_store_force_restart_and_metadata_no_spurious_restart(self):
        """CameraConfigStore.update_entry supports force_restart; healthy rename skips restart."""
        store = CameraConfigStore(self._cfg_path, threading.RLock())
        store.camera_configs["cam_1"] = {"id": "cam_1", "name": "Old", "source": "real", "enabled": True}

        found, needs_restart, _ = store.update_entry("cam_1", source="real")
        self.assertTrue(found)
        self.assertFalse(needs_restart)

        found2, needs_restart2, _ = store.update_entry("cam_1", source="real", force_restart=True)
        self.assertTrue(found2)
        self.assertTrue(needs_restart2)

    def test_record_probe_error_preserves_no_physical_camera_message(self):
        """OBS-097: _record_probe_error records accurate NO_PHYSICAL_CAMERA_AVAILABLE message."""
        meta = {
            "error_code": "NO_PHYSICAL_CAMERA_AVAILABLE",
            "error": "No physical hardware camera available",
            "attempted_paths": ["real"],
        }
        _record_probe_error("cam_real", "USB Cam", "real", "", meta, coordinator=None, enabled=True)
        health = CameraHealthManager().get_health("cam_real")
        self.assertEqual(health.error_code, "NO_PHYSICAL_CAMERA_AVAILABLE")
        self.assertIn("No physical hardware camera available", health.last_error or "")
        self.assertNotIn("Source not found", health.last_error or "")

    def test_release_camera_resolves_real_channel_index(self):
        """TRC-020: POST /release resolves 'real' channels to hardware index before releasing."""
        pool = SimpleNamespace(
            camera_configs={"cam_real": {"id": "cam_real", "source": "real", "enabled": True}},
            get_stream=lambda _cid: None,
        )
        with (
            patch(
                "intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source",
                return_value=(0, {"source_type": "webcam"}),
            ),
            patch(
                "intelligent_tracker.camera_tool.release_camera_by_index",
                return_value={"status": "released", "index": 0},
            ) as mock_release,
            patch(
                "dashboard.routers.camera_diagnostics.CameraDeviceHandler.probe_device",
                return_value={"valid": True, "fps": 30.0},
            ),
        ):
            res = asyncio.run(release_camera_device("cam_real", pool=pool))

        mock_release.assert_called_once_with(0, force=False)
        self.assertEqual(res["resolved_source"], 0)
        self.assertEqual(res["release_result"]["device_status"], "AVAILABLE")

    def test_probe_camera_channel_auto_retries_errored_camera(self):
        """OBS-097 / TRC-019: Operational /probe auto-retries offline/errored channel."""
        CameraHealthManager().set_error("cam_real", "No camera", error_code="NO_PHYSICAL_CAMERA_AVAILABLE")
        pool = SimpleNamespace(
            camera_configs={"cam_real": {"id": "cam_real", "source": "real", "enabled": True}},
            get_stream=lambda _cid: None,
        )
        with (
            patch(
                "intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source",
                return_value=(0, {"source_type": "webcam"}),
            ),
            patch(
                "dashboard.routers.camera_diagnostics.CameraDeviceHandler.probe_device",
                return_value={"valid": True, "fps": 30.0},
            ),
            patch(
                "dashboard.services.camera_source_bootstrap.retry_camera_connection",
                return_value={"status": "online", "camera_id": "cam_real", "stream_active": True},
            ) as mock_retry,
        ):
            res = asyncio.run(probe_camera_channel("cam_real", pool=pool))

        self.assertTrue(res["probe"]["operational"])
        mock_retry.assert_called_once_with(pool, "cam_real")
        self.assertEqual(res["retry"]["status"], "online")

    def test_find_active_pool_snapshot_prefers_raw_jpeg_and_zero_arg_compat(self):
        """OBS-098 / OBS-099: Active snapshot uses annotated=False and preserves 0-arg mock compat."""
        live_jpg = b"\xff\xd8\xffLIVE_RAW_FRAME"
        mgr_dual = SimpleNamespace(
            is_running=True,
            _resolved_source=0,
            get_latest_frame_jpeg=lambda annotated=True: b"INIT_PLACEHOLDER" if annotated else live_jpg,
            get_latest_telemetry=lambda: {"width": 1280, "height": 720, "fps": 29.5},
        )
        pool_dual = SimpleNamespace(
            _lock=threading.RLock(),
            streams={"cam_real": mgr_dual},
            camera_configs={"cam_real": {"source": "real"}},
        )
        snap = _find_active_pool_snapshot(pool_dual, 0, requested_source="real")
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertTrue(snap["success"])
        self.assertEqual(base64.b64decode(snap["snapshot_base64"]), live_jpg)

        mgr_legacy = SimpleNamespace(
            is_running=True,
            _resolved_source=1,
            get_latest_frame_jpeg=lambda: b"\xff\xd8LEGACY",
            get_latest_telemetry=lambda: {"width": 640, "height": 480, "fps": 25.0},
        )
        pool_legacy = SimpleNamespace(
            _lock=threading.RLock(),
            streams={"cam_leg": mgr_legacy},
            camera_configs={"cam_leg": {"source": "1"}},
        )
        snap_legacy = _find_active_pool_snapshot(pool_legacy, 1)
        self.assertIsNotNone(snap_legacy)
        assert snap_legacy is not None
        self.assertEqual(base64.b64decode(snap_legacy["snapshot_base64"]), b"\xff\xd8LEGACY")

    def test_stream_worker_syncs_latest_jpeg_when_only_raw_subscribers_connected(self):
        """OBS-098 / OBS-099: Raw-only subscribers update _latest_jpeg without annotated render."""
        mgr = MagicMock()
        mgr._lock = threading.RLock()
        mgr._processing_mode_service = None
        mgr._recording_controller = None
        mgr.has_raw_subscribers = True
        mgr.has_annotated_subscribers = False
        mgr._latest_raw_jpeg = None
        mgr._latest_jpeg = b"Camera Initializing..."
        mgr.video_source = SimpleNamespace(measured_fps=30.0)
        mgr.notify_frame_ready = None

        worker = StreamWorker(mgr)
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        step_res = SimpleNamespace(frame=frame, tracks={}, fps=30.0, timestamp=1000.0, frame_count=1)
        with (
            patch("dashboard.services.stream_worker.cv2.imencode", return_value=(True, np.frombuffer(b"RAWJPG", dtype=np.uint8))),
            patch("dashboard.services.stream_worker.maybe_update_manager_thumbnail"),
        ):
            worker._process_single_frame(step_res)

        self.assertEqual(mgr._latest_raw_jpeg, b"RAWJPG")
        self.assertEqual(mgr._latest_jpeg, b"RAWJPG")
        mgr._overlay_renderer.render.assert_not_called()

    def test_camera_diagnostics_ui_retry_action_in_node_vm(self):
        """OBS-097 / TRC-019: CameraDiagnosticsUI renders retry button and calls /retry."""
        if shutil.which("node") is None:
            self.skipTest("Node.js not installed")

        js_path = os.path.abspath(os.path.join("dashboard", "static", "js", "camera_diagnostics_ui.js"))
        with open(js_path, "r", encoding="utf-8") as fh:
            harness = _build_diag_ui_vm_harness(fh.read())

        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True, timeout=15)
        payload = json.loads(proc.stdout.strip())
        self.assertTrue(payload["out"]["hasRetryBtn"])
        self.assertEqual(payload["out"]["res"]["status"], "online")
        self.assertEqual(payload["out"]["bannerDisplay"], "none")
        self.assertTrue(any(c["url"].endswith("/api/cameras/cam_real/retry") and c["method"] == "POST" for c in payload["calls"]))
        self.assertEqual(payload["switched"], ["cam_real"])


class TestCameraReleaseAndStatus(unittest.TestCase):
    """Regression tests for POST /release recovery and phantom online suppression."""

    def test_release_camera_never_sets_phantom_online_without_stream(self):
        """POST /release must not mark CameraHealthManager online when no StreamManager is running."""
        CameraHealthManager().set_error("cam_rel_0", "Timed out", error_code="PROBE_TIMEOUT")
        pool = SimpleNamespace(
            camera_configs={"cam_rel_0": {"id": "cam_rel_0", "source": "real", "enabled": True}},
            get_stream=lambda _cid: None,
        )
        with (
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=(0, {"source_type": "webcam"})),
            patch("intelligent_tracker.camera_tool.release_camera_by_index", return_value={"status": "released", "index": 0}),
            patch("dashboard.routers.camera_diagnostics.CameraDeviceHandler.probe_device", return_value={"valid": True, "fps": 30.0}),
        ):
            res = asyncio.run(release_camera_device("cam_rel_0", pool=pool))

        self.assertEqual(res["release_result"]["device_status"], "AVAILABLE")
        self.assertNotEqual(CameraHealthManager().get_health("cam_rel_0").status, "online")

    def test_release_camera_retries_offline_stream(self):
        """POST /release restarts offline StreamManager via retry_camera_connection when pool supports it."""
        CameraHealthManager().set_error("cam_rel_1", "Timed out", error_code="PROBE_TIMEOUT")
        pool = SimpleNamespace(
            camera_configs={"cam_rel_1": {"id": "cam_rel_1", "source": "real", "enabled": True}},
            get_stream=lambda _cid: None,
            _coordinator=object(),
            save_cameras=lambda: None,
        )
        with (
            patch("intelligent_tracker.camera_resolver.CameraPathResolver.resolve_camera_source", return_value=(0, {"source_type": "webcam"})),
            patch("intelligent_tracker.camera_tool.release_camera_by_index", return_value={"status": "released", "index": 0}),
            patch("dashboard.routers.camera_diagnostics.CameraDeviceHandler.probe_device", return_value={"valid": True, "fps": 30.0}),
            patch("dashboard.services.camera_source_bootstrap.retry_camera_connection", return_value={"status": "online", "camera_id": "cam_rel_1", "stream_active": True}) as mock_retry,
        ):
            res = asyncio.run(release_camera_device("cam_rel_1", pool=pool))

        mock_retry.assert_called_once_with(pool, "cam_rel_1")
        self.assertEqual(res["retry"]["status"], "online")

    def test_build_camera_status_row_never_reports_phantom_online_without_stream(self):
        """build_camera_status_row downgrades stale health='online' to 'offline' when mgr is None."""
        from dashboard.services.camera_pool_queries import build_camera_status_row

        CameraHealthManager().set_online("cam_phantom", fps=30.0)
        row = build_camera_status_row("cam_phantom", {"name": "Phantom", "source": "real", "enabled": True}, None)
        self.assertEqual(row["status"], "offline")


if __name__ == "__main__":
    unittest.main()
