"""TZ-independent Node VM contract tests for Step 2 wall-clock frontend display (OBS-127)."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "dashboard" / "static"
JS_DIR = STATIC_DIR / "js"

_VM_PRELUDE = """
const fs = require('fs');
const vm = require('vm');
const byId = new Map();
const store = new Map();
const docListeners = new Map();
const winListeners = new Map();
const ctxCalls = [];
function makeEl(id, props = {}) {
  const attrs = new Map(Object.entries(props.attributes || {}));
  const classes = new Set();
  const listeners = new Map();
  const ctx2d = {
    fillStyle: '', strokeStyle: '', lineWidth: 1, font: '', textBaseline: 'top',
    save: () => ctxCalls.push(['save']), restore: () => ctxCalls.push(['restore']),
    clearRect: (...a) => ctxCalls.push(['clearRect', ...a]), scale: (...a) => ctxCalls.push(['scale', ...a]),
    fillRect: (...a) => ctxCalls.push(['fillRect', ...a]), strokeRect: (...a) => ctxCalls.push(['strokeRect', ...a]),
    fillText: (t, x, y) => ctxCalls.push(['fillText', String(t), x, y]),
  };
  const el = {
    id, value: '', textContent: '', innerHTML: '', hidden: false, disabled: false,
    style: {}, dataset: {}, children: [],
    classList: {
      add: (...c) => c.forEach((k) => classes.add(k)),
      remove: (...c) => c.forEach((k) => classes.delete(k)),
      toggle: (k, f) => (f === undefined ? (classes.has(k) ? classes.delete(k) : classes.add(k)) : (f ? classes.add(k) : classes.delete(k))),
      contains: (k) => classes.has(k),
    },
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
    dispatchEvent: (ev) => (listeners.get(ev.type) || []).forEach((fn) => fn(ev)),
    querySelector: () => null, querySelectorAll: () => [],
    getBoundingClientRect: () => ({ width: 640, height: 480 }),
    getContext: () => ctx2d, pause: () => {}, play: () => Promise.resolve(), load: () => {},
    ...props,
  };
  if (id) byId.set(id, el);
  return el;
}
const document = {
  readyState: 'complete',
  getElementById: (id) => byId.get(id) || null,
  createElement: (tag) => makeEl(tag),
  querySelector: () => null, querySelectorAll: () => [],
  addEventListener: (t, fn) => { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
};
const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Map, Set, JSON, Date, Intl, Promise,
  Infinity, NaN, isNaN, isFinite, parseFloat, parseInt, encodeURIComponent, decodeURIComponent,
  CSS: { escape: (s) => String(s) },
  Event: function Event(t) { this.type = t; },
  CustomEvent: function CustomEvent(t, init = {}) { this.type = t; this.detail = init.detail; },
  localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) },
  setTimeout: (fn) => 1, clearTimeout: () => {}, requestAnimationFrame: () => 1, cancelAnimationFrame: () => {},
  fetch: async () => ({ ok: false, json: async () => ({}) }),
  document,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.addEventListener = (t, fn) => { if (!winListeners.has(t)) winListeners.set(t, []); winListeners.get(t).push(fn); };
