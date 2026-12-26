#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node VM frontend tests for Step 3 Session 4: BEV trails, overlay trails & decoupled recording."""

import json
import pathlib
import shutil
import subprocess
import unittest

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "dashboard" / "static"
TEMPLATES_DIR = ROOT_DIR / "dashboard" / "templates"

_VM_PRELUDE = r"""
const fs = require('fs'), vm = require('vm');
const byId = new Map(), fetchCalls = [], ctxCalls = [];
function makeCtx() {
  return {
    lineCap: '', lineJoin: '', globalAlpha: 1, strokeStyle: '', fillStyle: '', lineWidth: 1, font: '',
    clearRect: (...a) => ctxCalls.push(['clearRect', ...a]),
    fillRect: (...a) => ctxCalls.push(['fillRect', ...a]),
    strokeRect: (...a) => ctxCalls.push(['strokeRect', ...a]),
    beginPath: () => ctxCalls.push(['beginPath']),
    moveTo: (...a) => ctxCalls.push(['moveTo', ...a]),
    lineTo: (...a) => ctxCalls.push(['lineTo', ...a]),
    closePath: () => ctxCalls.push(['closePath']),
    fill: () => ctxCalls.push(['fill']),
    stroke: () => ctxCalls.push(['stroke']),
    arc: (...a) => ctxCalls.push(['arc', ...a]),
    save: () => ctxCalls.push(['save']),
    restore: () => ctxCalls.push(['restore']),
    setTransform: () => {}, setLineDash: () => {},
    measureText: (t) => ({ width: String(t).length * 6 }),
    fillText: (...a) => ctxCalls.push(['fillText', ...a]),
  };
}
function makeEl(id, extra = {}) {
  const listeners = {}, attrs = new Map(), classes = new Set(extra.classes || []);
  const ctx = makeCtx();
  return {
    id, value: '', checked: false, hidden: false, disabled: false, innerHTML: '', textContent: '', src: '',
    width: 640, height: 480, clientWidth: 640, clientHeight: 480, naturalWidth: 640, naturalHeight: 480,
    style: {}, dataset: {}, options: [], selectedOptions: [],
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    classList: { contains: (c) => classes.has(c), add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)) },
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    _emit: (ev, payload) => (listeners[ev] || []).forEach((fn) => fn(payload)),
    querySelectorAll: () => [], querySelector: () => null,
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }),
    getContext: () => ctx,
    ...extra,
  };
}
const sandbox = {
  console, Date, Math, Set, Map, Array, Object, Number, String, Boolean, JSON, Promise, Infinity,
  isNaN, parseFloat, parseInt, encodeURIComponent,
  HTMLElement: function () {},
  CustomEvent: function (t, i = {}) { this.type = t; this.detail = i.detail; },
  Event: function (t) { this.type = t; },
  getComputedStyle: () => ({ direction: 'ltr' }),
  setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
  fetch: (url, opts = {}) => {
    fetchCalls.push({ url, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
    return Promise.resolve({ ok: true, json: async () => ({ camera_id: 'cam_01', is_recording: true, status: 'recording' }) });
  },
  document: {
    readyState: 'complete', hidden: false,
    getElementById: (id) => byId.get(id) || null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  addEventListener: () => {}, dispatchEvent: () => {},
  makeEl, byId, fetchCalls, ctxCalls,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
"""


