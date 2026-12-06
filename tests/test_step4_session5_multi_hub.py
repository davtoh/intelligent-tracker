"""Unit and Node VM contract tests for Step 4 Milestone 1 Multi-HUB Overlays & Draggable #live HUDs."""

import json
import subprocess
import threading
import unittest
from pathlib import Path
from pydantic import ValidationError

from dashboard.schemas import OverlayUpdateRequest
from dashboard.services.stream_media import StreamMediaMixin
from dashboard.stream_manager import _default_overlays

REPO_ROOT = Path(__file__).resolve().parents[1]

_STUDIO_PILLS_JS = r"""
const fs = require('fs');
const vm = require('vm');
function makeEl(tag, id = '') {
  const attrs = {};
  const listeners = {};
  const node = {
    tagName: tag.toUpperCase(), id, className: '', textContent: '', value: '', hidden: false, checked: true,
    style: {}, dataset: {}, children: [],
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
      const out = [];
      const walk = (n) => {
        if (sel === '.overlay-feature-pill' && String(n.className).includes('overlay-feature-pill')) out.push(n);
        (n.children || []).forEach(walk);
      };
      walk(this);
      return out;
    },
  };
  let _ih = '';
  Object.defineProperty(node, 'innerHTML', {
    get: () => _ih,
    set: (v) => { _ih = String(v); if (v === '') node.children = []; },
  });
  return node;
}
const bar = makeEl('div', 'studio-overlay-control-bar');
const bevPip = makeEl('canvas', 'live-bev-pip-canvas');
const els = { 'studio-overlay-control-bar': bar, 'live-bev-pip-canvas': bevPip };
const fetched = [];
const sandbox = {
  console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, JSON,
  __fetched: fetched,
  fetch: async (url, opts) => { fetched.push({ url, body: JSON.parse(opts.body) }); return { ok: true, json: async () => ({}) }; },
  document: {
    readyState: 'complete',
    getElementById: (id) => els[id] || null,
    createElement: (tag) => makeEl(tag),
    addEventListener: () => {},
  },
  window: null,
};
sandbox.window = sandbox;
sandbox.localStorage = { _d: {}, getItem(k) { return this._d[k] || null; }, setItem(k, v) { this._d[k] = String(v); } };
const ctx = vm.createContext(sandbox);
['dashboard/static/js/overlay_control_bar.js', 'dashboard/static/js/canvas_hud_overlay.js',
 'dashboard/static/js/hud_hub_manager.js', 'dashboard/static/js/unified_canvas_overlay.js'].forEach((p) => {
  vm.runInContext(fs.readFileSync(p, 'utf8'), ctx);
});
vm.runInContext(`(async () => {
  const studioBar = document.getElementById('studio-overlay-control-bar');
  window.OverlayControlBar.renderScrubberBar(studioBar, { descriptors: [], showFeaturePills: true, variant: 'studio' });
  await window.HudHubManager.upsertCustomHub('cam_1', { id: 'custom_gate', label: 'Gate A', display_type: 'title', x: 0.2, y: 0.3, visible: true });
  const group = studioBar.querySelector('.studio-hub-pills-group');
  const hubIds = group.children.map((c) => c.getAttribute('data-hub-id')).filter(Boolean);
  const drawCalls = [];
  const fakeCtx = {
    save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {},
    measureText: (t) => ({ width: t.length * 6 }),
    fillText(txt) { drawCalls.push(txt); },
  };
  await window.HudHubManager.setHubVisibility('cam_1', 'canvas_hub', false);
  window.UnifiedCanvasOverlay.renderScene(fakeCtx, { clearWidth: 640, clearHeight: 480, cameraId: 'cam_1', cameraName: 'Cam 1', tracks: [] });
  globalThis.__out = {
    hasStudioFeatureToggles: studioBar.innerHTML.includes('data-feature-key="zones"'),
    hubIds,
    drawCalls,
    fetchCount: __fetched.length,
  };
})()`, ctx);
setTimeout(() => console.log(JSON.stringify(sandbox.__out)), 20);
"""

