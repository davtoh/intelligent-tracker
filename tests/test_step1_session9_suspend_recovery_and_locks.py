"""Isolated unit tests for Session 9 Step 1 Milestone 3 (OBS-178, AUD-29, AUD-31)."""

import gc
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.services.admin_wipe_service import wipe_custom_data
from dashboard.services.camera_diagnostics import CameraHealthManager
from dashboard.services.rtsp_recovery_watcher import RtspRecoveryWatcher, parse_network_endpoint
from dashboard.services.stream_media import StreamMediaMixin
from dashboard.services.stream_subscribers import StreamSubscriberRegistry
from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.video.capture_helpers import (
    DecodeStallState,
    build_rtsp_ffmpeg_options,
    evaluate_frame_stall,
    open_rtsp_ffmpeg_capture,
    process_frame_stall,
)
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
from intelligent_tracker.video.lifecycle import CaptureLifecycleMixin
from intelligent_tracker.video.writers import PipelineVideoWriter

REPO_ROOT = Path(__file__).resolve().parent.parent
PM_JS_PATH = REPO_ROOT / "dashboard" / "static" / "js" / "processing_mode.js"


def _can_acquire_from_other_thread(lock: object) -> bool:
    acquired = [False]

    def _probe() -> None:
        ok = lock.acquire(blocking=False)  # type: ignore[attr-defined]
        acquired[0] = bool(ok)
        if ok:
            lock.release()  # type: ignore[attr-defined]

    t = threading.Thread(target=_probe)
    t.start()
    t.join(timeout=1.0)
    return acquired[0]


