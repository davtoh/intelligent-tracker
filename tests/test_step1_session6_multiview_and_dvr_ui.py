#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Milestone 2 tests: Multiview stability, Rec/AI sync, and active-DVR #videos contracts."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from dashboard.routers import video_jobs as video_jobs_router
from dashboard.services.camera_source_bootstrap import needs_recovery_restart
from dashboard.services.multiview.limits import get_multiview_limits
from dashboard.services.multiview.session import MultiviewSession
from dashboard.services.multiview.session_helpers import handle_missing_stream, update_subscription_tier
from dashboard.services.multiview.telemetry_sender import (
    _send_frame_without_cancel,
    build_multiview_telemetry,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"

_JS_AI_AND_REC = """
const vm = require('vm');
const makeBtn = () => ({ dataset: {}, classList: { _s: new Set(), toggle(k, v) { v ? this._s.add(k) : this._s.delete(k); }, contains(k) { return this._s.has(k); } }, textContent: '', title: '', disabled: false, setAttribute() {}, addEventListener() {} });
const recBtn = makeBtn();
const ctx = vm.createContext({
  window: {}, console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {}, addEventListener() {},
  document: {
    readyState: 'complete',
    getElementById: (id) => (id === 'btn-record-start' ? recBtn : id === 'camera-recording-bar' ? { setAttribute() {}, getAttribute: () => 'cam_01' } : null),
    querySelectorAll: () => [],
    addEventListener() {},
  },
  fetch: async () => ({ ok: false, json: async () => ({ detail: 'err' }) }),
  CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
});
ctx.window = ctx;
vm.runInContext(__OVERLAY_SRC__, ctx);
vm.runInContext(__REC_SRC__, ctx);
const armBtn = makeBtn();
const tile = { getAttribute: () => 'cam_01', querySelector: (s) => (s === '.btn-tile-arm' ? armBtn : null) };
const grid = { querySelectorAll: () => [tile] };
ctx.GridTileOverlay.handleTelemetry({ camera_id: 'cam_01', armed: true, ai_active: false, priority_tier: 'P2', tracks: [] }, grid);
const labelStandby = armBtn.textContent, activeStandby = armBtn.classList.contains('active'), titleStandby = armBtn.title;
ctx.GridTileOverlay.handleTelemetry({ camera_id: 'cam_01', armed: true, ai_active: true, priority_tier: 'P1', tracks: [] }, grid);
const labelOn = armBtn.textContent, activeOn = armBtn.classList.contains('active');
ctx.CameraRecording.onTelemetryUpdate({ camera_id: 'cam_01', is_recording: true, status: 'recording' }, 'cam_01');
ctx.CameraRecording.hydrateFromCameraList([{ id: 'cam_01', recording: { is_recording: false, status: 'idle' } }], { preserveActive: true });
const retained = recBtn.textContent.includes('Stop Recording') && !recBtn.disabled;
let loadOpts = null;
ctx.VideoScrubber = { loadVideosList: (o) => { loadOpts = o; } };
ctx.dispatchEvent = () => {};
ctx.CameraRecording.openInVideoStudio('rec_1.mp4');
console.log(JSON.stringify({ labelStandby, activeStandby, titleStandby, labelOn, activeOn, retained, loadOpts }));
"""

_JS_MSE_BACKOFF = """
const vm = require('vm');
let durations = [], retries = [], timers = [], fetchCount = 0, lastMs = null;
class FakeSB {
  constructor() { this.updating = false; this.cbs = {}; }
  addEventListener(k, fn) { this.cbs[k] = fn; }
  appendBuffer() { this.updating = true; }
}
class FakeMS {
  constructor() { this.readyState = 'open'; this._d = 0; this.cbs = {}; lastMs = this; }
  set duration(v) { this._d = v; durations.push(v); }
  get duration() { return this._d; }
  addEventListener(k, fn) { this.cbs[k] = fn; }
  addSourceBuffer() { this.sb = new FakeSB(); return this.sb; }
  endOfStream() {}
}
FakeMS.isTypeSupported = () => true;
const ctx = vm.createContext({
  window: {}, console, URL: { createObjectURL: () => 'blob:1', revokeObjectURL() {} },
  MediaSource: FakeMS,
  setTimeout: (fn, ms) => { retries.push(ms); timers.push(fn); return timers.length; },
  clearTimeout() {},
  fetch: async () => {
    fetchCount++;
    if (fetchCount <= 2) return { ok: false, status: 404 };
    return { ok: true, status: 200, text: async () => '#EXTM3U\\n#EXTINF:4.0,\\nseg1.m4s\\n#EXTINF:4.0,\\nseg2.m4s\\n', arrayBuffer: async () => new ArrayBuffer(8) };
  },
});
ctx.window = ctx;
vm.runInContext(__MSE_SRC__, ctx);
(async () => {
  const errs = [];
  const p = ctx.DvrMsePlayer.create({ src: '' }, { pollIntervalMs: 1000, onError: (e, info) => errs.push(info) });
  p.attach('/api/dvr/cam_01/index.m3u8');
  lastMs.cbs.sourceopen();
  await new Promise((r) => setImmediate(r));
  timers.pop()();
  await new Promise((r) => setImmediate(r));
  timers.pop()();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  lastMs.sb.updating = false;
  lastMs.sb.cbs.updateend();
  console.log(JSON.stringify({ errs, retries: retries.slice(0, 2), durations }));
})();
"""

_JS_DVR_FILTERS_JOBS = """
const vm = require('vm');
const listeners = {};
const btnAnalyze = { disabled: false, textContent: '', title: '' };
const btnAdd = { disabled: false, title: '' };
const delBtn = { disabled: false, title: '' };
let detectionsCalled = 0, videosRefreshed = 0;
const ctx = vm.createContext({
  window: {}, console, setTimeout: () => 1, clearTimeout() {},
  addEventListener: (k, fn) => { (listeners[k] = listeners[k] || []).push(fn); },
  ScrubberOverlay: { loadDetections: async () => { detectionsCalled++; return 'ok'; } },
  ScrubberPlaybackState: { setBaseEpoch() {}, updateTimelineUI() {} },
  VideoScrubber: { loadVideosList: () => { videosRefreshed++; } },
  DvrMsePlayer: { create: (_v, opts) => ({ attach: () => ({ ok: true }), detach() {}, getState: () => ({}), _opts: opts }) },
  document: {
    readyState: 'complete', visibilityState: 'visible', addEventListener() {},
    getElementById: (id) => (id === 'btn-video-analyze' ? btnAnalyze : id === 'btn-video-add-camera' ? btnAdd : null),
    querySelectorAll: (s) => (s === '.video-file-card' ? [{ getAttribute: () => 'rec_live.mp4', querySelector: (q) => (q === '.btn-del-video' ? delBtn : null), classList: { add() {}, remove() {} } }] : []),
  },
});
ctx.window = ctx;
vm.runInContext(__FILTERS_SRC__, ctx);
vm.runInContext(__BRIDGE_SRC__, ctx);
vm.runInContext(__JOBS_SRC__, ctx);
ctx.VideoLibraryFilters.setAllFiles([{ filename: 'rec_live.mp4', is_recording: true, camera_id: 'cam_01' }]);
ctx.VideoLibraryFilters.setState({ search: 'nonexistent' });
(listeners['video-seek-request'] || []).forEach((fn) => fn({ detail: { filename: 'rec_live.mp4' } }));
const clearedSearch = ctx.VideoLibraryFilters.getState().search;
ctx.ScrubberOverlay.loadDetections('rec_live.mp4');
const client = { getAllActiveJobs: () => [], getActiveJob: () => null };
ctx.VideoJobUI.syncActiveJobUI(client, 'rec_live.mp4');
ctx.VideoJobUI.updateSidebarCards(client);
(listeners['tab-changed'] || []).forEach((fn) => fn({ detail: { tabId: 'tab-videos' } }));
console.log(JSON.stringify({ clearedSearch, detectionsCalled, videosRefreshed, analyzeDisabled: btnAnalyze.disabled, addDisabled: btnAdd.disabled, delDisabled: delBtn.disabled, analyzeTitle: btnAnalyze.title }));
"""


def _run_node(script: str) -> dict:
    """Execute a Node.js VM harness script over stdin and return parsed JSON output."""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not available")
    proc = subprocess.run([node], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f"Node harness failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestMultiviewAndDvrBackend(unittest.TestCase):
    """Backend contracts for multiview timeout cancel, tier reset, grace window, and 409 DVR guard."""

    def test_slow_client_frame_send_cancels_and_releases_lock(self) -> None:
        async def _run() -> tuple[int, bool, bool]:
            cancelled = False

            async def _hanging_send(_payload: bytes) -> None:
                nonlocal cancelled
                try:
                    await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    cancelled = True
                    raise

            session = SimpleNamespace(
                _stopped=False, _send_lock=asyncio.Lock(),
                _ws=SimpleNamespace(send_bytes=_hanging_send),
                _limits=SimpleNamespace(send_timeout_s=0.03),
                _slow_skips=0, _last_sent_seq={},
            )
            await _send_frame_without_cancel(session, "cam_01", 7, b"jpeg")
            return session._slow_skips, cancelled, session._send_lock.locked()

        skips, cancelled, locked = asyncio.run(_run())
        self.assertEqual(skips, 1)
        self.assertTrue(cancelled)
        self.assertFalse(locked)

    def test_build_multiview_telemetry_ai_active_uses_target_fps(self) -> None:
        mgr_idle = SimpleNamespace(
            is_hibernating=False, is_armed=True,
            get_latest_telemetry=lambda: {"priority_tier": "P1", "target_fps": 0.0, "armed": True},
        )
        mgr_active = SimpleNamespace(
            is_hibernating=False, is_armed=True,
            get_latest_telemetry=lambda: {"priority_tier": "P1", "target_fps": 8.0, "armed": True},
        )
        self.assertFalse(build_multiview_telemetry("cam_01", mgr_idle)["ai_active"])
        self.assertTrue(build_multiview_telemetry("cam_01", mgr_active)["ai_active"])

    def test_tier_switch_resets_last_sent_seq_and_sender_cache(self) -> None:
        sender, mgr = MagicMock(), MagicMock()
        session = SimpleNamespace(
            _active={"cam_01": (mgr, 320)}, _last_sent_seq={"cam_01": 42},
            _sender=sender, _loop=None, _frame_event=None, _sub_id=lambda cid: f"s1:{cid}",
        )
        update_subscription_tier(session, "cam_01", mgr, 640)
        self.assertNotIn("cam_01", session._last_sent_seq)
        sender.clear_camera.assert_called_once_with("cam_01")
        self.assertEqual(session._active["cam_01"], (mgr, 640))

    def test_restart_grace_window_suppresses_transient_offline_removed(self) -> None:
        pool = SimpleNamespace(camera_configs={"cam_01": {"enabled": True}}, get_stream=lambda _cid: None)
        session = MultiviewSession(MagicMock(), pool=pool, limits=get_multiview_limits(), session_id="s1")
        session._restart_grace_s = 0.2
        session._active["cam_01"] = (MagicMock(), 640)
        session._sender = MagicMock()

        self.assertTrue(handle_missing_stream(session, "cam_01"))
        self.assertIn("cam_01", session._active)
        session._sender.enqueue_json.assert_not_called()

        session._missing_since["cam_01"] = time.monotonic() - 1.0
        self.assertFalse(handle_missing_stream(session, "cam_01"))
        self.assertNotIn("cam_01", session._active)
        session._sender.enqueue_json.assert_called_once()

    def test_armed_only_toggle_skips_restart_when_source_healthy_or_rewinding(self) -> None:
        vs = SimpleNamespace(is_file=True, loop_video=True, is_connected=False)
        mgr = SimpleNamespace(is_running=True, video_source=vs)
        with patch("dashboard.services.camera_source_bootstrap.CameraHealthManager") as hm:
            hm.return_value.get_health.return_value = SimpleNamespace(status="error")
            self.assertFalse(needs_recovery_restart("cam_01", {"enabled": True}, None, mgr, armed_only=True))
            self.assertTrue(needs_recovery_restart("cam_01", {"enabled": True}, None, mgr, armed_only=False))

    def test_analyze_and_transcode_return_409_before_exists_on_active_dvr(self) -> None:
        rec = {"camera_id": "cam_01", "recording_id": "r1", "filename": "live_missing.mp4"}
        with patch("dashboard.services.video_job_route_helpers.find_active_recording_for_file", return_value=rec), \
             patch("dashboard.routers.video_jobs.os.path.exists", return_value=False):
            resp_a = asyncio.run(video_jobs_router.analyze_video("live_missing.mp4", pool=None, sm=None))
            resp_t = asyncio.run(video_jobs_router.transcode_video("live_missing.mp4", pool=None, sm=None))
        self.assertEqual(resp_a.status_code, 409)
        self.assertEqual(resp_t.status_code, 409)


class TestMultiviewAndDvrFrontendContracts(unittest.TestCase):
    """Node VM contracts for AI badge, recording retention, MSE updateend/404, and #videos DVR."""

    def test_ai_active_badge_and_recording_retention_across_grid_switches(self) -> None:
        script = _JS_AI_AND_REC.replace(
            "__OVERLAY_SRC__", json.dumps((JS_DIR / "multiview" / "grid_tile_overlay.js").read_text(encoding="utf-8"))
        ).replace(
            "__REC_SRC__", json.dumps((JS_DIR / "camera_recording.js").read_text(encoding="utf-8"))
        )
        out = _run_node(script)
        self.assertIn("AI OFF", out["labelStandby"])
        self.assertFalse(out["activeStandby"])
        self.assertIn("Armed", out["titleStandby"])
        self.assertIn("AI ON", out["labelOn"])
        self.assertTrue(out["activeOn"])
        self.assertTrue(out["retained"])
        self.assertEqual(out["loadOpts"], {"force": True})

    def test_mse_updateend_duration_sync_and_404_backoff(self) -> None:
        script = _JS_MSE_BACKOFF.replace(
            "__MSE_SRC__", json.dumps((JS_DIR / "dvr_mse_player.js").read_text(encoding="utf-8"))
        )
        out = _run_node(script)
        self.assertEqual(out["errs"][0]["status"], 404)
        self.assertEqual(out["errs"][0]["retryDelayMs"], 1000)
        self.assertEqual(out["errs"][1]["retryDelayMs"], 2000)
        self.assertIn(8.0, out["durations"])

    def test_dvr_bridge_filters_and_jobs_ui_active_recording_guards(self) -> None:
        script = _JS_DVR_FILTERS_JOBS.replace(
            "__FILTERS_SRC__", json.dumps((JS_DIR / "video_library_filters.js").read_text(encoding="utf-8"))
        ).replace(
            "__BRIDGE_SRC__", json.dumps((JS_DIR / "dvr_library_bridge.js").read_text(encoding="utf-8"))
        ).replace(
            "__JOBS_SRC__", json.dumps((JS_DIR / "video_jobs_ui.js").read_text(encoding="utf-8"))
        )
        out = _run_node(script)
        self.assertEqual(out["clearedSearch"], "")
        self.assertEqual(out["detectionsCalled"], 0)
        self.assertGreaterEqual(out["videosRefreshed"], 1)
        self.assertTrue(out["analyzeDisabled"])
        self.assertTrue(out["addDisabled"])
        self.assertTrue(out["delDisabled"])
        self.assertIn("recording is active", out["analyzeTitle"])


if __name__ == "__main__":
    unittest.main()