_LIVE_REPOSITION_JS = r"""
const fs = require('fs');
const vm = require('vm');
function makeEl(tag, id = '') {
  const attrs = {};
  const listeners = {};
  const classes = new Set();
  const node = {
    tagName: tag.toUpperCase(), id, className: '', textContent: '', value: '', hidden: false,
    style: {}, dataset: {}, children: [],
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 500 }),
    setPointerCapture: () => {},
    releasePointerCapture: () => {},
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    removeEventListener() {},
    dispatch(ev, e = {}) { (listeners[ev] || []).forEach((fn) => fn(e)); },
    appendChild(c) { this.children.push(c); return c; },
    getContext: () => ({ clearRect() {}, save() {}, restore() {}, fillRect() {}, strokeRect() {}, setLineDash() {} }),
  };
  let _ih = '';
  Object.defineProperty(node, 'innerHTML', { get: () => _ih, set: (v) => { _ih = String(v); if (v === '') node.children = []; } });
  return node;
}
const btn = makeEl('button', 'btn-live-reposition-huds');
const layer = makeEl('div', 'live-hud-reposition-layer');
layer.hidden = true;
const tip = makeEl('div', 'track-tooltip');
tip.style.display = 'block';
const canvas = makeEl('canvas', 'interactive-canvas');
const media = makeEl('img', 'live-stream-img');
const camSel = makeEl('select', 'active-camera-select');
camSel.value = 'cam_live';
const els = {
  'btn-live-reposition-huds': btn, 'live-hud-reposition-layer': layer,
  'track-tooltip': tip, 'interactive-canvas': canvas, 'live-stream-img': media,
  'active-camera-select': camSel,
};
const events = [];
const sandbox = {
  console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, JSON, WeakMap,
  __events: events,
  __roiFired: 0,
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  dispatchEvent: (ev) => events.push(ev.type),
  addEventListener: () => {},
  document: { readyState: 'complete', getElementById: (id) => els[id] || null, createElement: (t) => makeEl(t), addEventListener: () => {} },
  window: null,
};
sandbox.window = sandbox;
sandbox.localStorage = { _d: {}, getItem(k) { return this._d[k] || null; }, setItem(k, v) { this._d[k] = String(v); } };
const ctx = vm.createContext(sandbox);
['dashboard/static/js/canvas_hud_overlay.js', 'dashboard/static/js/studio_hud_tool.js',
 'dashboard/static/js/hud_hub_manager.js', 'dashboard/static/js/live_hud_reposition.js',
 'dashboard/static/js/roi_draw_tagger.js'].forEach((p) => {
  vm.runInContext(fs.readFileSync(p, 'utf8'), ctx);
});
vm.runInContext(`(async () => {
  window.RoiDrawTagger.attach({
    canvas: document.getElementById('interactive-canvas'),
    mediaEl: document.getElementById('live-stream-img'),
    onRoiDrawn: () => { __roiFired += 1; },
    onTrackClick: () => { __roiFired += 1; },
  });
  window.LiveHudReposition.setActive(true);
  const c = document.getElementById('interactive-canvas');
  c.dispatch('pointerdown', { button: 0, pointerId: 1, clientX: 50, clientY: 50 });
  c.dispatch('pointermove', { pointerId: 1, clientX: 250, clientY: 200 });
  c.dispatch('pointerup', { pointerId: 1, clientX: 250, clientY: 200 });

  const handle = document.getElementById('live-hud-reposition-layer').children.find((n) => n.getAttribute('data-hub-id') === 'canvas_hub');
  handle.dispatch('pointerdown', { button: 0, pointerId: 2, clientX: 20, clientY: 10 });
  handle.dispatch('pointermove', { pointerId: 2, clientX: 500, clientY: 250 });
  await handle.dispatch('pointerup', { pointerId: 2, clientX: 500, clientY: 250 });

  globalThis.__out = {
    roiFired: __roiFired,
    tooltipDisplay: document.getElementById('track-tooltip').style.display,
    layerHidden: document.getElementById('live-hud-reposition-layer').hidden,
    studioHudPos: window.CanvasHudOverlay.getHudPosition('cam_live'),
    dispatchedEvents: __events,
  };
})()`, ctx);
setTimeout(() => console.log(JSON.stringify(sandbox.__out)), 20);
"""


