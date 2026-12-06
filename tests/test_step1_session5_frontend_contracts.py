"""Session 5 Step 1 Milestone 3: Frontend DVR [hidden], getPairedH264, retry & UX contracts."""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "dashboard" / "static"
JS_DIR = STATIC_DIR / "js"
CSS_DIR = STATIC_DIR / "css"

_NODE_HARNESS = """
const vm = require('vm');
const byId = new Map();
function makeEl(id, tag = 'div', extra = {}) {
  const attrs = new Map();
  const classes = new Set();
  const listeners = {};
  const el = {
    id, tagName: tag.toUpperCase(), style: {}, dataset: {}, innerHTML: '', textContent: '', value: '',
    hidden: false, disabled: false, checked: false, options: [], selectedOptions: [], children: [],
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
    removeAttribute: (k) => attrs.delete(k),
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatchEvent: (ev) => { (listeners[ev.type] || []).forEach((fn) => fn(ev)); return true; },
    querySelector: () => null, querySelectorAll: () => [], reset: () => {},
    _listeners: listeners, ...extra,
  };
  if (id) byId.set(id, el);
  return el;
}
const sb = {
  console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
  Math, Number, String, Array, Object, Boolean, Date, Promise, Map, Set, RegExp, JSON, URLSearchParams,
  CSS: { escape: (s) => String(s) },
  Event: class Event { constructor(type) { this.type = type; } },
  CustomEvent: class CustomEvent { constructor(type, opts = {}) { this.type = type; this.detail = opts.detail; } },
  document: {
    readyState: 'loading', body: makeEl('body', 'body'),
    getElementById: (id) => byId.get(id) || null,
    querySelector: () => null, querySelectorAll: () => [],
    createElement: (tag) => makeEl('', tag), addEventListener: () => {},
  },
  location: { hash: '' }, history: { pushState: () => {} },
  addEventListener: () => {}, dispatchEvent: () => true, makeEl, byId, process,
};
sb.window = sb; sb.globalThis = sb; sb.self = sb;
const ctx = vm.createContext(sb);
vm.runInContext(__BEFORE__, ctx);
for (const src of __SOURCES__) vm.runInContext(src, ctx);
vm.runInContext(`(async () => { ${__BODY__} })().catch((e) => { console.error(e); process.exit(1); });`, ctx);
"""


