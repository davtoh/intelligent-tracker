"""Milestone 3 verification: Studio isolation, BEV badge stability, Live HUD & Live-DVR scrubber."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.dependencies import get_scenario_mgr
from dashboard.routers.scenarios import router as scenarios_router
from intelligent_tracker.scenarios import ScenarioManager

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "dashboard" / "static"
JS_DIR = STATIC_DIR / "js"


_NODE_VM_HARNESS = """
const vm = require('vm');
const byId = new Map();
const ctxCalls = [];
function makeCtx() {
  return {
    save: () => {}, restore: () => {}, clearRect: (...a) => ctxCalls.push(['clearRect', ...a]),
    fillRect: (...a) => ctxCalls.push(['fillRect', ...a]), strokeRect: (...a) => ctxCalls.push(['strokeRect', ...a]),
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, closePath: () => {},
    arc: (...a) => ctxCalls.push(['arc', ...a]), fill: () => {}, stroke: () => {},
    setLineDash: () => {}, fillText: (...a) => ctxCalls.push(['fillText', ...a]),
    measureText: (t) => ({ width: String(t || '').length * 7 }), setTransform: () => {},
  };
}
function makeEl(id, tag = 'div', extra = {}) {
  const attrs = new Map();
  const classes = new Set();
  const listeners = {};
  const el = {
    id, tagName: tag.toUpperCase(), style: {}, dataset: {}, innerHTML: '', textContent: '', value: '',
    hidden: false, options: [], selectedOptions: [], children: [], clientWidth: 0, scrollWidth: 0,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c))),
    },
    get className() { return [...classes].join(' '); },
    set className(v) { classes.clear(); String(v || '').split(/\\s+/).filter(Boolean).forEach((x) => classes.add(x)); },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    hasAttribute: (k) => attrs.has(k),
    removeAttribute: (k) => attrs.delete(k),
    appendChild: (c) => { el.children.push(c); if (c.tagName === 'OPTION') el.options.push(c); if (c.children) c.children.forEach((x) => { if (x.tagName === 'OPTION') el.options.push(x); }); return c; },
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatchEvent: (ev) => { (listeners[ev.type] || []).forEach((fn) => fn(ev)); return true; },
    querySelector: () => makeEl('', 'div'),
    getContext: () => makeCtx(),
    getBoundingClientRect: () => ({ left: 0, top: 0, width: el.width || 640, height: el.height || 480 }),
    _listeners: listeners, _attrs: attrs,
    ...extra,
  };
  if (id) byId.set(id, el);
  return el;
}
const sb = {
  console, setTimeout, clearTimeout, setInterval, clearInterval, Math, Number, String, Array, Object, Boolean, Date, Promise, Map, Set, RegExp, JSON,
  Event: class Event { constructor(type) { this.type = type; } },
  document: { readyState: 'complete', body: makeEl('body', 'body'), getElementById: (id) => byId.get(id) || null, querySelectorAll: () => [], createElement: (tag) => makeEl('', tag), addEventListener: () => {} },
  localStorage: { _m: new Map(), getItem(k) { return this._m.get(k) || null; }, setItem(k, v) { this._m.set(k, String(v)); }, removeItem(k) { this._m.delete(k); } },
  addEventListener: () => {}, removeEventListener: () => {}, makeEl, byId, ctxCalls, process,
};
sb.window = sb; sb.globalThis = sb; sb.self = sb;
const ctx = vm.createContext(sb);
for (const src of __SOURCES__) vm.runInContext(src, ctx);
vm.runInContext(`(async () => { ${__BODY__} })().catch((e) => { console.error(e); process.exit(1); });`, ctx);
"""


def _run_node_vm(script_paths: list[Path], test_body: str) -> dict:
    sources = [p.read_text(encoding="utf-8") for p in script_paths]
    harness = _NODE_VM_HARNESS.replace("__SOURCES__", json.dumps(sources)).replace("__BODY__", json.dumps(test_body))
    proc = subprocess.run(
        ["node", "-"], input=harness, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False, timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep1Session4StudioAndScrubber(unittest.TestCase):
    """Verify OBS-107, OBS-110, OBS-113, OBS-114, OBS-117, OBS-120, OBS-123, OBS-124."""

    def test_obs107_shape_editor_visibility_guard_and_mode_reset(self) -> None:
        body = """
        const state = {
          mode: 'idle',
          overlayVisibility: { zones: false, tripwires: false },
          zones: [{ name: 'Z1', polygon: [[0, 0], [100, 0], [100, 100], [0, 100]] }],
          tripwires: [{ name: 'T1', line_segment: [[10, 50], [90, 50]] }],
        };
        window.StudioShapeEditor.init(() => state, { drawOverlay: () => {} });
        const hiddenZoneHit = window.StudioShapeEditor.hitTest({ x: 50, y: 50 });
        const hiddenTwHit = window.StudioShapeEditor.hitTest({ x: 50, y: 50 });
        ctxCalls.length = 0;
        window.StudioShapeEditor.drawSelection(makeEl('c', 'canvas').getContext('2d'), {}, state);
        const hiddenArcs = ctxCalls.filter((c) => c[0] === 'arc').length;
        state.overlayVisibility.zones = true;
        const visibleZoneHit = window.StudioShapeEditor.hitTest({ x: 50, y: 50 });
        ctxCalls.length = 0;
        window.StudioShapeEditor.drawSelection(makeEl('c', 'canvas').getContext('2d'), {}, state);
        const visibleArcs = ctxCalls.filter((c) => c[0] === 'arc').length;
        console.log(JSON.stringify({ hiddenZoneHit, hiddenTwHit, hiddenArcs, visibleZoneHit, visibleArcs }));
        """
        out = _run_node_vm([JS_DIR / "studio_shape_editor.js"], body)
        self.assertIsNone(out["hiddenZoneHit"])
        self.assertIsNone(out["hiddenTwHit"])
        self.assertEqual(out["hiddenArcs"], 0)
        self.assertEqual(out["visibleZoneHit"]["name"], "Z1")
        self.assertGreater(out["visibleArcs"], 0)

    def test_obs110_scenarios_api_rejects_video_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = ScenarioManager(config_path=str(Path(tmp) / "scenarios.yaml"))
            app = FastAPI()
            app.include_router(scenarios_router)
            app.dependency_overrides[get_scenario_mgr] = lambda: sm
            client = TestClient(app)
            get_resp = client.get("/api/scenarios/sample_clip.mp4")
            self.assertEqual(get_resp.status_code, 200)
            self.assertEqual(get_resp.json()["zones"], [])
            self.assertNotIn("sample_clip.mp4", sm.cameras)
            z_resp = client.post("/api/scenarios/zones", json={"camera_id": "sample_clip.mp4", "name": "BadZone", "polygon": [[0, 0], [10, 0], [10, 10]]})
            tw_resp = client.post("/api/scenarios/tripwires", json={"camera_id": "video:clip.mp4", "name": "BadTW", "line_segment": [[0, 0], [10, 10]]})
            h_resp = client.post("/api/scenarios/homography", json={"camera_id": "rec.mkv", "src_points": [[0, 0], [10, 0], [10, 10], [0, 10]]})
            self.assertEqual((z_resp.status_code, tw_resp.status_code, h_resp.status_code), (400, 400, 400))

    def test_obs113_obs117_obs120_hud_title_and_bbox_isolation(self) -> None:
        body = """
        const canvas = makeEl('studio-drawing-canvas', 'canvas', { width: 640, height: 480 });
        const img = makeEl('live-stream-img', 'img', { naturalWidth: 640, naturalHeight: 480, clientWidth: 640, clientHeight: 480 });
        const liveCanvas = makeEl('interactive-canvas', 'canvas', { width: 640, height: 480, style: { width: '640px', height: '480px' } });
        window.CanvasHudOverlay.drawCanvasHud(canvas.getContext('2d'), { clearWidth: 640, clearHeight: 480 });
        const fallbackHudTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        ctxCalls.length = 0;
        window.StudioCanvas.drawOverlay(canvas.getContext('2d'), canvas, 'idle', [], null, {
          activeCamera: 'cam_01', cameraName: 'Lobby Cam', telemetry: { fps: 24.5 },
          tracks: [{ id: 1, entity_name: 'SYNTHETIC', bbox: [10, 10, 50, 50] }],
          overlayVisibility: { zones: true, tripwires: true, bev: true, hud: true },
        });
        const studioTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        const studioRects = ctxCalls.filter((c) => c[0] === 'strokeRect').length;
        ctxCalls.length = 0;
        window.latestTelemetry = { camera_id: 'cam_01', fps: 29.8 };
        window.InteractiveCanvas.drawOverlay(liveCanvas.getContext('2d'), liveCanvas, img, [], null, { cameraId: 'cam_01', cameraName: 'Main Gate' });
        const liveTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        console.log(JSON.stringify({ fallbackHudTexts, studioTexts, studioRects, liveTexts }));
        """
        files = [JS_DIR / "canvas_hud_overlay.js", JS_DIR / "unified_canvas_overlay.js", JS_DIR / "studio_canvas.js", JS_DIR / "interactive_canvas.js"]
        out = _run_node_vm(files, body)
        self.assertTrue(any("Canvas • LIVE" in t for t in out["fallbackHudTexts"]))
        self.assertFalse(any("Live Canvas" in t for t in out["fallbackHudTexts"]))
        self.assertTrue(any("Lobby Cam • 24.5 FPS" in t for t in out["studioTexts"]))
        self.assertFalse(any("SYNTHETIC" in t for t in out["studioTexts"]))
        self.assertEqual(out["studioRects"], 1)  # HUD card only, zero leaked track bboxes
        self.assertTrue(any("Main Gate • 29.8 FPS" in t for t in out["liveTexts"]))

    def test_obs123_bev_badge_stability(self) -> None:
        body = """
        const badge = makeEl('bev-metric-scale', 'span', { textContent: 'World Calibrated', className: 'badge badge-success' });
        const pip = makeEl('live-bev-pip-canvas', 'canvas', { width: 200, height: 200 });
        const studioBev = makeEl('bev-minimap-canvas', 'canvas', { width: 320, height: 320 });
        const calls = [];
        window.BEVMinimap = { render: (_c, _h, _z, _cam, opts) => { calls.push(opts || {}); if (!opts?.skipBadge) badge.textContent = 'Pixel Est.'; } };
        window.App = { getActiveCameraId: () => 'cam_01' };
        window.StudioOverlays.init(() => ({ activeCamera: 'cam_01', homography: null, zones: [], overlays: { bev_minimap: true } }));
        window.StudioOverlays.syncLiveBevPip(true);
        window.WorldTacticalMinimapView.fetchAndRender(studioBev, 'cam_01', null, [], true);
        console.log(JSON.stringify({ badgeText: badge.textContent, allSkipped: calls.every((o) => o.skipBadge === true), callCount: calls.length }));
        """
        out = _run_node_vm([JS_DIR / "studio_overlays.js", JS_DIR / "world_minimap.js"], body)
        self.assertEqual(out["badgeText"], "World Calibrated")
        self.assertTrue(out["allSkipped"])
        self.assertGreaterEqual(out["callCount"], 2)

    def test_obs114_live_dvr_scrubber_updates_on_playlist_growth(self) -> None:
        body = """
        const video = makeEl('scrubber-video-player', 'video', { duration: Infinity, currentTime: 4.0 });
        const slider = makeEl('video-timeline-slider', 'input', { value: '0' });
        const timeEl = makeEl('video-time-display', 'span');
        let onUpdateCb = null;
        window.DvrMsePlayer = {
          create: (_v, opts) => { onUpdateCb = opts.onPlaylistUpdate; return { attach: () => ({ ok: true }), detach: () => {}, getState: () => ({}) }; },
        };
        const ctrl = window.ScrubberTimelineSlider.create({ videoPlayer: video, slider, timeDisplay: timeEl });
        ctrl.bind();
        window.DvrLibraryBridge.loadSource(video, '/api/dvr/dvr1/hls/index.m3u8', 'rec.mp4', { isRecording: true });
        onUpdateCb({ totalDurationSec: 16.0, ended: false, segments: [] });
        const afterGrow = { sliderVal: Number(slider.value), text: timeEl.textContent, dur: video.__dvrDurationSec };
        slider.value = '50';
        slider._listeners.input[0]({ target: slider });
        console.log(JSON.stringify({ afterGrow, seekedTime: video.currentTime }));
        """
        files = [JS_DIR / "dvr_library_bridge.js", JS_DIR / "scrubber_playback_state.js", JS_DIR / "scrubber_timeline_slider.js"]
        out = _run_node_vm(files, body)
        self.assertEqual(out["afterGrow"]["dur"], 16.0)
        self.assertAlmostEqual(out["afterGrow"]["sliderVal"], 25.0, places=1)
        self.assertIn("0:16.00", out["afterGrow"]["text"])
        self.assertAlmostEqual(out["seekedTime"], 8.0, places=1)

    def test_obs124_loaded_title_checks_overflow_before_truncating(self) -> None:
        body = """
        const wideEl = makeEl('scrubber-loaded-title', 'h3', { clientWidth: 500, scrollWidth: 320 });
        window.ScrubberLibraryBridge.updateLoadedTitle('very_long_camera_recording_2026_12_03_hallway_main_entrance.mp4');
        const wideState = { text: wideEl.textContent, hasTrigger: wideEl.classList.contains('truncate-trigger') };
        wideEl.clientWidth = 180; wideEl.scrollWidth = 420;
        window.ScrubberLibraryBridge.updateLoadedTitle('very_long_camera_recording_2026_12_03_hallway_main_entrance.mp4');
        const narrowState = { text: wideEl.textContent, hasTrigger: wideEl.classList.contains('truncate-trigger') };
        console.log(JSON.stringify({ wideState, narrowState }));
        """
        out = _run_node_vm([JS_DIR / "text_truncation_manager.js", JS_DIR / "scrubber_library_bridge.js"], body)
        self.assertEqual(out["wideState"]["text"], "Loaded: very_long_camera_recording_2026_12_03_hallway_main_entrance.mp4")
        self.assertFalse(out["wideState"]["hasTrigger"])
        self.assertIn("...", out["narrowState"]["text"])
        self.assertTrue(out["narrowState"]["hasTrigger"])


if __name__ == "__main__":
    unittest.main()