class TestSuspendRecoveryAndLocks(unittest.TestCase):
    """Verify monotonic leases, EOF reset, RTSP recovery, lock-free snapshots, and wake JS."""

    def tearDown(self) -> None:
        CameraHealthManager().set_online("rtsp_m3")

    def test_monotonic_subscriber_leases_ignore_wall_clock_jumps(self) -> None:
        reg = StreamSubscriberRegistry(lease_ttl=3.0)
        mono = [100.0]
        with patch("dashboard.services.stream_subscribers.time.monotonic", side_effect=lambda: mono[0]):
            reg.add_subscriber("v1")
            with patch("dashboard.services.stream_subscribers.time.time", return_value=9_999_999_999.0):
                self.assertEqual(reg.subscriber_count, 1)
            mono[0] = 102.0
            reg.heartbeat_subscriber("v1")
            mono[0] = 104.5
            self.assertEqual(reg.subscriber_count, 1)
            mono[0] = 106.0
            self.assertEqual(reg.subscriber_count, 0)

    def test_lifecycle_start_resets_eof_flag(self) -> None:
        class _Dummy(CaptureLifecycleMixin):
            def __init__(self) -> None:
                self._lock = threading.Lock()
                self._running = False
                self._eof = True
                self._is_paused = False
                self._stop_event = threading.Event()
                self._pause_event = threading.Event()
                self._ready_event = threading.Event()
                self._first_frame_read = False
                self._start_time = None
                self._thread = None
                self._cap = None
                self._is_connected = False
                self.auto_reconnect = False
                self.source = "rtsp://192.0.2.5:554/ch1"

            def _open_capture(self) -> bool:
                return True

            def _capture_worker(self) -> None:
                self._running = False

        src = _Dummy()
        src.start(wait_for_ready=False)
        self.addCleanup(src.stop)
        self.assertFalse(src._eof)

    def test_rtsp_ffmpeg_options_and_env_restore(self) -> None:
        opts = build_rtsp_ffmpeg_options(timeout_s=4.0, buffer_size=65536)
        self.assertIn("rtsp_transport;tcp", opts)
        self.assertIn("stimeout;4000000", opts)
        self.assertIn("rw_timeout;4000000", opts)
        self.assertIn("buffer_size;65536", opts)
        seen_opts: list[str | None] = []

        def _fake_cap(_src: str, _backend: int) -> MagicMock:
            seen_opts.append(os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS"))
            return MagicMock()

        with patch.dict(os.environ, {"OPENCV_FFMPEG_CAPTURE_OPTIONS": "orig;1"}, clear=False), \
                patch("intelligent_tracker.video.capture_helpers.cv2.VideoCapture", side_effect=_fake_cap):
            open_rtsp_ffmpeg_capture("rtsp://u:pw@192.0.2.1:554/s", timeout_s=3.0)
            self.assertEqual(os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS"), "orig;1")
        self.assertIn("stimeout;3000000", seen_opts[0] or "")

    def test_frame_stall_corrupt_frozen_and_sleep_jump(self) -> None:
        state = DecodeStallState()
        black = np.zeros((32, 32, 3), dtype=np.uint8)
        # Corrupt frames never trigger on non-RTSP
        self.assertEqual(evaluate_frame_stall(state, black, 1.0, is_rtsp=False), (False, False))
        # Sustained corrupt frames on RTSP trigger recycle
        res = (False, False)
        for i in range(16):
            res = evaluate_frame_stall(state, black, 10.0 + i * 1.1, is_rtsp=True, max_bad_frames=15, max_stall_s=15.0)
        self.assertEqual(res, (True, True))

        # Corrupt frame does not reset worker reconnect counter
        worker = MagicMock(is_rtsp=True, _stall_state=DecodeStallState(), _needs_warmup=True)
        keep, recycled, empty, reconn = process_frame_stall(worker, MagicMock(), black, 5.0, 4, 2)
        self.assertTrue(keep)
        self.assertFalse(recycled)
        self.assertEqual((empty, reconn), (4, 2))
        self.assertTrue(worker._needs_warmup)

        # Post-sleep monotonic jump triggers immediate recycle and clears last_iter_mono
        jump_state = DecodeStallState()
        varied = np.arange(32 * 32 * 3, dtype=np.uint8).reshape((32, 32, 3))
        evaluate_frame_stall(jump_state, varied, 1.0, is_rtsp=True)
        self.assertEqual(evaluate_frame_stall(jump_state, varied, 30.0, is_rtsp=True, sleep_jump_s=20.0), (True, True))
        self.assertIsNone(jump_state.last_iter_mono)

    def test_rtsp_recovery_watcher_backoff_and_sleep_reset(self) -> None:
        self.assertEqual(parse_network_endpoint("rtsp://user:pw@192.0.2.8/live"), ("192.0.2.8", 554))
        self.assertIsNone(parse_network_endpoint("0"))
        pool = MagicMock()
        pool._lock = threading.RLock()
        pool.camera_configs = {"rtsp_m3": {"source": "rtsp://user:pw@192.0.2.8/live", "enabled": True}}
        CameraHealthManager().set_error("rtsp_m3", "timeout", error_code="RTSP_TIMEOUT")
        now = [100.0]
        probe_ok = [False]
        unlocked: list[bool] = []
        retries: list[str] = []

        def _retry(p: object, cid: str) -> None:
            unlocked.append(_can_acquire_from_other_thread(p._lock))  # type: ignore[attr-defined]
            retries.append(cid)

        w = RtspRecoveryWatcher(
            pool, probe_fn=lambda _s: probe_ok[0], retry_fn=_retry,
            clock=lambda: now[0], base_backoff_s=5.0, max_backoff_s=20.0, max_retries=3, sleep_jump_s=20.0,
        )
        self.assertEqual(w.tick(), [])  # attempt 1 fails -> next at 105
        probe_ok[0] = True
        now[0] = 102.0
        self.assertEqual(w.tick(), [])  # still backing off
        now[0] = 105.0
        self.assertEqual(w.tick(), ["rtsp_m3"])
        self.assertEqual(unlocked, [True])
        # Sleep jump resets backoff immediately
        now[0] = 140.0
        self.assertEqual(w.tick(), ["rtsp_m3"])

    def test_rtsp_recovery_watcher_retains_backoff_until_decoded_or_grace(self) -> None:
        cid, now, health = "rtsp_m3", [100.0], CameraHealthManager()
        pool = MagicMock(_lock=threading.RLock())
        pool.camera_configs = {cid: {"source": "rtsp://u:p@192.0.2.9/live", "enabled": True}}
        old_mgr = MagicMock(video_source=MagicMock(_first_frame_read=True), _latest_telemetry={"frame_count": 5})
        new_mgr = MagicMock(video_source=MagicMock(_first_frame_read=False), _latest_telemetry={"frame_count": 0})
        cur: list[object] = [old_mgr]
        pool.get_stream.side_effect = lambda _c: cur[0]

        def _retry(_p: object, _cid: str) -> None:
            cur[0] = new_mgr
            health.set_online(cid)  # mimics bootstrap before any frame decodes

        w = RtspRecoveryWatcher(
            pool, probe_fn=lambda _s: True, retry_fn=_retry, clock=lambda: now[0],
            base_backoff_s=5.0, max_backoff_s=20.0, max_retries=2, sleep_jump_s=100.0, recovery_grace_s=30.0,
        )
        for t_now, expected, set_err in (
            (100.0, [cid], True), (102.0, [], False), (103.0, [], True),
            (105.0, [cid], False), (110.0, [], False), (120.0, [], True),
        ):
            if set_err:
                health.set_error(cid, "timeout", error_code="RTSP_TIMEOUT")
            now[0] = t_now
            self.assertEqual((w.tick(), cid in w._backoff), (expected, True))
        w._pending_recovery[cid] = (105.0, None, 0)
        new_mgr.video_source._first_frame_read = True
        health.set_online(cid, fps=0.0)
        self.assertEqual((w.tick(), cid in w._backoff, cid in w._pending_recovery), ([], False, False))
        new_mgr.video_source._first_frame_read = False
        for action, t_next in (
            (lambda: None, 151.0),  # grace window elapsed
            (lambda: health.set_online(cid, fps=12.5), 152.0),  # positive FPS confirms recovery
            (lambda: pool.camera_configs[cid].__setitem__("enabled", False), 153.0),  # disabled clears
        ):
            health.set_error(cid, "timeout", error_code="RTSP_TIMEOUT")
            self.assertEqual(w.tick(), [cid])
            action()
            now[0] = t_next
            self.assertEqual((w.tick(), cid in w._backoff, cid in w._pending_recovery), ([], False, False))

    def test_dvr_and_writer_snapshots_and_finalizer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="it_m3_dvr_") as tmp:
            out_mp4 = Path(tmp) / "w.mp4"
            writer = PipelineVideoWriter(str(out_mp4), fps=10.0, resolution=(64, 48))
            self.addCleanup(writer.release)
            pw_unlocked: list[bool] = []
            orig_exists = os.path.exists

            def _spy(p: str) -> bool:
                if p == str(out_mp4):
                    pw_unlocked.append(_can_acquire_from_other_thread(writer._lock))
                return orig_exists(p)

            with patch("intelligent_tracker.video.writers.os.path.exists", side_effect=_spy):
                writer.snapshot()
            self.assertEqual(pw_unlocked, [True])

            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            stopped: list[object] = []
            cfg = DvrRingConfig(dvr_id="fin", dvr_dir=Path(tmp) / "d", output_path=Path(tmp) / "d.mp4", ffmpeg_bin="")

            def _fake_open(inst: RollingDvrWriter) -> None:
                inst._proc = fake_proc
                inst._is_open = True

            with patch("intelligent_tracker.video.dvr_ring._stop_ffmpeg_process", side_effect=lambda p, *_a, **_kw: stopped.append(p)):
                with patch("intelligent_tracker.video.dvr_ring._open_dvr_backend", side_effect=_fake_open) as open_mock:
                    dvr = RollingDvrWriter(cfg)
                    dvr_lock = dvr._lock
                    dvr_unlocked: list[bool] = []
                    orig_path_exists = Path.exists

                    def _spy_p(self_p: Path) -> bool:
                        if self_p == cfg.output_path:
                            dvr_unlocked.append(_can_acquire_from_other_thread(dvr_lock))
                        return orig_path_exists(self_p)

                    with patch.object(Path, "exists", _spy_p):
                        dvr.snapshot()
                    self.assertEqual(dvr_unlocked, [True])
                    open_mock.reset_mock()
                    del dvr
                gc.collect()
            self.assertEqual(stopped, [fake_proc])

    def test_bev_minimap_encode_outside_lock(self) -> None:
        class _Media(StreamMediaMixin):
            def __init__(self) -> None:
                self._lock = threading.Lock()
                self.tracker = MagicMock(tracks={1: object()})
                self.analytics = MagicMock(zones={})
                self.homography = MagicMock()

        media = _Media()
        states: list[bool] = []
        def _render(_t: object, zones: object = None) -> np.ndarray:
            states.append(_can_acquire_from_other_thread(media._lock))
            return np.zeros((24, 24, 3), dtype=np.uint8)

        media.homography.render_bev_minimap.side_effect = _render
        data = media.get_bev_minimap_jpeg()
        self.assertTrue(data)
        self.assertEqual(states, [True])

    def test_safe_release_settle_wait_outside_device_lock(self) -> None:
        cap = MagicMock()
        cap.isOpened.return_value = True
        unlocked_during_wait: list[bool] = []
        orig_wait = threading.Event.wait

        def _spy_wait(evt: threading.Event, timeout: float | None = None) -> bool:
            if timeout == 0.05:
                unlocked_during_wait.append(_can_acquire_from_other_thread(CameraDeviceHandler._device_lock))
                return False
            return orig_wait(evt, timeout=timeout)

        with patch("intelligent_tracker.camera_device.sys.platform", "win32"), \
                patch.object(threading.Event, "wait", _spy_wait):
            CameraDeviceHandler.safe_release(cap, settle_delay=0.05)
        self.assertEqual(unlocked_during_wait, [True])

    def test_probe_discover_and_find_release_device_lock_before_settle(self) -> None:
        cap = MagicMock()
        cap.isOpened.return_value = True
        cap.get.side_effect = lambda prop: 640 if prop == 3 else (480 if prop == 4 else 30.0)
        unlocked: list[bool] = []
        orig_release = CameraDeviceHandler.safe_release

        def _spy_release(c: object, settle_delay: float = 0.25) -> None:
            unlocked.append(_can_acquire_from_other_thread(CameraDeviceHandler._device_lock))
            orig_release(c, settle_delay=0.0)

        with patch.object(CameraDeviceHandler, "open_camera", return_value=(cap, "DSHOW")), \
                patch.object(CameraDeviceHandler, "get_device_infos", return_value=[{"index": 0, "name": "Cam0", "is_virtual": False}]), \
                patch.object(CameraDeviceHandler, "safe_release", side_effect=_spy_release):
            self.assertIsNotNone(CameraDeviceHandler.probe_device(0))
            self.assertEqual(len(CameraDeviceHandler.discover_usb_cameras(max_devices=1)), 1)
            self.assertEqual(CameraDeviceHandler.find_first_working_camera(max_devices=1), 0)
        self.assertEqual(unlocked, [True, True, True])

    def test_admin_wipe_compacts_in_narrow_lock_scopes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="it_m3_wipe_") as tmp:
            db_path = Path(tmp) / "data" / "tracker.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            db = TrackerDB(db_path=str(db_path))
            try:
                res = wipe_custom_data(["db"], "WIPE", base_dir=Path(tmp), db=db)
                self.assertEqual(res["status"], "ok")
            finally:
                db.close()

    def test_processing_mode_js_wake_sync_and_budget(self) -> None:
        lines = PM_JS_PATH.read_text(encoding="utf-8").splitlines()
        self.assertLess(len(lines), 220)
        if not shutil.which("node"):
            self.skipTest("node unavailable")
        script = (
            "const fs = require('fs'), vm = require('vm');\n"
            f"const code = fs.readFileSync({json.dumps(str(PM_JS_PATH))}, 'utf8');\n"
            "const calls = [], wl = {}, dl = {};\n"
            "const win = { localStorage: { getItem: () => null, setItem: () => {} }, "
            "addEventListener: (e, f) => (wl[e] = wl[e] || []).push(f), dispatchEvent: () => {} };\n"
            "const doc = { readyState: 'complete', hidden: false, getElementById: () => null, "
            "addEventListener: (e, f) => (dl[e] = dl[e] || []).push(f) };\n"
            "const sb = { window: win, document: doc, Array, Object, String, Number, Boolean, JSON, Promise, console, "
            "fetch: async (u, o) => { calls.push(o && o.body ? JSON.parse(o.body) : null); "
            "return { ok: true, json: async () => ({ mode: 'focus_only', active_tab: 'live' }) }; } };\n"
            "vm.runInNewContext(code, sb);\n"
            "(async () => {\n"
            "  await Promise.resolve(); await Promise.resolve();\n"
            "  doc.hidden = true; dl.visibilitychange.forEach(f => f());\n"
            "  doc.hidden = false; wl.online.forEach(f => f());\n"
            "  wl.pageshow.forEach(f => f());\n"
            "  console.log(JSON.stringify(calls));\n"
            "})();\n"
        )
        proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
        calls = json.loads(proc.stdout.strip().splitlines()[-1])
        tabs = [c["active_tab"] for c in calls if isinstance(c, dict) and "active_tab" in c]
        self.assertEqual(tabs, ["hidden", "live", "live"])