sandbox.dispatchEvent = (ev) => (winListeners.get(ev.type) || []).forEach((fn) => fn(ev));
vm.createContext(sandbox);
"""


def _run_node(files: list[Path], body: str) -> dict:
    """Execute JS files and test script inside an isolated Node.js VM context."""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("Node.js is required for JS VM verification")
    loaders = "\n".join(
        f"vm.runInContext(fs.readFileSync({json.dumps(str(p))}, 'utf8'), sandbox, {{ filename: {json.dumps(p.name)} }});"
        for p in files
    )
    script = f"{_VM_PRELUDE}\n{loaders}\n(async () => {{\n{body}\n}})().catch((e) => {{ console.error(e); process.exit(1); }});"
    proc = subprocess.run([node, "-e", script], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=15, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep2FrontendWallClock(unittest.TestCase):
    """Frontend wall-clock formatting, HUD, DVR, scrubber, and timeline contracts."""

    def test_wall_clock_parsing_and_formatting(self) -> None:
        """WallClock rejects relative offsets <= 1e8 and formats local clocks & UTC DB rows."""
        body = """
        const WC = sandbox.WallClock;
        const ts = 1764775845;
        const d = new Date(ts * 1000);
        const pad = (n) => String(n).padStart(2, '0');
        const expectedClock = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        const dbUtc = '2026-12-03 15:30:45';
        const expectedDbLocal = new Date('2026-12-03T15:30:45Z').toLocaleString();
        const plus16 = new Date((ts + 16) * 1000);
        const expectedPlus16 = `${pad(plus16.getHours())}:${pad(plus16.getMinutes())}:${pad(plus16.getSeconds())}`;
        console.log(JSON.stringify({
          rejectsNull: WC.toEpochSeconds(null) === null && WC.toEpochSeconds('') === null,
          rejectsSmall: WC.toEpochSeconds(0) === null && WC.toEpochSeconds(16.5) === null && WC.toEpochSeconds(1e8) === null,
          rejectsNaN: WC.toEpochSeconds(NaN) === null,
          acceptsSec: WC.toEpochSeconds(ts) === ts,
          acceptsMs: WC.toEpochSeconds(ts * 1000) === ts,
          clockMatch: WC.formatClock(ts) === expectedClock,
          dbUtcMatch: WC.formatDbUtc(dbUtc) === expectedDbLocal,
          dbFracOk: WC.formatDbUtc('2026-12-03 15:30:45.125') === new Date('2026-12-03T15:30:45.125Z').toLocaleString(),
          isoUtcOk: WC.toEpochSeconds('2026-12-03T15:30:45Z') === Date.parse('2026-12-03T15:30:45Z') / 1000,
          mediaClockMatch: WC.mediaWallClock(ts, 16) === expectedPlus16,
          mediaNullMatch: WC.mediaWallClock(null, 16) === '' && WC.mediaWallClock(10, 5) === '',
        }));
        """
        out = _run_node([JS_DIR / "wall_clock_format.js"], body)
        for key, val in out.items():
            self.assertTrue(val, f"Assertion failed for {key}: {out}")

    def test_scripts_traceability_and_budgets(self) -> None:
        """wall_clock_format.js loads first in scripts_traceability.html and budgets hold."""
        part = (STATIC_DIR / "partials" / "scripts_traceability.html").read_text(encoding="utf-8")
        lines = [ln.strip() for ln in part.splitlines() if ln.strip()]
        self.assertIn("wall_clock_format.js", lines[0])
        caps = {
            STATIC_DIR / "index.html": 179,
            STATIC_DIR / "video_scrubber.js": 339,
            JS_DIR / "scrubber_timeline_slider.js": 180,
            JS_DIR / "video_library.js": 471,
            JS_DIR / "video_batch_reports.js": 348,
            JS_DIR / "gallery_timeline.js": 348,
            JS_DIR / "scrubber_overlay.js": 344,
            JS_DIR / "live_player.js": 350,
            JS_DIR / "live_dvr_scrubber.js": 349,
            JS_DIR / "scrubber_playback_state.js": 349,
            JS_DIR / "scrubber_library_bridge.js": 349,
        }
        for path, cap in caps.items():
            count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(count, cap, f"{path.name}: {count}L > {cap}L")

    def test_canvas_hud_and_live_player_wall_clock(self) -> None:
        """CanvasHudOverlay and LivePlayer append local HH:MM:SS only for valid Unix timestamps."""
        body = """
        const hud = makeEl('stream-telemetry-hud');
        const lag = makeEl('stream-lag-badge', { hidden: true });
        const canvas = makeEl('c');
        const ts = 1764775845;
        const expected = sandbox.WallClock.formatClock(ts);
        sandbox.CanvasHudOverlay.drawCanvasHud(canvas.getContext('2d'), {
          cameraId: 'cam_1', cameraName: 'Lobby', telemetry: { fps: 24.0, timestamp: ts }, tracks: [{ id: 1 }],
        });
        const validTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        ctxCalls.length = 0;
        sandbox.CanvasHudOverlay.drawCanvasHud(canvas.getContext('2d'), {
          cameraId: 'cam_1', cameraName: 'Lobby', telemetry: { fps: 24.0, timestamp: 12.5 }, tracks: [],
        });
        const relTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        sandbox.LivePlayer.updateInferenceLagHud({ camera_id: 'cam_1', resolution: '1280x720', fps: 24.0, timestamp: ts });
        const hudValid = hud.textContent;
        sandbox.LivePlayer.updateInferenceLagHud({ camera_id: 'cam_1', resolution: '1280x720', fps: 24.0 });
        const hudNoTs = hud.textContent;
        console.log(JSON.stringify({ expected, validTexts, relTexts, hudValid, hudNoTs }));
        """
        out = _run_node([JS_DIR / "wall_clock_format.js", JS_DIR / "canvas_hud_overlay.js", JS_DIR / "live_player.js"], body)
        self.assertEqual(out["validTexts"][0], "Lobby • 24.0 FPS")
        self.assertIn(f" • {out['expected']}", out["validTexts"][1])
        self.assertEqual(out["relTexts"][1], "Tracks: 0")
        self.assertEqual(out["hudValid"], f"CAM_1 • 1280x720 • 24.0 FPS • {out['expected']}")
        self.assertEqual(out["hudNoTs"], "CAM_1 • 1280x720 • 24.0 FPS")

    def test_live_dvr_scrubber_playhead_wall_clock(self) -> None:
        """LiveDvrScrubber tracks dvr.started_at and formats live + past playhead wall clock."""
        body = """
        const bar = makeEl('live-dvr-scrubber-bar');
        const slider = makeEl('live-dvr-slider');
        const label = makeEl('live-dvr-time-label');
        const badge = makeEl('live-dvr-mode-badge');
        const liveBtn = makeEl('btn-live-dvr-jump-live');
        makeEl('live-stream-img');
        makeEl('live-dvr-video');
        sandbox.DvrMsePlayer = { create: () => ({ attach: () => ({ ok: true }), detach: () => {}, seekTo: () => {}, getState: () => ({ attached: false }) }) };
        const startedAt = 1764775800;
        sandbox.LiveDvrScrubber.onTelemetry({
          camera_id: 'cam_1',
          dvr: { active: true, dvr_id: 'd1', playlist_url: '/api/dvr/d1/hls/index.m3u8', started_at: startedAt, window_start_sec: 0, window_end_sec: 30 },
        });
        const liveTxt = label.textContent;
        const expectedLive = sandbox.WallClock.mediaWallClock(startedAt, 30);
        sandbox.LiveDvrScrubber.handleSliderInput(50);
        const pastTxt = label.textContent;
        const expectedPast = sandbox.WallClock.mediaWallClock(startedAt, 15);
        sandbox.LiveDvrScrubber.onTelemetry({ camera_id: 'cam_1', dvr: { active: false } });
        console.log(JSON.stringify({ liveTxt, expectedLive, pastTxt, expectedPast, clearedAt: sandbox.LiveDvrScrubber.getState().startedAt }));
        """
        out = _run_node([JS_DIR / "wall_clock_format.js", JS_DIR / "live_dvr_scrubber.js"], body)
        self.assertIn(out["expectedLive"], out["liveTxt"])
        self.assertIn(out["expectedPast"], out["pastTxt"])
        self.assertIsNone(out["clearedAt"])

    def test_scrubber_playback_state_and_bridge_wiring(self) -> None:
        """ScrubberPlaybackState displays wall clock only when baseEpoch is valid and bridges wire started_at."""
        body = """
        const vp = makeEl('scrubber-video-player', { currentTime: 16, duration: 30, paused: true, videoWidth: 640, videoHeight: 360 });
        const sl = makeEl('scrubber-timeline-slider'), disp = makeEl('scrubber-time-display');
        makeEl('scrubber-overlay-canvas', { parentElement: makeEl('vp') });
        makeEl('tab-videos', { classList: { contains: () => false, add: () => {}, remove: () => {}, toggle: () => {} } });
        sandbox.DvrMsePlayer = { create: () => ({ attach: () => ({ ok: true }), detach: () => {}, getState: () => ({}) }) };
        const base = 1764775800, S = sandbox.ScrubberPlaybackState;
        S.setBaseEpoch(null); S.updateTimelineUI(vp, sl, disp); const noEpochTxt = disp.textContent;
        S.setBaseEpoch(16); S.updateTimelineUI(vp, sl, disp); const smallEpochTxt = disp.textContent;
        S.setBaseEpoch(base); S.updateTimelineUI(vp, sl, disp); const validTxt = disp.textContent;
        const expectedWall = sandbox.WallClock.mediaWallClock(base, 16);
        sandbox.DvrLibraryBridge.loadSource(vp, '/api/dvr/d1/hls/index.m3u8', 'live.mp4', { isRecording: true, startedAt: base + 60 });
        const dvrEpoch = S.getBaseEpoch();
        sandbox.ScrubberLibraryBridge.syncLoadedVideoUI('upload.mp4', true, 'h264', {});
        const resetEpoch = S.getBaseEpoch();
        sandbox.fetch = async () => ({ ok: true, json: async () => ({ started_at: base + 120, frame_detections: [], source_resolution: [640, 360] }) });
        await sandbox.ScrubberOverlay.loadDetections('cam_01_20261203.mp4', 'run_1');
        console.log(JSON.stringify({ noEpochTxt, smallEpochTxt, validTxt, expectedWall, dvrEpoch, resetEpoch, overlayEpoch: S.getBaseEpoch(), base }));
        """
        files = [JS_DIR / f for f in ("wall_clock_format.js", "scrubber_playback_state.js", "scrubber_overlay.js", "scrubber_library_bridge.js", "dvr_library_bridge.js")]
        out = _run_node(files, body)
        self.assertEqual(out["noEpochTxt"], "0:16.00 / 0:30.00 (Frame #480)")
        self.assertEqual(out["smallEpochTxt"], "0:16.00 / 0:30.00 (Frame #480)")
        self.assertEqual(out["validTxt"], f"0:16.00 / 0:30.00 (Frame #480) • 🕒 {out['expectedWall']}")
        self.assertEqual(out["dvrEpoch"], out["base"] + 60)
        self.assertIsNone(out["resetEpoch"])
        self.assertEqual(out["overlayEpoch"], out["base"] + 120)

    def test_video_library_batch_reports_and_timeline_local_time(self) -> None:
        """VideoLibrary, VideoBatchReports, and GalleryTimeline format wall-clock timestamps cleanly."""
        body = """
        const recAt = 1764775845;
        const cardWith = sandbox.VideoLibrary.renderVideoFileCard({ filename: 'c_2026.mp4', video_url: '/videos/c.mp4', size_mb: 1.5, codec: 'h264', web_compatible: true, resolution: '640x480', recorded_at: recAt }, '');
        const cardWithout = sandbox.VideoLibrary.renderVideoFileCard({ filename: 'up.mp4', video_url: '/videos/up.mp4', size_mb: 1.5, codec: 'h264', web_compatible: true, resolution: '640x480', recorded_at: null }, '');
        const repHtml = sandbox.VideoBatchReports.renderReportCards({ frames_processed: 5 }, 'c_2026.mp4', {}, [{ run_id: 'r1', started_at: recAt, config: {} }, { run_id: 'r2', timestamp: recAt + 60, config: {} }], 'r1');
        const listEl = makeEl('sightings-timeline-list');
        sandbox.fetch = async () => ({ ok: true, json: async () => ({ items: [{ id: 1, track_id: 7, entity_name: 'Alice', timestamp: '2026-12-03 15:30:45', confidence: 0.9 }], total: 1, has_more: false }) });
        await sandbox.GalleryTimeline.loadSightings();
        console.log(JSON.stringify({
          expectedDt: sandbox.WallClock.formatDateTime(recAt),
          expectedRun2: sandbox.WallClock.formatDateTime(recAt + 60),
          expectedUtc: sandbox.WallClock.formatDbUtc('2026-12-03 15:30:45'),
          cardWith, cardWithout, repHtml, timelineHtml: listEl.innerHTML,
        }));
        """
        files = [JS_DIR / "wall_clock_format.js", JS_DIR / "video_library.js", JS_DIR / "video_batch_reports.js", JS_DIR / "gallery_timeline.js"]
        out = _run_node(files, body)
        self.assertIn(f"🕒 {out['expectedDt']}", out["cardWith"])
        self.assertNotIn("🕒", out["cardWithout"])
        self.assertIn(f"(Latest · {out['expectedDt']})", out["repHtml"])
        self.assertIn(f"({out['expectedRun2']})", out["repHtml"])
        self.assertIn(f"🕒 {out['expectedUtc']}", out["timelineHtml"])
        self.assertNotIn("2026-12-03 15:30:45", out["timelineHtml"])