class _DummyMediaHost(StreamMediaMixin):
    """Minimal isolated host for exercising StreamMediaMixin.set_overlays/get_overlays."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.overlays = _default_overlays()
        self.draw_heatmap = False


def _run_node(script: str) -> dict:
    """Execute a Node.js VM script and return parsed JSON stdout."""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestMultiHubBackendContracts(unittest.TestCase):
    """Backend schema and StreamMediaMixin bidirectional sync tests."""

    def test_hud_position_and_canvas_hub_bidirectional_sync(self) -> None:
        host = _DummyMediaHost()
        snap1 = host.set_overlays({"hud_position": {"x": 0.4, "y": 0.25, "anchor": "custom"}})
        self.assertAlmostEqual(snap1["hubs"]["canvas_hub"]["x"], 0.4)
        self.assertAlmostEqual(snap1["hubs"]["canvas_hub"]["y"], 0.25)

        snap2 = host.set_overlays({"hubs": {"canvas_hub": {"x": 0.85, "y": 0.1, "anchor": "top-right", "visible": False}}})
        self.assertAlmostEqual(snap2["hud_position"]["x"], 0.85)
        self.assertAlmostEqual(snap2["hud_position"]["y"], 0.1)
        self.assertEqual(snap2["hud_position"]["anchor"], "top-right")
        self.assertFalse(snap2["hubs"]["canvas_hub"]["visible"])

        snap2["hubs"]["canvas_hub"]["x"] = 0.0
        fresh = host.get_overlays()
        self.assertAlmostEqual(fresh["hubs"]["canvas_hub"]["x"], 0.85)

    def test_custom_hub_crud_and_validation(self) -> None:
        host = _DummyMediaHost()
        req = OverlayUpdateRequest.model_validate({
            "hubs": {
                "custom_gate": {"label": "Gate A", "display_type": "title", "x": 0.3, "y": 0.15, "visible": True},
            }
        })
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        out = host.set_overlays(updates)
        self.assertIn("custom_gate", out["hubs"])
        self.assertEqual(out["hubs"]["custom_gate"]["label"], "Gate A")
        self.assertEqual(out["hubs"]["custom_gate"]["display_type"], "title")

        out_del = host.set_overlays({"hubs": {"custom_gate": None, "canvas_hub": None}})
        self.assertNotIn("custom_gate", out_del["hubs"])
        self.assertIn("canvas_hub", out_del["hubs"])

        with self.assertRaises(ValidationError):
            OverlayUpdateRequest.model_validate({"hubs": {"custom_bad": {"x": 1.5, "y": 0.2}}})
        with self.assertRaises(ValidationError):
            OverlayUpdateRequest.model_validate({"hubs": {"custom_bad": {"display_type": "banner", "x": 0.2, "y": 0.2}}})


class TestMultiHubFrontendVMContracts(unittest.TestCase):
    """Node VM tests for HudHubManager, Studio pills, canvas rendering, and #live drag mode."""

    def test_studio_hub_pills_and_canvas_gating(self) -> None:
        out = _run_node(_STUDIO_PILLS_JS)
        self.assertTrue(out["hasStudioFeatureToggles"])
        self.assertIn("canvas_hub", out["hubIds"])
        self.assertIn("bev_hub", out["hubIds"])
        self.assertIn("preview_hub", out["hubIds"])
        self.assertIn("custom_gate", out["hubIds"])
        self.assertIn("Gate A", out["drawCalls"])
        self.assertFalse(any("Cam 1" in txt for txt in out["drawCalls"]))
        self.assertGreaterEqual(out["fetchCount"], 2)

    def test_live_reposition_drag_blocks_roi_tagger_and_syncs_studio(self) -> None:
        out = _run_node(_LIVE_REPOSITION_JS)
        self.assertEqual(out["roiFired"], 0)
        self.assertEqual(out["tooltipDisplay"], "none")
        self.assertFalse(out["layerHidden"])
        self.assertAlmostEqual(out["studioHudPos"]["x"], 0.5)
        self.assertAlmostEqual(out["studioHudPos"]["y"], 0.5)
        self.assertIn("hud-hubs-changed", out["dispatchedEvents"])


class TestMultiHubCssAndBudgets(unittest.TestCase):
    """Static CSS [hidden]/!important checks and strict file line budgets."""

    def test_hud_hubs_css_hidden_pairs_and_zero_important(self) -> None:
        css = (REPO_ROOT / "dashboard/static/css/hud_hubs.css").read_text(encoding="utf-8")
        self.assertNotIn("!important", css)
        self.assertIn("#live-hud-reposition-layer[hidden]", css)
        self.assertIn("#studio-custom-hub-popover[hidden]", css)

    def test_enforced_file_line_budgets(self) -> None:
        budgets = {
            "dashboard/schemas.py": 345,
            "dashboard/static/studio.js": 350,
            "dashboard/static/js/studio_shape_editor.js": 300,
            "dashboard/static/partials/tabs/live.html": 219,
            "dashboard/static/js/interactive_canvas.js": 239,
        }
        for rel_path, max_lines in budgets.items():
            line_count = len((REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(line_count, max_lines, f"{rel_path} has {line_count} lines (max {max_lines})")


if __name__ == "__main__":
    unittest.main()