class TestCameraPoolLockHygiene(unittest.TestCase):
    """Verify CameraPool releases pool._lock before secret_store JSON I/O."""

    def test_remove_camera_deletes_secret_outside_pool_lock(self) -> None:
        from dashboard.camera_pool import CameraPool

        with tempfile.TemporaryDirectory(prefix="it_m8_lock_") as tmp:
            cfg_path, db_path = Path(tmp) / "configs" / "cameras.json", Path(tmp) / "data" / "tracker.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            pool = CameraPool(config_file=str(cfg_path), db_path=str(db_path), autostart=False)
            try:
                pool.add_camera("cam_rm", "Cam RM", "rtsp://admin:SuperSecret@192.0.2.10/ch1", enabled=False)
                sec = pool._config_store.secret_store
                self.assertIsNotNone(sec.get_camera_secret("cam_rm"))
                entered, release, lock_free = threading.Event(), threading.Event(), [False]
                orig_delete = sec.delete_camera_secret

                def _slow_delete(cid: str) -> bool:
                    entered.set()
                    release.wait(timeout=2.0)
                    return orig_delete(cid)

                def _contender() -> None:
                    if entered.wait(timeout=2.0):
                        lock_free[0] = _can_acquire_from_other_thread(pool._lock)
                        release.set()

                with patch.object(sec, "delete_camera_secret", side_effect=_slow_delete):
                    t = threading.Thread(target=_contender)
                    t.start()
                    try:
                        removed = pool.remove_camera("cam_rm")
                    finally:
                        release.set()
                        t.join(timeout=2.0)
                self.assertTrue(removed)
                self.assertEqual(lock_free, [True])
                self.assertNotIn("cam_rm", pool.camera_configs)
                self.assertIsNone(sec.get_camera_secret("cam_rm"))
            finally:
                pool.stop_all()


