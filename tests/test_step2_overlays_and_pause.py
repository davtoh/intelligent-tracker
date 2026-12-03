"""Step 2 Milestone 1 tests: freeze-frame pause, burned-mode layer parity, De-clutter, and Canvas HUD."""

import json
import subprocess
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.dependencies import get_camera_pool, get_stream_manager
from dashboard.routers.cameras import router as cameras_router
from dashboard.services.stream_media import StreamMediaMixin
from dashboard.stream_manager import _default_overlays

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "dashboard" / "static"


_NODE_VM_PRELUDE = """
const vm = require('vm');
const byId = new Map();
const storage = new Map();
function makeEl(id, tag = 'div') {
  const listeners = {}, attrs = {}, children = [];
  const el = {
    id, tagName: tag.toUpperCase(), style: {}, dataset: {}, hidden: false,
    className: '', textContent: '', value: '', checked: false, src: '',
    naturalWidth: 640, naturalHeight: 480, clientWidth: 640, clientHeight: 480,
    width: 640, height: 480, children, parentElement: null,
    classList: {
      _set: new Set(), add(c) { this._set.add(c); }, remove(c) { this._set.delete(c); },
      toggle(c, force) { const on = force === undefined ? !this._set.has(c) : Boolean(force); on ? this._set.add(c) : this._set.delete(c); return on; },
      contains(c) { return this._set.has(c); },
    },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault() {} })); },
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k] ?? null; },
    appendChild(child) { child.parentElement = el; children.push(child); return child; },
    querySelector(sel) { return sel.startsWith('.') ? (children.find((c) => String(c.className).includes(sel.slice(1))) || null) : null; },
    querySelectorAll(sel) { return sel === '[data-burned-only="true"]' ? children.filter((c) => c.dataset?.burnedOnly === 'true') : []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: el.clientWidth, height: el.clientHeight }; },
    getContext() { return null; },
  };
  return el;
}
const document = {
  getElementById: (id) => byId.get(id) || null,
  createElement: (tag) => makeEl('', tag),
  querySelector: () => null,
  querySelectorAll: (sel) => sel === '[data-burned-only="true"]' ? [...byId.values()].filter((e) => e.dataset?.burnedOnly === 'true') : [],
  addEventListener: () => {},
};
const sandbox = {
  console, setTimeout, clearTimeout, URLSearchParams, Map, Set, Array, Object, Number, Boolean, String, Math, JSON, Date, Promise, Event: function Event(t) { this.type = t; },
  document, makeEl, byId, dispatchEvent: () => {},
  localStorage: { getItem: (k) => storage.has(k) ? storage.get(k) : null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
};
sandbox.window = sandbox;
const ctx = vm.createContext(sandbox);
"""