def _run_vm(script_paths: list[Path], body: str, before: str = "") -> dict:
    sources = [p.read_text(encoding="utf-8") for p in script_paths]
    script = (
        _NODE_HARNESS.replace("__BEFORE__", json.dumps(before))
        .replace("__SOURCES__", json.dumps(sources))
        .replace("__BODY__", json.dumps(body))
    )
    proc = subprocess.run(
        ["node", "-"], input=script, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False, timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep1Session5FrontendContracts(unittest.TestCase):
    """Verify AUD-08..11 and OBS-105 frontend contracts."""

    def test_live_dvr_hidden_css_and_interactive_canvas_gate(self) -> None:
        css = (CSS_DIR / "live_dvr.css").read_text(encoding="utf-8")
        self.assertIn("#live-stream-img[hidden]", css)
        body = """
        let rendered = 0, cleared = 0;
        window.UnifiedCanvasOverlay = {
          DEFAULT_VISIBILITY: { bboxes: true },
          resolveScaleFactors: () => ({ scaleX: 1, scaleY: 1 }),
          renderScene: () => { rendered += 1; },
        };
        const dvrVid = makeEl('live-dvr-video', 'video', { hidden: false });
        const canvas = makeEl('interactive-canvas', 'canvas', { width: 640, height: 480, style: { width: '640px', height: '480px' } });
        const img = makeEl('live-stream-img', 'img', { naturalWidth: 640, naturalHeight: 480 });
        const ctx2d = { clearRect: () => { cleared += 1; } };
        window.InteractiveCanvas.drawOverlay(ctx2d, canvas, img, [{ bbox: [0, 0, 10, 10] }], null, {});
        const renderedWhileDvr = rendered;
        dvrVid.hidden = true;
        window.InteractiveCanvas.drawOverlay(ctx2d, canvas, img, [{ bbox: [0, 0, 10, 10] }], null, {});
        console.log(JSON.stringify({ cleared, renderedWhileDvr, renderedAfterDvr: rendered }));
        """
        out = _run_vm([JS_DIR / "interactive_canvas.js"], body)
        self.assertEqual(out["renderedWhileDvr"], 0)
        self.assertEqual(out["renderedAfterDvr"], 1)
        self.assertGreaterEqual(out["cleared"], 2)

    def test_get_paired_h264_unwrapping_and_scrubber_play_button(self) -> None:
        body = """
        const loaded = [], navCalls = [];
        window.VideoLibrary = {
          getPairedH264: (fn) => (fn === 'clip_hevc.mp4' ? { convertedFilename: 'clip_hevc_h264.mp4', videoUrl: '/videos/clip_hevc_h264.mp4' } : null),
        };
        window.VideoScrubber = {
          loadVideosList: async () => [],
          getCurrentFilename: () => 'clip_hevc_h264.mp4',
          loadVideoIntoPlayer: (_u, fn) => loaded.push(fn),
        };
        const playBtn = makeEl('scrubber-btn-play', 'button', { textContent: '⏸ Pause' });
        const vp = makeEl('scrubber-video-player', 'video', { duration: 30, readyState: 2, currentTime: 0, pause: () => {} });
        window.ScrubberLibraryBridge.handleSeekRequest(
          { detail: { filename: 'clip_hevc.mp4', offsetSec: 12 } },
          { getCurrentFilename: () => 'clip_hevc_h264.mp4', videoPlayer: vp, loadVideoIntoPlayer: (_u, fn) => loaded.push(fn), updateTimeline: () => {} }
        );
        window.App = { navigate: (tab, ref) => navCalls.push({ tab, ref }) };
        window.VideoJobUI.navigateToJobVideo('clip_hevc.mp4', 'run_9');
        await window.AppNavigation.applySourceRef('tab-videos', { kind: 'video', videoFilename: 'clip_hevc.mp4' });
        console.log(JSON.stringify({ currentTime: vp.currentTime, playBtnText: playBtn.textContent, navFn: navCalls[0]?.ref?.videoFilename }));
        """
        out = _run_vm([JS_DIR / "scrubber_library_bridge.js", JS_DIR / "video_jobs_ui.js", JS_DIR / "app_navigation.js"], body)
        self.assertEqual(out["currentTime"], 12)
        self.assertEqual(out["playBtnText"], "▶ Play")
        self.assertEqual(out["navFn"], "clip_hevc_h264.mp4")

    def test_diagnostics_retry_forces_reattach_and_no_danger_toast(self) -> None:
        src = (JS_DIR / "camera_diagnostics_ui.js").read_text(encoding="utf-8")
        self.assertNotIn("'danger'", src)
        body = """
        const calls = [];
        makeEl('active-camera-select', 'select', { value: 'cam_01', options: [{ value: 'cam_01' }] });
        const img = makeEl('live-stream-img', 'img');
        window.CameraManager = { refreshCameras: async () => { calls.push('refresh'); } };
        window.App = { switchCamera: (id) => { calls.push('switch:' + id); } };
        window.LivePlayer = { attachLiveStream: (el, id, force) => { calls.push('attach:' + (el === img) + ':' + id + ':' + force); } };
        window.fetch = async () => ({ ok: false, json: async () => ({}) });
        await window.CameraDiagnosticsUI.refreshRecoveredLiveCamera('cam_01');
        console.log(JSON.stringify({ calls }));
        """
        out = _run_vm([JS_DIR / "camera_diagnostics_ui.js"], body)
        self.assertEqual(out["calls"], ["refresh", "switch:cam_01", "attach:true:cam_01:true"])

    def test_save_camera_busy_and_degraded_toast(self) -> None:
        before = """
        makeEl('camera-config-form', 'form');
        makeEl('cam-id-input', 'input', { value: 'cam_usb' });
        makeEl('cam-name-input', 'input', { value: 'USB Cam' });
        makeEl('cam-source-input', 'input', { value: '0' });
        makeEl('btn-save-camera', 'button', { textContent: '💾 Save Camera' });
        """
        body = """
        const toasts = [];
        let sawBusy = false;
        window.showToast = (msg, type) => toasts.push({ msg, type });
        window.fetch = async (url, opts) => {
          if (opts && opts.method === 'POST') {
            sawBusy = Boolean(byId.get('btn-save-camera').disabled) && byId.get('btn-save-camera').textContent.includes('Probing');
            return { ok: true, json: async () => ({ status: 'success', camera: { id: 'cam_usb', status: 'error' } }) };
          }
          return { ok: true, json: async () => [] };
        };
        window.CameraManager.init();
        await byId.get('camera-config-form')._listeners.submit[0]({ preventDefault: () => {} });
        console.log(JSON.stringify({ sawBusy, btnRestored: !byId.get('btn-save-camera').disabled, toastTypes: toasts.map((t) => t.type) }));
        """
        out = _run_vm([STATIC_DIR / "camera_manager.js"], body, before=before)
        self.assertTrue(out["sawBusy"])
        self.assertTrue(out["btnRestored"])
        self.assertIn("warning", out["toastTypes"])

    def test_live_badge_preserved_and_studio_overlays_hydrated(self) -> None:
        before = """
        makeEl('live-stream-status-badge', 'span', { className: 'stream-status-badge online' });
        makeEl('live-stream-status-text', 'span');
        makeEl('active-camera-select', 'select', { value: 'cam_01' });
        makeEl('studio-camera-select', 'select', { value: 'cam_02', selectedOptions: [{ parentElement: { label: 'Live Cameras' } }] });
        """
        body = """
        const overlayFetches = [];
        window.fetch = async (url) => { overlayFetches.push(url); return { ok: true, json: async () => ({ bboxes: true }) }; };
        window.LivePlayer.setStreamStatus('paused');
        window.StudioOverlays.init(() => ({ overlays: {} }));
        window.StudioOverlays.bindOverlayToolbar();
        const stuSel = byId.get('studio-camera-select');
        stuSel.dispatchEvent({ type: 'change', target: stuSel });
        console.log(JSON.stringify({ badgeClass: byId.get('live-stream-status-badge').className, overlayFetches }));
        """
        out = _run_vm([JS_DIR / "live_player.js", JS_DIR / "studio_overlays.js"], body, before=before)
        self.assertIn("stream-status-badge", out["badgeClass"])
        self.assertIn("paused", out["badgeClass"])
        self.assertIn("/api/cameras/cam_01/overlays", out["overlayFetches"])
        self.assertIn("/api/cameras/cam_02/overlays", out["overlayFetches"])


if __name__ == "__main__":
    unittest.main()