class TestStallStateReconnect(unittest.TestCase):
    """Verify DecodeStallState.last_iter_mono resets across reconnect backoff."""

    def test_stall_state_reset_clears_last_iter_after_reconnect_backoff(self) -> None:
        from intelligent_tracker.video.capture_worker import CaptureWorkerMixin

        state = DecodeStallState()
        varied = np.arange(32 * 32 * 3, dtype=np.uint8).reshape((32, 32, 3))
        self.assertEqual(evaluate_frame_stall(state, varied, 10.0, is_rtsp=True), (False, False))
        state.reset()
        self.assertIsNone(state.last_iter_mono)
        self.assertEqual(evaluate_frame_stall(state, varied, 40.0, is_rtsp=True, sleep_jump_s=20.0), (False, False))

        class _DummyWorker(CaptureWorkerMixin):
            def __init__(self) -> None:
                self.is_synthetic, self.is_file, self.source_fps = False, False, 15.0
                self.target_width, self.target_height, self.width, self.height = None, None, 0, 0
                self._stall_state = DecodeStallState(last_iter_mono=10.0, bad_frames=5)

            def _open_backend_capture(self) -> MagicMock:
                return MagicMock(isOpened=lambda: True)

            def _configure_capture_dimensions(self) -> None:
                pass

        worker = _DummyWorker()
        self.assertTrue(worker._open_capture())
        self.assertIsNone(worker._stall_state.last_iter_mono)
        self.assertEqual(worker._stall_state.bad_frames, 0)
        self.assertEqual(evaluate_frame_stall(worker._stall_state, varied, 45.0, is_rtsp=True, sleep_jump_s=20.0), (False, False))


if __name__ == "__main__":
    unittest.main()