def _run_node_vm(script_paths: list[Path], body_js: str) -> dict:
    """Execute browser JS modules inside an isolated Node.js vm context."""
    sources = ", ".join(json.dumps(p.read_text(encoding="utf-8")) for p in script_paths)
    harness = (
        f"{_NODE_VM_PRELUDE}\n"
        f"for (const src of [{sources}]) vm.runInContext(src, ctx);\n"
        f"(async () => {{ console.log(JSON.stringify(await vm.runInContext(`(async () => {{ {body_js} }})()`, ctx))); }})"
        "().catch((err) => { console.error(err); process.exit(1); });\n"
    )
    proc = subprocess.run(["node"], input=harness, capture_output=True, text=True, encoding="utf-8", timeout=20, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class _FakeOverlayManager(StreamMediaMixin):
    """Minimal StreamMediaMixin host for FastAPI overlay schema tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.overlays = _default_overlays()
        self.draw_heatmap = False


class TestStep2OverlaysAndPause(unittest.TestCase):
    """Unit and contract tests for Milestone 1 of Step 2."""

    def test_freeze_frame_pause_and_resume_with_fallback(self) -> None:
        body = """
        const wrapper = makeEl('video-wrapper');
        const img = makeEl('live-stream-img', 'img');
        img.src = '/stream/cam_1?annotated=false';
        wrapper.appendChild(img);
        byId.set('video-wrapper', wrapper);
        byId.set('live-stream-img', img);
        byId.set('btn-stream-pause-play', makeEl('btn-stream-pause-play'));
        byId.set('btn-stream-reconnect', makeEl('btn-stream-reconnect'));
        byId.set('tab-live', makeEl('tab-live'));
        byId.get('tab-live').classList.add('active');
        let failMode = false;
        window.fetch = async (url) => {
          if (failMode) return { ok: false, status: 503 };
          return { ok: true, json: async () => ({ camera_id: 'cam_1', width: 640, height: 480, image_base64: 'data:image/jpeg;base64,FROZEN' }) };
        };
        window.LivePlayer.bindHudButtons(img, () => 'cam_1');
        byId.get('btn-stream-pause-play').click();
        await new Promise((r) => setTimeout(r, 10));
        const frozenSrc = img.src;
        const badge = wrapper.querySelector('.live-frozen-badge');
        const badgeVisible = Boolean(badge && !badge.hidden && badge.style.pointerEvents === 'none');
        const pausedFlag = window.LivePlayer.isStreamPaused();
        byId.get('btn-stream-pause-play').click();
        const resumedSrc = img.src;
        const badgeHiddenAfterResume = Boolean(badge && badge.hidden);
        failMode = true;
        byId.get('btn-stream-pause-play').click();
        await new Promise((r) => setTimeout(r, 10));
        const fallbackSrc = img.src;
        return { frozenSrc, badgeVisible, pausedFlag, resumedSrc, badgeHiddenAfterResume, fallbackSrc };
        """
        res = _run_node_vm([STATIC_DIR / "js" / "live_pause_controller.js", STATIC_DIR / "js" / "live_player.js"], body)
        self.assertEqual(res["frozenSrc"], "data:image/jpeg;base64,FROZEN")
        self.assertTrue(res["badgeVisible"])
        self.assertTrue(res["pausedFlag"])
        self.assertIn("/stream/cam_1?annotated=false", res["resumedSrc"])
        self.assertTrue(res["badgeHiddenAfterResume"])
        self.assertIn("data:image/svg+xml", res["fallbackSrc"])

    def test_paused_canvas_freezes_tracks_and_burned_mode_hides_all_layers(self) -> None:
        body = """
        const img = makeEl('live-stream-img', 'img');
        const canvas = makeEl('interactive-canvas', 'canvas');
        const pip = makeEl('live-bev-pip-canvas', 'canvas');
        byId.set('live-stream-img', img); byId.set('interactive-canvas', canvas); byId.set('live-bev-pip-canvas', pip);
        let paused = false;
        let burned = false;
        window.LivePlayer = { isStreamPaused: () => paused, isPaused: () => paused, isBurnedAnnotationMode: () => burned };
        window.App = { getActiveCameraId: () => 'cam_1' };
        const rendered = [];
        window.UnifiedCanvasOverlay = {
          DEFAULT_VISIBILITY: { bboxes: true, track_ids: true, dwell_timers: true, velocity: false, zones: true, tripwires: true, heatmap: false, hud_bar: true, clutter: false },
          resolveScaleFactors: () => ({ scaleX: 1, scaleY: 1 }),
          renderScene: (_ctx, scene) => rendered.push({ tracks: scene.tracks, vis: scene.visibility }),
        };
        const ctx = { clearRect: () => {} };
        window.InteractiveCanvas.drawOverlay(ctx, canvas, img, [{ id: 1, bbox: [10, 10, 40, 60] }], null, {});
        paused = true;
        window.InteractiveCanvas.drawOverlay(ctx, canvas, img, [{ id: 2, bbox: [200, 200, 40, 60] }], null, {});
        burned = true;
        window.InteractiveCanvas.drawOverlay(ctx, canvas, img, [{ id: 2, bbox: [200, 200, 40, 60] }], null, {});
        window.StudioOverlays.init(() => ({ activeCamera: 'cam_1', overlays: { bev_minimap: true }, zones: [], homography: null }));
        window.StudioOverlays.syncLiveBevPip(true);
        return {
          frozenTrackId: rendered[1].tracks[0].id,
          burnedVis: rendered[2].vis,
          pipHidden: pip.hidden,
        };
        """
        res = _run_node_vm([STATIC_DIR / "js" / "interactive_canvas.js", STATIC_DIR / "js" / "studio_overlays.js"], body)
        self.assertEqual(res["frozenTrackId"], 1)
        self.assertTrue(all(v is False for v in res["burnedVis"].values()))
        self.assertTrue(res["pipHidden"])

    def test_overlay_control_bar_hides_burned_only_heatmap_in_canvas_mode(self) -> None:
        body = """
        const bar = makeEl('live-overlay-control-bar');
        const heatmapChip = makeEl('chip-heatmap', 'label');
        heatmapChip.dataset.burnedOnly = 'true';
        bar.appendChild(heatmapChip);
        byId.set('live-overlay-control-bar', bar);
        byId.set('chip-heatmap', heatmapChip);
        window.LivePlayer = { isBurnedAnnotationMode: () => false };
        window.OverlayControlBar.renderLiveBar(bar, { values: {} });
        const hasBurnedAttr = bar.innerHTML.includes('data-burned-only="true"');
        const hiddenInCanvas = heatmapChip.hidden && heatmapChip.style.display === 'none';
        window.OverlayControlBar.syncAnnotationMode(true, bar);
        const visibleInBurned = !heatmapChip.hidden && heatmapChip.style.display === '';
        return { hasBurnedAttr, hiddenInCanvas, visibleInBurned };
        """
        res = _run_node_vm([STATIC_DIR / "js" / "overlay_control_bar.js"], body)
        self.assertTrue(res["hasBurnedAttr"])
        self.assertTrue(res["hiddenInCanvas"])
        self.assertTrue(res["visibleInBurned"])

    def test_declutter_separates_labels_and_canvas_hud_renders(self) -> None:
        body = """
        const tracks = [{ id: 1, label: 'person', bbox: [100, 100, 50, 80] }, { id: 2, label: 'person', bbox: [102, 100, 50, 80] }, { id: 3, label: 'person', bbox: [104, 100, 50, 80] }];
        const layout = window.CanvasHudOverlay.resolveDeclutteredLabels(
          tracks, { offsetX: 0, offsetY: 0, scaleX: 1, scaleY: 1, renderW: 640, renderH: 480 },
          { visibility: { track_ids: true, dwell_timers: false }, declutter: true }
        );
        const rects = [0, 1, 2].map((i) => layout.get(i));
        let overlaps = 0;
        for (let i = 0; i < rects.length; i++) for (let j = i + 1; j < rects.length; j++) {
          const a = rects[i], b = rects[j];
          if (!(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y)) overlaps++;
        }
        const texts = [];
        const ctx = { save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {}, measureText: (t) => ({ width: t.length * 6 }), fillText: (t, x, y) => texts.push({ t, x, y }) };
        window.LivePlayer = { isBurnedAnnotationMode: () => false };
        window.UnifiedCanvasOverlay.renderScene(ctx, {
          clear: false, clearWidth: 640, clearHeight: 480,
          transform: { offsetX: 0, offsetY: 0, scaleX: 1, scaleY: 1, renderW: 640, renderH: 480 },
          visibility: { bboxes: true, track_ids: true, dwell_timers: false, hud_bar: true, clutter: true },
          tracks, cameraId: 'cam_1', hudPosition: { x: 0.7, y: 0.8, anchor: 'bottom-right' }, telemetry: { fps: 24.5 },
        });
        const hudText = texts.find((item) => item.t.includes('cam_1'));
        return { overlaps, hudRendered: Boolean(hudText), hudX: hudText?.x || 0, hudY: hudText?.y || 0 };
        """
        res = _run_node_vm([STATIC_DIR / "js" / "canvas_hud_overlay.js", STATIC_DIR / "js" / "unified_canvas_overlay.js"], body)
        self.assertEqual(res["overlaps"], 0)
        self.assertTrue(res["hudRendered"])
        self.assertGreater(res["hudX"], 350)
        self.assertGreater(res["hudY"], 300)

    def test_studio_hud_tool_drag_and_save_persists_position(self) -> None:
        body = """
        const canvas = makeEl('studio-drawing-canvas', 'canvas');
        canvas.width = 640; canvas.height = 480;
        let posted = null;
        window.fetch = async (url, opts) => {
          posted = { url, body: JSON.parse(opts.body) };
          return { ok: true, json: async () => ({ status: 'success' }) };
        };
        window.StudioHudTool.onMouseDown({ x: 635, y: 10 }, canvas);
        const saved = await window.StudioHudTool.onMouseUp({ x: 635, y: 10 }, canvas, 'cam_1');
        const stored = window.CanvasHudOverlay.getHudPosition('cam_1');
        return { posted, saved, stored };
        """
        res = _run_node_vm([STATIC_DIR / "js" / "canvas_hud_overlay.js", STATIC_DIR / "js" / "studio_hud_tool.js"], body)
        self.assertEqual(res["posted"]["url"], "/api/cameras/cam_1/overlays")
        self.assertEqual(res["posted"]["body"]["hud_position"]["anchor"], "top-right")
        self.assertEqual(res["stored"]["x"], res["saved"]["x"])
        self.assertLessEqual(res["stored"]["x"], 1.0)

    def test_backend_overlays_hud_position_validation_and_persistence(self) -> None:
        app = FastAPI()
        app.include_router(cameras_router)
        fake_mgr = _FakeOverlayManager()
        fake_pool = MagicMock()
        fake_pool.get_stream.return_value = fake_mgr
        app.dependency_overrides[get_camera_pool] = lambda: fake_pool
        app.dependency_overrides[get_stream_manager] = lambda: fake_mgr
        client = TestClient(app)

        get_resp = client.get("/api/cameras/cam_1/overlays")
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn("hud_position", get_resp.json())

        post_resp = client.post(
            "/api/cameras/cam_1/overlays",
            json={"hud_position": {"x": 0.75, "y": 0.25, "anchor": "top-right"}},
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(post_resp.json()["overlays"]["hud_position"], {"x": 0.75, "y": 0.25, "anchor": "top-right"})

        bad_resp = client.post("/api/cameras/cam_1/overlays", json={"hud_position": {"x": 1.5, "y": 0.2}})
        self.assertEqual(bad_resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()
