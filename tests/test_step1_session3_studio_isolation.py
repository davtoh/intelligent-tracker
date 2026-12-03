"""Milestone 2 Node VM regression tests: Studio<->Live isolation, pills & dropdown sanity."""

import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "dashboard" / "static"
JS_DIR = STATIC_DIR / "js"


def _dom_stubs_js() -> str:
    return (
        "const fs = require('fs'), vm = require('vm');\n"
        "const byId = new Map(); const ctxCalls = [];\n"
        "const makeCtx = () => ({\n"
        "  save() {}, restore() {}, clearRect() {}, beginPath() {}, closePath() {},\n"
        "  moveTo() {}, lineTo() {}, arc() {}, fill() {}, stroke() {}, setLineDash() {}, scale() {},\n"
        "  fillRect(...a) { ctxCalls.push(['fillRect', ...a]); },\n"
        "  strokeRect(...a) { ctxCalls.push(['strokeRect', ...a]); },\n"
        "  fillText(...a) { ctxCalls.push(['fillText', ...a]); },\n"
        "  measureText: (t) => ({ width: String(t).length * 7 }),\n"
        "});\n"
        "const makeEl = (id, tag = 'div', extra = {}) => {\n"
        "  const el = {\n"
        "    id, tagName: tag.toUpperCase(), style: {}, dataset: {}, children: [], options: [],\n"
        "    hidden: false, value: '', textContent: '', innerHTML: '', src: '', _attrs: {},\n"
        "    classList: { _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); }, contains(c) { return this._s.has(c); } },\n"
        "    _listeners: {}, addEventListener(e, fn) { (this._listeners[e] ||= []).push(fn); },\n"
        "    getAttribute(k) { return this._attrs[k] ?? null; }, setAttribute(k, v) { this._attrs[k] = String(v); },\n"
        "    removeAttribute(k) { delete this._attrs[k]; if (k === 'src') this.src = ''; if (k === 'hidden') this.hidden = false; },\n"
        "    appendChild(c) { c.parentElement = this; this.children.push(c); if (c.tagName === 'OPTGROUP') c.children.forEach((o) => this.options.push(o)); return c; },\n"
        "    querySelectorAll() { return []; }, getContext: () => makeCtx(),\n"
        "    getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }), ...extra,\n"
        "  };\n"
        "  if (id) byId.set(id, el); return el;\n"
        "};\n"
    )