def _run_vm(js_files: list[pathlib.Path], script: str) -> dict:
    if not shutil.which("node"):
        raise unittest.SkipTest("Node.js is required for JS VM verification")
    loaders = "\n".join(
        f"vm.runInContext(fs.readFileSync({json.dumps(str(p))}, 'utf8'), sandbox);"
        for p in js_files
    )
    wrapped = (
        _VM_PRELUDE
        + loaders
        + "\n(async () => {\n"
        + script
        + "\n})().catch(e => { console.error(e); process.exit(1); });"
    )
    proc = subprocess.run(["node", "-e", wrapped], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep3Session4TrailsAndLayersFrontend(unittest.TestCase):
    """Verify BEV trails, overlay trail toggles/rendering, scrubber synthesis, and recording bar UI."""

    def test_bev_minimap_trail_accumulation_cap_ttl_and_camera_clear(self) -> None:
        script = """
        const canvas = makeEl('live-bev-pip-canvas', { width: 320, height: 320 });
        const hom = { is_calibrated: true, metric_width: 10, metric_height: 10, homography_matrix: [[1,0,0],[0,1,0],[0,0,1]] };
        for (let i = 0; i < 65; i += 1) {
          sandbox.latestTelemetry = { camera_id: 'cam_01', active_tracks: [{ id: 7, ground_pos: [i * 0.1, i * 0.1] }] };
          ctxCalls.length = 0;
          sandbox.BEVMinimap.render(canvas, hom, [], 'cam_01', { nowMs: 1000 + i * 100, visibility: { trails: true } });
        }
        const cappedLen = (sandbox.BEVMinimap.getTrailHistory('cam_01')['7'] || []).length;
        const firstArcIdx = ctxCalls.findIndex((c) => c[0] === 'arc');
        const linesWithTrails = ctxCalls.slice(0, firstArcIdx).filter((c) => c[0] === 'lineTo').length;
        ctxCalls.length = 0;
        sandbox.BEVMinimap.render(canvas, hom, [], 'cam_01', { nowMs: 1000 + 65 * 100 });
        const defaultArcIdx = ctxCalls.findIndex((c) => c[0] === 'arc');
        const linesDefault = ctxCalls.slice(0, defaultArcIdx).filter((c) => c[0] === 'lineTo').length;
        // Advance past 15s TTL -> old points pruned, only fresh point remains
        sandbox.latestTelemetry = { camera_id: 'cam_01', active_tracks: [{ id: 7, ground_pos: [9.0, 9.0] }] };
        sandbox.BEVMinimap.render(canvas, hom, [], 'cam_01', { nowMs: 50000 });
        const afterTtlLen = (sandbox.BEVMinimap.getTrailHistory('cam_01')['7'] || []).length;
        // Switch camera -> cam_01 trails cleared automatically
        sandbox.latestTelemetry = { camera_id: 'cam_02', active_tracks: [{ id: 9, ground_pos: [2.0, 3.0] }] };
        sandbox.BEVMinimap.render(canvas, hom, [], 'cam_02', { nowMs: 50100 });
        const cam1AfterSwitch = Object.keys(sandbox.BEVMinimap.getTrailHistory('cam_01')).length;
        sandbox.BEVMinimap.clearTrails('cam_02');
        const cam2AfterClear = Object.keys(sandbox.BEVMinimap.getTrailHistory('cam_02')).length;
        console.log(JSON.stringify({ cappedLen, linesWithTrails, linesDefault, afterTtlLen, cam1AfterSwitch, cam2AfterClear }));
        """
        out = _run_vm([STATIC_DIR / "js" / "bev_minimap.js"], script)
        self.assertEqual(out["cappedLen"], 60)
        self.assertGreater(out["linesWithTrails"], out["linesDefault"])
        self.assertEqual(out["linesDefault"], 8)
        self.assertEqual(out["afterTtlLen"], 1)
        self.assertEqual(out["cam1AfterSwitch"], 0)
        self.assertEqual(out["cam2AfterClear"], 0)

    def test_overlay_control_bar_and_toolbar_expose_trails_toggle(self) -> None:
        script = """
        const liveBar = makeEl('live-overlay-control-bar');
        const scrubBar = makeEl('scrubber-overlay-layers');
        byId.set('live-overlay-control-bar', liveBar);
        byId.set('scrubber-overlay-layers', scrubBar);
        sandbox.OverlayControlBar.mount({ container: liveBar, variant: 'live' });
        sandbox.OverlayLayerToolbar.renderToolbar({
          descriptors: [{ runId: 'r1', label: 'Run 1', title: 'R1', palette: { id: 'cyan' } }],
          activeRunIds: new Set(['r1']), hasLiveJob: false,
        });
        console.log(JSON.stringify({
          liveHasTrailsKey: sandbox.OverlayControlBar.LIVE_TOGGLES.some((t) => t.key === 'trails'),
          scrubHasTrailsKey: sandbox.OverlayControlBar.SCRUBBER_FEATURE_TOGGLES.some((t) => t.key === 'trails'),
          toolbarHasTrailsKey: sandbox.OverlayLayerToolbar.FEATURE_TOGGLES.some((t) => t.key === 'trails'),
          liveHtmlHasTrails: liveBar.innerHTML.includes('overlay-toggle-trails'),
          scrubHtmlHasTrails: scrubBar.innerHTML.includes('data-feature-key="trails"'),
        }));
        """
        out = _run_vm([STATIC_DIR / "js" / "overlay_control_bar.js", STATIC_DIR / "js" / "overlay_layer_toolbar.js"], script)
        self.assertTrue(out["liveHasTrailsKey"])
        self.assertTrue(out["scrubHasTrailsKey"])
        self.assertTrue(out["toolbarHasTrailsKey"])
        self.assertTrue(out["liveHtmlHasTrails"])
        self.assertTrue(out["scrubHtmlHasTrails"])

    def test_unified_canvas_overlay_draws_track_trail_when_enabled(self) -> None:
        script = """
        const canvas = makeEl('c');
        const ctx = canvas.getContext('2d');
        const track = { id: 1, bbox: [100, 100, 40, 60], trail: [[80, 90], [100, 110], [120, 130]] };
        sandbox.UnifiedCanvasOverlay.renderScene(ctx, {
          clear: false, tracks: [track], visibility: { bboxes: false, track_ids: false, dwell_timers: false, trails: false },
        });
        const linesWhenOff = ctxCalls.filter((c) => c[0] === 'lineTo').length;
        sandbox.UnifiedCanvasOverlay.renderScene(ctx, {
          clear: false, tracks: [track], visibility: { bboxes: false, track_ids: false, dwell_timers: false, trails: true },
        });
        const linesWhenOn = ctxCalls.filter((c) => c[0] === 'lineTo').length;
        const strokesWhenOn = ctxCalls.filter((c) => c[0] === 'stroke').length;
        console.log(JSON.stringify({
          defaultTrails: sandbox.UnifiedCanvasOverlay.DEFAULT_VISIBILITY.trails,
          linesWhenOff, linesWhenOn, strokesWhenOn,
        }));
        """
        out = _run_vm([STATIC_DIR / "js" / "unified_canvas_overlay.js"], script)
        self.assertFalse(out["defaultTrails"])
        self.assertEqual(out["linesWhenOff"], 0)
        self.assertEqual(out["linesWhenOn"], 2)
        self.assertEqual(out["strokesWhenOn"], 1)

    def test_scrubber_overlay_renderer_synthesizes_rolling_trails(self) -> None:
        script = """
        const canvas = makeEl('scrubber-overlay-canvas');
        const ctx = canvas.getContext('2d');
        const frames = [
          { time: 1.0, tracks: [{ track_id: 5, bbox: [10, 10, 20, 20] }] },
          { time: 2.0, tracks: [{ track_id: 5, bbox: [30, 20, 20, 20] }] },
          { time: 3.0, tracks: [{ track_id: 5, bbox: [50, 30, 20, 20] }] },
        ];
        const synth = sandbox.ScrubberOverlayRenderer.synthesizeTrackTrails(frames[2], frames);
        sandbox.ScrubberOverlayRenderer.renderLayerRecord(
          ctx, frames[2], { offsetX: 0, offsetY: 0, scaleX: 1, scaleY: 1 },
          null, '', { bboxes: false, track_ids: false, dwell_timers: false, trails: true }, frames
        );
        console.log(JSON.stringify({
          trailPts: synth[0].trail,
          lineToCount: ctxCalls.filter((c) => c[0] === 'lineTo').length,
        }));
        """
        out = _run_vm([STATIC_DIR / "js" / "unified_canvas_overlay.js", STATIC_DIR / "js" / "scrubber_overlay_renderer.js"], script)
        self.assertEqual(out["trailPts"], [[20, 20], [40, 30], [60, 40]])
        self.assertEqual(out["lineToCount"], 2)

    def test_interactive_canvas_reads_trails_toggle_checkbox(self) -> None:
        script = """
        const canvas = makeEl('interactive-canvas');
        const img = makeEl('live-stream-img', { naturalWidth: 640, naturalHeight: 480 });
        const trailsCb = makeEl('overlay-toggle-trails', { checked: true });
        byId.set('overlay-toggle-trails', trailsCb);
        const tracks = [{ id: 3, bbox: [50, 50, 20, 40], trail: [[10, 10], [30, 30], [60, 70]] }];
        sandbox.InteractiveCanvas.drawOverlay(canvas.getContext('2d'), canvas, img, tracks, null, { cameraId: 'cam_01' });
        console.log(JSON.stringify({ lineToCount: ctxCalls.filter((c) => c[0] === 'lineTo').length }));
        """
        out = _run_vm([STATIC_DIR / "js" / "unified_canvas_overlay.js", STATIC_DIR / "js" / "interactive_canvas.js"], script)
        self.assertEqual(out["lineToCount"], 2)

    def test_camera_recording_decoupled_annotated_and_layers_checkboxes(self) -> None:
        partial = (TEMPLATES_DIR / "partials" / "camera_recording_bar.html").read_text(encoding="utf-8")
        self.assertIn('id="rec-layers-toggle"', partial)
        self.assertIn("Burned HUD in MP4", partial)
        self.assertIn("Record Canvas Layers", partial)
        script = """
        byId.set('camera-recording-bar', makeEl('camera-recording-bar'));
        byId.set('active-camera-select', makeEl('active-camera-select', { value: 'cam_01', options: [{ value: 'cam_01' }] }));
        const ann = makeEl('rec-annotated-toggle', { checked: false });
        const lay = makeEl('rec-layers-toggle', { checked: true });
        byId.set('rec-annotated-toggle', ann);
        byId.set('rec-layers-toggle', lay);
        await sandbox.CameraRecording.startRecording('cam_01');
        ann.checked = true; lay.checked = false;
        await sandbox.CameraRecording.startRecording('cam_01');
        sandbox.CameraRecording.stopPolling();
        const bodies = fetchCalls.filter((c) => c.url.endsWith('/record/start')).map((c) => c.body);
        console.log(JSON.stringify({ bodies }));
        """
        out = _run_vm([STATIC_DIR / "js" / "camera_recording.js"], script)
        self.assertEqual(out["bodies"][0], {"annotated": False, "record_layers": True})
        self.assertEqual(out["bodies"][1], {"annotated": True, "record_layers": False})


if __name__ == "__main__":
    unittest.main()
