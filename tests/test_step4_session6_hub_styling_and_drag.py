"""Unit and Node VM tests for Step 4 Milestone 2: Studio HUB Drag-Reposition & Styling (OBS-140)."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from pydantic import ValidationError

from dashboard.schemas import OverlayUpdateRequest
from dashboard.schemas_hubs import HubStyle, validate_hub_entry
from dashboard.services.camera_config_store import CameraConfigStore
from dashboard.services.stream_media import StreamMediaMixin
from dashboard.stream_manager import _default_overlays

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeMediaHost(StreamMediaMixin):
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.overlays = _default_overlays()
        self.draw_heatmap = False


_NODE_STYLE_AND_POPOVER_JS = r"""
const fs = require('fs');
const vm = require('vm');
function makeEl(tag, id = '') {
  const attrs = {};
  const listeners = {};
  const classes = new Set();
  const node = {
    tagName: tag.toUpperCase(), id, className: '', textContent: '', value: '', hidden: false, checked: true,
    style: {}, dataset: {}, children: [],
    classList: {
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch(ev, e = {}) { (listeners[ev] || []).forEach((fn) => fn(e)); },
    appendChild(c) { this.children.push(c); return c; },
    querySelector(sel) {
      if (sel === '.studio-hub-pills-group') return this.children.find((c) => c.className === 'studio-hub-pills-group') || null;
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes('.hub-swatch-btn')) return this._swatches || [];
      return [];
    },
  };
  let _ih = '';
  Object.defineProperty(node, 'innerHTML', {
    get: () => _ih,
    set: (v) => { _ih = String(v); if (v === '') node.children = []; },
  });
  return node;
}
const pop = makeEl('div', 'studio-custom-hub-popover');
pop.hidden = true;
const bgSwatch = makeEl('button');
bgSwatch.setAttribute('data-style-target', 'bg_color');
bgSwatch.setAttribute('data-color', '#14532d');
const txtSwatch = makeEl('button');
txtSwatch.setAttribute('data-style-target', 'text_color');
txtSwatch.setAttribute('data-color', '#facc15');
pop._swatches = [bgSwatch, txtSwatch];
const els = {
  'studio-overlay-control-bar': makeEl('div', 'studio-overlay-control-bar'),
  'studio-custom-hub-popover': pop,
  'studio-custom-hub-id': makeEl('input', 'studio-custom-hub-id'),
  'studio-custom-hub-label': makeEl('input', 'studio-custom-hub-label'),
  'studio-custom-hub-type': makeEl('select', 'studio-custom-hub-type'),
  'studio-custom-hub-visible': makeEl('input', 'studio-custom-hub-visible'),
  'studio-custom-hub-bg-color': makeEl('input', 'studio-custom-hub-bg-color'),
  'studio-custom-hub-bg-opacity': makeEl('input', 'studio-custom-hub-bg-opacity'),
  'studio-custom-hub-bg-opacity-val': makeEl('span', 'studio-custom-hub-bg-opacity-val'),
  'studio-custom-hub-text-color': makeEl('input', 'studio-custom-hub-text-color'),
  'btn-studio-custom-hub-save': makeEl('button', 'btn-studio-custom-hub-save'),
  'btn-studio-custom-hub-delete': makeEl('button', 'btn-studio-custom-hub-delete'),
  'btn-studio-custom-hub-cancel': makeEl('button', 'btn-studio-custom-hub-cancel'),
  'studio-camera-select': Object.assign(makeEl('select', 'studio-camera-select'), { value: 'cam_1' }),
};
const fetched = [];
const sandbox = {
  console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, JSON, setTimeout, fetched,
  fetch: async (url, opts) => { fetched.push({ url, body: JSON.parse(opts.body) }); return { ok: true, json: async () => ({}) }; },
  document: { readyState: 'complete', getElementById: (id) => els[id] || null, createElement: (t) => makeEl(t), addEventListener: () => {} },
  window: null,
};
sandbox.window = sandbox;
sandbox.localStorage = { _d: {}, getItem(k) { return this._d[k] || null; }, setItem(k, v) { this._d[k] = String(v); } };
const ctx = vm.createContext(sandbox);
[
  'dashboard/static/js/hub_style_helper.js',
  'dashboard/static/js/canvas_hud_overlay.js',
  'dashboard/static/js/hud_hub_manager.js',
  'dashboard/static/js/studio_canvas.js',
].forEach((p) => vm.runInContext(fs.readFileSync(p, 'utf8'), ctx));
vm.runInContext(`(async () => {
  window.HudHubManager.renderStudioHubPills('cam_1');
  const group = document.getElementById('studio-overlay-control-bar').querySelector('.studio-hub-pills-group');
  const editIds = group.children.map((c) => c.getAttribute('data-hub-edit-id')).filter(Boolean);
  window.HudHubManager.openCustomHubPopover('cam_1', 'canvas_hub');
  const builtinDelHidden = document.getElementById('btn-studio-custom-hub-delete').hidden;
  document.getElementById('studio-custom-hub-bg-color').value = '#14532d';
  document.getElementById('studio-custom-hub-bg-opacity').value = '0.55';
  document.getElementById('studio-custom-hub-text-color').value = '#facc15';
  document.getElementById('btn-studio-custom-hub-save').dispatch('click');
  await new Promise((r) => setTimeout(r, 15));
  const styled = window.HudHubManager.getHub('cam_1', 'canvas_hub');
  const fills = [];
  const fakeCtx = {
    _fill: '',
    set fillStyle(v) { this._fill = v; fills.push(v); },
    get fillStyle() { return this._fill; },
    save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {}, fillText() {}, setLineDash() {},
  };
  window.CanvasHudOverlay.drawCanvasHud(fakeCtx, { cameraId: 'cam_1', cameraName: 'Cam 1', clearWidth: 640, clearHeight: 480, tracks: [] });
  globalThis.__out = { editIds, builtinDelHidden, style: styled.style, fills, fetchCount: fetched.length };
})()`, ctx);
setTimeout(() => console.log(JSON.stringify(sandbox.__out)), 40);
"""

_NODE_STUDIO_DRAG_JS = r"""
const fs = require('fs');
const vm = require('vm');
const canvasListeners = {};
const winListeners = {};
const canvas = {
  width: 640, height: 480, style: {},
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }),
  setPointerCapture: () => {}, releasePointerCapture: () => {},
  addEventListener: (ev, fn) => { (canvasListeners[ev] = canvasListeners[ev] || []).push(fn); },
};
const fetched = [];
const counters = { shapeDownCalls: 0, drawCount: 0 };
const sandbox = {
  console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, JSON, setTimeout,
  canvas, canvasListeners, fetched, counters,
  fetch: async (url, opts) => { fetched.push({ url, body: JSON.parse(opts.body) }); return { ok: true, json: async () => ({}) }; },
  document: { readyState: 'complete', getElementById: () => null, createElement: () => ({ style: {}, dataset: {} }), addEventListener: () => {} },
  addEventListener: (ev, fn) => { (winListeners[ev] = winListeners[ev] || []).push(fn); },
  Studio: { drawOverlay: () => { counters.drawCount += 1; } },
  window: null,
};
sandbox.window = sandbox;
sandbox.localStorage = { _d: {}, getItem(k) { return this._d[k] || null; }, setItem(k, v) { this._d[k] = String(v); } };
const ctx = vm.createContext(sandbox);
[
  'dashboard/static/js/hub_style_helper.js',
  'dashboard/static/js/canvas_hud_overlay.js',
  'dashboard/static/js/hud_hub_manager.js',
  'dashboard/static/js/studio_hub_drag.js',
  'dashboard/static/js/studio_canvas.js',
].forEach((p) => vm.runInContext(fs.readFileSync(p, 'utf8'), ctx));
vm.runInContext(`(async () => {
  window.HudHubManager.setHubs('cam_1', {
    canvas_hub: { x: 0.05, y: 0.05, style: { bg_color: '#1e1b4b', bg_opacity: 0.7, text_color: '#38bdf8' } },
  }, { syncDom: false, refreshPills: false, emit: false });
  const fakeCtx = { save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {}, fillText() {}, setLineDash() {} };
  window.StudioCanvas.drawOverlay(fakeCtx, canvas, 'idle', [], null, { activeCamera: 'cam_1', overlayVisibility: { hud: true } });
  window.StudioCanvas.setupListeners(canvas, { onMouseDown: () => { counters.shapeDownCalls += 1; } });
  canvasListeners.pointerdown.forEach((fn) => fn({ clientX: 50, clientY: 36, pointerId: 1 }));
  const draggingDuring = window.StudioHubDrag.isDragging();
  canvasListeners.pointermove.forEach((fn) => fn({ clientX: 320, clientY: 240, pointerId: 1 }));
  canvasListeners.pointerup.forEach((fn) => fn({ clientX: 320, clientY: 240, pointerId: 1, currentTarget: canvas }));
  await new Promise((r) => setTimeout(r, 15));
  const after = window.HudHubManager.getHub('cam_1', 'canvas_hub');
  globalThis.__out = {
    draggingDuring,
    draggingAfter: window.StudioHubDrag.isDragging(),
    shapeDownCalls: counters.shapeDownCalls,
    drawCount: counters.drawCount,
    x: after.x,
    y: after.y,
    style: after.style,
    fetchedCount: fetched.length,
  };
})()`, ctx);
setTimeout(() => console.log(JSON.stringify(sandbox.__out)), 40);
"""


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestHubStylingAndStudioDrag(unittest.TestCase):
    """Tests for HubStyle validation, CameraConfigStore persistence, and Studio canvas drag."""

    def test_hub_style_validation_and_rejection(self) -> None:
        valid = HubStyle(bg_color="#1E293B", bg_opacity=0.65, text_color="#F8FAFC")
        self.assertEqual(valid.bg_color, "#1e293b")
        self.assertEqual(valid.text_color, "#f8fafc")
        self.assertEqual(valid.bg_opacity, 0.65)
        with self.assertRaises(ValidationError):
            HubStyle(bg_color="red")
        with self.assertRaises(ValidationError):
            HubStyle(bg_opacity=1.5)
        req = OverlayUpdateRequest.model_validate(
            {"hubs": {"canvas_hub": {"style": {"bg_color": "#082f49", "bg_opacity": 0.5}}}}
        )
        assert req.hubs is not None and req.hubs["canvas_hub"] is not None and req.hubs["canvas_hub"].style is not None
        self.assertEqual(req.hubs["canvas_hub"].style.bg_color, "#082f49")

    def test_style_preserved_across_position_update_and_config_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "cameras.json")
            store = CameraConfigStore(config_file=cfg_path)
            store.build_and_store_entry("cam_1", "Gate", "synthetic", cam_type="synthetic")
            host = _FakeMediaHost()
            host.set_overlays({
                "hubs": {
                    "canvas_hub": {"x": 0.12, "y": 0.18, "style": {"bg_color": "#14532d", "bg_opacity": 0.6, "text_color": "#facc15"}},
                    "custom_gate": {"label": "Gate A", "display_type": "title", "x": 0.3, "y": 0.4, "style": {"bg_color": "#450a0a", "bg_opacity": 0.75, "text_color": "#f8fafc"}},
                },
            })
            updated = host.set_overlays({"hubs": {"canvas_hub": {"x": 0.44, "y": 0.52}}})
            self.assertEqual(updated["hubs"]["canvas_hub"]["style"]["bg_color"], "#14532d")
            store.update_entry("cam_1", overlays=updated)
            store.save_cameras()

            reloaded_store = CameraConfigStore(config_file=cfg_path)
            configs, _ = reloaded_store.load_cameras()
            restored_host = _FakeMediaHost()
            restored = restored_host.set_overlays(configs["cam_1"]["overlays"])
            self.assertEqual(restored["hubs"]["canvas_hub"]["style"]["bg_color"], "#14532d")
            self.assertEqual(restored["hubs"]["canvas_hub"]["style"]["text_color"], "#facc15")
            self.assertEqual(restored["hubs"]["custom_gate"]["style"]["bg_opacity"], 0.75)

    def test_validate_hub_entry_merges_partial_style(self) -> None:
        existing = validate_hub_entry("canvas_hub", {"style": {"bg_color": "#1e1b4b", "bg_opacity": 0.7, "text_color": "#38bdf8"}})
        merged = validate_hub_entry("canvas_hub", {"style": {"bg_opacity": 0.4}}, existing=existing)
        self.assertEqual(merged["style"], {"bg_color": "#1e1b4b", "bg_opacity": 0.4, "text_color": "#38bdf8"})

    def test_studio_popover_edits_builtin_hub_style_and_renders_rgba(self) -> None:
        out = _run_node(_NODE_STYLE_AND_POPOVER_JS)
        self.assertIn("canvas_hub", out["editIds"])
        self.assertIn("bev_hub", out["editIds"])
        self.assertIn("preview_hub", out["editIds"])
        self.assertTrue(out["builtinDelHidden"])
        self.assertEqual(out["style"], {"bg_color": "#14532d", "bg_opacity": 0.55, "text_color": "#facc15"})
        self.assertIn("rgba(20, 83, 45, 0.55)", out["fills"])
        self.assertIn("#facc15", out["fills"])
        self.assertGreaterEqual(out["fetchCount"], 1)

    def test_studio_canvas_direct_hub_drag_repositions_and_preserves_style(self) -> None:
        out = _run_node(_NODE_STUDIO_DRAG_JS)
        self.assertTrue(out["draggingDuring"])
        self.assertFalse(out["draggingAfter"])
        self.assertEqual(out["shapeDownCalls"], 0)
        self.assertGreaterEqual(out["drawCount"], 2)
        self.assertGreater(out["x"], 0.3)
        self.assertGreater(out["y"], 0.3)
        self.assertEqual(out["style"]["bg_color"], "#1e1b4b")
        self.assertEqual(out["fetchedCount"], 1)


if __name__ == "__main__":
    unittest.main()