def _run_node_vm(js_files: list[Path], body: str) -> dict:
    """Execute a Node VM harness via stdin (avoids Windows CLI length limits)."""
    paths_json = json.dumps([str(f) for f in js_files])
    harness = (
        _dom_stubs_js()
        + "const store = new Map();\n"
        "const doc = { readyState: 'complete', getElementById: (id) => byId.get(id) || null, querySelectorAll: () => [], addEventListener: () => {}, createElement: (tag) => makeEl('', tag) };\n"
        "const sb = {\n"
        "  document: doc, console, Date, Math, Number, String, Boolean, Array, Object, JSON, Map, Set,\n"
        "  encodeURIComponent, decodeURIComponent, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},\n"
        "  localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },\n"
        "  location: { hash: '' }, addEventListener: () => {}, dispatchEvent: () => {},\n"
        "  fetch: async () => ({ ok: true, json: async () => [] }),\n"
        "};\n"
        "sb.window = sb; vm.createContext(sb);\n"
        f"for (const p of {paths_json}) vm.runInContext(fs.readFileSync(p, 'utf8'), sb);\n"
        f"(async () => {{\n{body}\n}})().catch((e) => {{ console.error(e); process.exit(1); }});\n"
    )
    proc = subprocess.run(
        ["node", "-"], input=harness, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False, timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep1Session3StudioIsolation(unittest.TestCase):
    """Verify Milestone 2 isolation between #studio, #videos scrubber, and #live."""

    def test_studio_canvas_isolates_paused_videos_scrubber_tracks(self) -> None:
        body = """
        const canvas = makeEl('studio-drawing-canvas', 'canvas', { width: 640, height: 480 });
        const sel = makeEl('studio-camera-select', 'select', { value: 'cam_02' });
        const vid = makeEl('scrubber-video-player', 'video', { src: '/videos/other_clip.mp4', currentTime: 1.0, videoWidth: 640, videoHeight: 480, paused: true });
        const scrCanvas = makeEl('scrubber-overlay-canvas', 'canvas', { width: 640, height: 480, parentElement: makeEl('wrap') });
        sb.ScrubberOverlayRenderer = { findClosestDetections: (fd) => fd[0], computeVideoRenderBox: () => ({ offsetX: 0, offsetY: 0, renderW: 640, renderH: 480 }), resolveScaleFactors: () => ({ scaleX: 1, scaleY: 1 }), renderLayerRecord: () => {} };
        sb.ScrubberOverlay.init();
        sb.ScrubberOverlay.setDetections([{ time: 1.0, tracks: [{ id: 99, entity_name: 'LeakedPerson', bbox: [10, 10, 40, 40] }] }], [640, 480]);
        sb.latestTelemetry = { camera_id: 'cam_01', active_tracks: [{ id: 1, entity_name: 'WrongCamPerson', bbox: [20, 20, 40, 40] }] };
        sb.fetch = async (u) => ({ ok: true, json: async () => (u === '/api/cameras' ? [{ id: 'cam_02' }] : u === '/api/videos' ? [{ filename: 'studio_clip.mp4' }, { filename: 'other_clip.mp4' }] : { zones: [], tripwires: [] }) });
        sb.Studio.init();
        await new Promise((r) => setTimeout(r, 10));
        ctxCalls.length = 0; sb.Studio.drawOverlay();
        const camTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        sel.value = 'studio_clip.mp4'; sel.selectedOptions = [{ parentElement: { label: 'Recorded Videos' } }];
        sel._listeners.change[0]({ target: sel });
        ctxCalls.length = 0; sb.Studio.drawOverlay();
        const otherVidTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        sel.value = 'other_clip.mp4'; sel._listeners.change[0]({ target: sel });
        ctxCalls.length = 0; sb.Studio.drawOverlay();
        const matchedVidTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        console.log(JSON.stringify({ camTexts, otherVidTexts, matchedVidTexts }));
        """
        files = [JS_DIR / "scrubber_overlay.js", JS_DIR / "unified_canvas_overlay.js", JS_DIR / "studio_media.js", JS_DIR / "studio_canvas.js", STATIC_DIR / "studio.js"]
        out = _run_node_vm(files, body)
        self.assertFalse(any("LeakedPerson" in t or "WrongCamPerson" in t for t in out["camTexts"]))
        self.assertFalse(any("LeakedPerson" in t for t in out["otherVidTexts"]))
        self.assertFalse(any("LeakedPerson" in t for t in out["matchedVidTexts"]))

    def test_studio_overlay_bar_renders_spatial_calibration_pills(self) -> None:
        body = """
        const canvas = makeEl('studio-drawing-canvas', 'canvas', { width: 640, height: 480 });
        const bar = makeEl('studio-overlay-control-bar', 'div');
        const sel = makeEl('studio-camera-select', 'select', { value: 'cam_01' });
        sb.fetch = async (u) => ({ ok: true, json: async () => (u === '/api/cameras' ? [{ id: 'cam_01' }] : u.includes('/api/scenarios/') ? { zones: [{ name: 'Z1', polygon: [[0,0],[50,0],[50,50]] }], tripwires: [], homography: { src_points: [[0,0],[100,0],[100,100],[0,100]], metric_width: 5, metric_height: 4 } } : []) });
        sb.Studio.init();
        await new Promise((r) => setTimeout(r, 10));
        ctxCalls.length = 0; sb.Studio.drawOverlay();
        const initialTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        const keys = sb.OverlayControlBar.STUDIO_FEATURE_TOGGLES.map((t) => t.key);
        console.log(JSON.stringify({ html: bar.innerHTML, keys, initialTexts }));
        """
        files = [JS_DIR / "overlay_control_bar.js", JS_DIR / "unified_canvas_overlay.js", JS_DIR / "studio_media.js", JS_DIR / "studio_canvas.js", STATIC_DIR / "studio.js"]
        out = _run_node_vm(files, body)
        self.assertEqual(out["keys"], ["zones", "tripwires", "bev", "hud"])
        for label in ("Zones", "Tripwires", "BEV", "HUD"):
            self.assertIn(label, out["html"])
        for banned in ("BBoxes", "Dwell", "Velocity"):
            self.assertNotIn(banned, out["html"])
        self.assertTrue(any("BEV 5m" in t for t in out["initialTexts"]))

    def test_studio_dropdown_sanitizes_invalid_and_recording_sources(self) -> None:
        body = """
        const sel = makeEl('studio-camera-select', 'select');
        sb.fetch = async (u) => ({
          ok: true,
          json: async () => (u === '/api/cameras'
            ? [{ id: 'cam_ok', name: 'Lobby', enabled: true, recording: { is_recording: true, filename: 'rec_active.mp4' } },
               { id: 'cam_off', enabled: false }, { id: 'cam_bad', status: 'invalid' }]
            : [{ filename: 'valid.mp4', size_bytes: 2048 }, { filename: 'rec_active.mp4', size_bytes: 512 },
               { filename: 'partial.part.mp4', size_bytes: 512 }, { filename: 'zero.mp4', size_bytes: 0 },
               { filename: 'flag_rec.mp4', is_recording: true, size_bytes: 1024 }]),
        });
        await sb.Studio.loadStudioChannels();
        console.log(JSON.stringify({ values: sel.options.map((o) => o.value) }));
        """
        out = _run_node_vm([JS_DIR / "studio_overlays.js", JS_DIR / "studio_media.js", STATIC_DIR / "studio.js"], body)
        self.assertEqual(out["values"], ["cam_ok", "valid.mp4"])

    def test_studio_video_swap_and_tab_switch_never_show_empty_state(self) -> None:
        body = """
        const events = [];
        const img = makeEl('studio-live-img', 'img', { src: '/stream/cam_01', style: { display: 'block' } });
        const vid = makeEl('studio-video-player', 'video', { style: { display: 'none' }, hidden: true, pause() { events.push('pause'); }, load() { events.push('load'); } });
        const sel = makeEl('studio-camera-select', 'select', { value: 'valid.mp4', selectedOptions: [{ parentElement: { label: 'Recorded Videos' } }] });
        makeEl('tab-studio', 'div', { classList: { contains: (c) => c === 'active' } });
        sb.MediaEmptyState = {
          showEmpty: () => events.push('showEmpty'),
          hideEmpty: (_el, disp) => { events.push(`hideEmpty:${disp}`); img.style.display = disp; },
          setSource: (el, src) => { el.src = src; el.style.display = 'block'; },
        };
        sb.Studio.init();
        sel._listeners.change[0]({ target: sel });
        sb.LivePlayer.syncTabStreams('tab-studio', 'tab-live');
        sb.Studio.syncStudioTabState(false);
        sb.Studio.syncStudioTabState(true);
        console.log(JSON.stringify({ events, imgDisplay: img.style.display, imgSrc: img.src, vidDisplay: vid.style.display, vidSrc: vid.src }));
        """
        out = _run_node_vm([JS_DIR / "studio_media.js", JS_DIR / "live_player.js", STATIC_DIR / "studio.js"], body)
        self.assertNotIn("showEmpty", out["events"])
        self.assertEqual(out["imgDisplay"], "none")
        self.assertEqual(out["imgSrc"], "")
        self.assertEqual(out["vidDisplay"], "block")
        self.assertEqual(out["vidSrc"], "/videos/valid.mp4")

    def test_live_bev_pip_and_overlays_decoupled_from_studio_camera(self) -> None:
        body = """
        const pip = makeEl('live-bev-pip-canvas', 'canvas', { width: 240, height: 240, hidden: true });
        const sel = makeEl('studio-camera-select', 'select', { value: 'cam_studio', selectedOptions: [{ parentElement: { label: 'Camera Profiles' } }] });
        const liveSel = makeEl('active-camera-select', 'select', { value: 'cam_live' });
        sb.App = { getActiveCameraId: () => 'cam_live' };
        sb.localStorage.setItem('it_focused_camera_id', 'cam_live');
        sb.latestTelemetry = { camera_id: 'cam_studio', active_tracks: [{ id: 5, entity_name: 'StudioTrack', bbox: [10, 10, 30, 30] }] };
        const fetched = [];
        sb.fetch = async (u) => {
          fetched.push(u);
          if (u.includes('/api/scenarios/cam_studio')) return { ok: true, json: async () => ({ zones: [{ name: 'StudioOnlyZone', polygon: [[0,0],[20,0],[20,20]] }], tripwires: [], homography: null }) };
          if (u.includes('/api/scenarios/cam_live')) return { ok: true, json: async () => ({ zones: [{ name: 'LiveOnlyZone', polygon: [[0,0],[20,0],[20,20]] }], tripwires: [], homography: null }) };
          return { ok: true, json: async () => [] };
        };
        sb.Studio.init();
        sel._listeners.change[0]({ target: sel });
        await new Promise((r) => setTimeout(r, 10));
        ctxCalls.length = 0;
        sb.StudioOverlays.syncLiveBevPip(true);
        await new Promise((r) => setTimeout(r, 10));
        const pipTexts = ctxCalls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
        console.log(JSON.stringify({ focusedCam: sb.localStorage.getItem('it_focused_camera_id'), fetched, pipTexts }));
        """
        files = [JS_DIR / "active_source_context.js", JS_DIR / "bev_minimap.js", JS_DIR / "studio_overlays.js", JS_DIR / "studio_media.js", STATIC_DIR / "studio.js"]
        out = _run_node_vm(files, body)
        self.assertEqual(out["focusedCam"], "cam_live")
        self.assertFalse(any("/api/cameras/cam_studio/overlays" in u for u in out["fetched"]))
        self.assertTrue(any("LiveOnlyZone" in t for t in out["pipTexts"]))
        self.assertFalse(any("StudioOnlyZone" in t or "StudioTrack" in t for t in out["pipTexts"]))


if __name__ == "__main__":
    unittest.main()
