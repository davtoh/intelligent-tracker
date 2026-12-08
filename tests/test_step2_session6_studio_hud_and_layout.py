"""Frontend Node VM & CSS containment tests for Session 6 Step 2 (OBS-134..139, 142, 149, 157..159)."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
JS = STATIC / "js"


def _run_node(script: str) -> dict:
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _vm_prelude() -> str:
    return (
        "const fs = require('fs'), vm = require('vm');\n"
        "function mkEl(id, tag = 'div', extra = {}) {\n"
        "  const attrs = {}, ls = {}, cls = new Set();\n"
        "  const el = { id, tagName: tag.toUpperCase(), style: {}, dataset: {}, children: [], hidden: false, checked: false, value: '', textContent: '',\n"
        "    classList: { add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)), toggle: (x, f) => (f === undefined ? !cls.delete(x) && !!cls.add(x) : (f ? cls.add(x) : cls.delete(x), !!f)), contains: (x) => cls.has(x) },\n"
        "    setAttribute: (k, v) => { attrs[k] = String(v); }, getAttribute: (k) => (k in attrs ? attrs[k] : null),\n"
        "    appendChild: (c) => { el.children.push(c); return c; }, addEventListener: (e, fn) => { (ls[e] = ls[e] || []).push(fn); },\n"
        "    emit: (e, p = {}) => { (ls[e] || []).forEach((fn) => fn({ target: el, currentTarget: el, stopPropagation() {}, preventDefault() {}, ...p })); },\n"
        "    querySelector: () => null, querySelectorAll: () => [], getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }),\n"
        "    ...extra };\n"
        "  let _ih = ''; Object.defineProperty(el, 'innerHTML', { get: () => _ih, set: (v) => { _ih = String(v); if (v === '') el.children = []; } });\n"
        "  return el;\n"
        "}\n"
    )


class TestStep2Session6CssAndMarkupContracts(unittest.TestCase):
    """Verify CSS stacking, responsive row header, modal close chrome, and badge containment."""

    def test_css_containment_and_zero_important(self) -> None:
        dvr = (STATIC / "css" / "live_dvr.css").read_text(encoding="utf-8")
        topo = (STATIC / "css" / "topology.css").read_text(encoding="utf-8")
        resp = (STATIC / "css" / "responsive.css").read_text(encoding="utf-8")
        rpat = (STATIC / "css" / "responsive_patterns.css").read_text(encoding="utf-8")
        vlib = (STATIC / "css" / "video_library_and_markers.css").read_text(encoding="utf-8")
        pm_css = (STATIC / "css" / "process_monitor.css").read_text(encoding="utf-8")
        for css in (dvr, topo, resp, rpat, vlib, pm_css):
            self.assertNotIn("!important", re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))
        self.assertIn("grid-template-rows: minmax(0, 1fr);", dvr)
        self.assertIn(".journey-search-panel", topo)
        self.assertIn("z-index: 30;", topo)
        self.assertIn("flex-direction: row;", resp)
        self.assertIn("flex-direction: row;", rpat)
        self.assertIn("text-overflow: ellipsis;", vlib)
        self.assertIn(".modal-header > .pm-header-actions", pm_css)

    def test_html_process_monitor_close_btn_and_journey_panel(self) -> None:
        pm_html = (STATIC / "partials" / "modals" / "process_monitor_modal.html").read_text(encoding="utf-8")
        j_html = (STATIC / "partials" / "tabs" / "journey.html").read_text(encoding="utf-8")
        self.assertIn('class="modal-close-btn" id="btn-close-process-monitor"', pm_html)
        self.assertNotIn('class="modal-close"', pm_html)
        self.assertIn("journey-search-panel", j_html)


@unittest.skipUnless(shutil.which("node"), "Node.js required for JS VM tests")
class TestStep2Session6BehaviorVM(unittest.TestCase):
    """Node VM tests for OBS-157..159, OBS-136..139."""

    def test_pip_clamp_and_2x2_exits_dvr_timeshift(self) -> None:
        script = (
            _vm_prelude()
            + "const wrap = mkEl('video-wrapper', 'div', { clientWidth: 400, clientHeight: 225 }); wrap.setAttribute('data-dvr-layout', 'pip');\n"
            "const pip = mkEl('live-bev-pip-canvas', 'canvas', { parentElement: wrap, offsetWidth: 160, offsetHeight: 90 });\n"
            "const grid = mkEl('multi-grid-container'), btn2 = mkEl('btn-grid-2x2'); btn2.setAttribute('data-grid', '2x2');\n"
            "const els = { 'video-wrapper': wrap, 'live-bev-pip-canvas': pip, 'multi-grid-container': grid, 'btn-grid-2x2': btn2 };\n"
            "const calls = [];\n"
            "const doc = { readyState: 'complete', getElementById: (id) => els[id] || null, querySelectorAll: () => [], addEventListener() {} };\n"
            "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, LiveDvrScrubber: { jumpToLive: () => calls.push('jump') }, LiveDvrLayout: { applyTimeshift: (v) => calls.push('ts:' + v) } }; sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'hud_hub_manager.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'camera_grid.js'))}, 'utf8'), sb);\n"
            "sb.HudHubManager.setHubs('c1', { bev_hub: { x: 0.98, y: 0.98 } });\n"
            "sb.CameraGrid.setGridMode('2x2'); sb.CameraGrid.renderGrid([{ id: 'c1' }], 'c1', () => {});\n"
            "process.stdout.write(JSON.stringify({ left: pip.style.left, top: pip.style.top, calls }));\n"
        )
        out = _run_node(script)
        self.assertEqual(out["left"], "236px")
        self.assertEqual(out["top"], "131px")
        self.assertIn("jump", out["calls"])
        self.assertIn("ts:false", out["calls"])

    def test_contain_box_reposition_layer_and_hud_rect_parity(self) -> None:
        script = (
            _vm_prelude()
            + "const wrap = mkEl('video-wrapper', 'div', { getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 500 }) });\n"
            "const img = mkEl('live-stream-img', 'img', { naturalWidth: 640, naturalHeight: 480, getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 500 }) });\n"
            "const layer = mkEl('live-hud-reposition-layer'); const els = { 'video-wrapper': wrap, 'live-stream-img': img, 'live-hud-reposition-layer': layer, 'active-camera-select': mkEl('active-camera-select', 'select', { value: 'c1' }) };\n"
            "const winEvs = []; const sb = { window: {}, document: { readyState: 'complete', getElementById: (id) => els[id] || null, createElement: (t) => mkEl('', t), addEventListener() {} }, console, Math, Number, String, Boolean, Array, Object, Map, Set, ResizeObserver: class { observe() {} }, addEventListener: (e) => winEvs.push(e) }; sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'unified_canvas_overlay.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'canvas_hud_overlay.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_hud_reposition.js'))}, 'utf8'), sb);\n"
            "sb.LiveHudReposition.setActive(true);\n"
            "const liveRect = sb.CanvasHudOverlay.resolveHudCardRect({ x: 0.98, y: 0.02, anchor: 'top-right' }, 180, 42, 640, 480);\n"
            "const studioRect = sb.CanvasHudOverlay.resolveHudCardRect({ x: 0.98, y: 0.02, anchor: 'top-right' }, 180, 42, 1920, 1080);\n"
            "process.stdout.write(JSON.stringify({ lStyle: layer.style, winEvs, liveRatio: liveRect.x / 640, studioRatio: studioRect.x / 1920 }));\n"
        )
        out = _run_node(script)
        self.assertAlmostEqual(float(out["lStyle"]["width"].replace("px", "")), 666.6666, places=2)
        self.assertAlmostEqual(float(out["lStyle"]["left"].replace("px", "")), 166.6666, places=2)
        self.assertIn("live-dvr-layout-changed", out["winEvs"])
        self.assertAlmostEqual(out["liveRatio"], out["studioRatio"], delta=0.02)

    def test_studio_hud_hover_placeholders_and_tripwire_bev(self) -> None:
        script = (
            _vm_prelude()
            + "const calls = [], ctx = { save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, arc() {}, stroke() {}, fill() {}, closePath() {}, setLineDash() {}, fillText: (t) => calls.push(t), measureText: () => ({ width: 50 }) };\n"
            "const canvas = mkEl('studio-drawing-canvas', 'canvas', { width: 640, height: 480, getContext: () => ctx });\n"
            "const bevCanvas = mkEl('bev-minimap-canvas', 'canvas', { width: 320, height: 320, getContext: () => ctx });\n"
            "const sb = { window: {}, document: { readyState: 'complete', getElementById: () => null, addEventListener() {} }, console, Math, Number, String, Boolean, Array, Object, Map, Set, PointerEvent: function() {} }; sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'canvas_hud_overlay.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'hud_hub_manager.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_hud_tool.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_canvas.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'bev_minimap.js'))}, 'utf8'), sb);\n"
            "sb.StudioHudTool.onMouseMove({ x: 320, y: 240 }, canvas);\n"
            "sb.StudioHudTool.drawPreview(ctx, canvas, 'c1');\n"
            "const hasHover = calls.some((t) => String(t).includes('50%')); calls.length = 0;\n"
            "sb.StudioCanvas.drawOverlay(ctx, canvas, 'idle', [], null, { activeCamera: 'c1', overlayVisibility: { hud: true } });\n"
            "const hasPlaceholders = calls.includes('BEV Minimap') && calls.includes('Preview PiP'); calls.length = 0;\n"
            "sb.BEVMinimap.render(bevCanvas, null, [], 'c1', { skipBadge: true, tripwires: [{ name: 'TW-1', line_segment: [[10, 20], [200, 20]] }] });\n"
            "process.stdout.write(JSON.stringify({ hasHover, hasPlaceholders, hasTw: calls.includes('TW-1') }));\n"
        )
        out = _run_node(script)
        self.assertTrue(out["hasHover"])
        self.assertTrue(out["hasPlaceholders"])
        self.assertTrue(out["hasTw"])

    def test_studio_and_live_overlay_visibility_and_camera_isolation(self) -> None:
        script = (
            _vm_prelude()
            + "const bar = mkEl('studio-overlay-control-bar'), pip = mkEl('live-bev-pip-canvas');\n"
            "const liveSel = mkEl('active-camera-select', 'select', { value: 'cam_live' });\n"
            "const studioSel = mkEl('studio-camera-select', 'select', { value: 'cam_studio' });\n"
            "const chk = mkEl('overlay-toggle-bev_minimap', 'input', { checked: true });\n"
            "const els = { 'studio-overlay-control-bar': bar, 'live-bev-pip-canvas': pip, 'active-camera-select': liveSel, 'studio-camera-select': studioSel, 'overlay-toggle-bev_minimap': chk };\n"
            "const doc = { readyState: 'complete', getElementById: (id) => els[id] || null, createElement: (t) => mkEl('', t), addEventListener() {} };\n"
            "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, Map, Set, fetch: async (u) => ({ ok: true, json: async () => (u.includes('cam_studio') ? { bev_minimap: false, hubs: { custom_s: { label: 'StudioOnly', x: 0.1, y: 0.1 } } } : { bev_minimap: true, hubs: { bev_hub: { visible: false } } }) }) }; sb.window = sb;\n"
            "sb.state = { activeCamera: 'cam_studio', overlays: { bev_minimap: true }, zones: [] };\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'hud_hub_manager.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_overlays.js'))}, 'utf8'), sb);\n"
            "sb.StudioOverlays.init(() => sb.state);\n"
            "vm.runInNewContext(`(async () => {\n"
            "  await StudioOverlays.loadCameraOverlays('cam_live', { source: 'live' });\n"
            "  StudioOverlays.syncLiveBevPip(true);\n"
            "  const pipAfterLive = !document.getElementById('live-bev-pip-canvas').hidden;\n"
            "  await StudioOverlays.loadCameraOverlays('cam_studio', { source: 'studio' });\n"
            "  globalThis.__res = { pipAfterLive, liveCheckedAfterStudio: state.overlays.bev_minimap, chkAfterStudio: document.getElementById('overlay-toggle-bev_minimap').checked };\n"
            "})()`, sb);\n"
            "setTimeout(() => process.stdout.write(JSON.stringify(sb.__res)), 25);\n"
        )
        out = _run_node(script)
        self.assertTrue(out["pipAfterLive"])
        self.assertTrue(out["liveCheckedAfterStudio"])
        self.assertTrue(out["chkAfterStudio"])

    def test_studio_canvas_pointer_dedup_and_telemetry_sync(self) -> None:
        script = (
            _vm_prelude()
            + "const evs = []; const canvas = mkEl('studio-drawing-canvas', 'canvas', { width: 640, height: 480, getContext: () => ({}), addEventListener: (e) => evs.push(e) });\n"
            "const calls = [];\n"
            "const sb = { window: {}, document: { readyState: 'complete', getElementById: () => null, addEventListener() {} }, addEventListener() {}, console, Math, PointerEvent: function() {}, App: { connectCameraTelemetry: (c) => calls.push('ws:' + c) }, ProcessingModeUI: { syncCameraFocus: (c) => calls.push('focus:' + c) }, Studio: { drawOverlay: () => calls.push('draw'), renderBEV: () => calls.push('bev') } }; sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_canvas.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_media.js'))}, 'utf8'), sb);\n"
            "sb.StudioCanvas.setupListeners(canvas, {});\n"
            "sb.StudioMedia.syncStudioCameraTelemetry('cam_99');\n"
            "process.stdout.write(JSON.stringify({ evs, calls }));\n"
        )
        out = _run_node(script)
        self.assertIn("pointerdown", out["evs"])
        self.assertNotIn("mousedown", out["evs"])
        self.assertEqual(out["calls"], ["ws:cam_99", "focus:cam_99", "draw", "bev"])


if __name__ == "__main__":
    unittest.main()
