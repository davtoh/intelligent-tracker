"""Step 2 (Session 5) tests for Live DVR PiP/Split/Fullscreen layouts, Pause/Studio controls,
Studio draw-tool toggle & ESC cancel, and #video-stream-title quick-edit camera pencil.
"""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
JS = STATIC / "js"


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _dom_stub_js() -> str:
    return (
        "function mkEl(id, tag) {\n"
        "  const attrs = {}, listeners = {}, classes = new Set();\n"
        "  const el = {\n"
        "    id: id || '', tagName: (tag || 'DIV').toUpperCase(), style: {}, dataset: {}, children: [],\n"
        "    hidden: false, value: '', textContent: '', innerHTML: '', paused: false,\n"
        "    classList: {\n"
        "      add: (...c) => c.forEach((k) => classes.add(k)),\n"
        "      remove: (...c) => c.forEach((k) => classes.delete(k)),\n"
        "      toggle: (k, f) => (f === undefined ? (classes.has(k) ? (classes.delete(k), false) : (classes.add(k), true)) : (f ? classes.add(k) : classes.delete(k), !!f)),\n"
        "      contains: (k) => classes.has(k),\n"
        "    },\n"
        "    setAttribute: (k, v) => { attrs[k] = String(v); }, getAttribute: (k) => (k in attrs ? attrs[k] : null),\n"
        "    hasAttribute: (k) => k in attrs, removeAttribute: (k) => { delete attrs[k]; },\n"
        "    appendChild: (c) => { el.children.push(c); return c; },\n"
        "    insertBefore: (c) => { el.children.unshift(c); return c; },\n"
        "    querySelector: (s) => (s.startsWith('.') ? el.children.find((c) => c.classList?.contains?.(s.slice(1))) || null : null),\n"
        "    querySelectorAll: () => [],\n"
        "    getBoundingClientRect: () => ({ top: 60, bottom: 84, left: 100, right: 320, width: 220, height: 24 }),\n"
        "    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },\n"
        "    emit: (ev, p = {}) => { (listeners[ev] || []).forEach((fn) => fn({ target: el, stopPropagation() {}, ...p })); },\n"
        "    play: () => { el.paused = false; return Promise.resolve(); },\n"
        "    pause: () => { el.paused = true; },\n"
        "  };\n"
        "  Object.defineProperty(el, 'className', { get: () => Array.from(classes).join(' '), set: (v) => { classes.clear(); String(v || '').split(/\\s+/).filter(Boolean).forEach((k) => classes.add(k)); } });\n"
        "  return el;\n"
        "}\n"
    )


class TestStep2Session5MarkupAndBudgets(unittest.TestCase):
    """Static markup, CSS, and modularity budget checks for Step 2."""

    def test_live_html_and_scripts_include_dvr_layout_and_controls(self) -> None:
        live_html = (STATIC / "partials" / "tabs" / "live.html").read_text(encoding="utf-8")
        scripts_html = (STATIC / "partials" / "scripts_dvr_admin.html").read_text(encoding="utf-8")
        for el_id in [
            "live-stream-pane", "live-dvr-pane", "live-dvr-hud-badge",
            "btn-live-dvr-pause", "btn-live-dvr-open-studio",
            "live-dvr-layout-switcher", "btn-live-dvr-swap", "btn-live-dvr-preview-toggle",
        ]:
            self.assertIn(f'id="{el_id}"', live_html)
        self.assertIn("/static/js/live_dvr_layout.js", scripts_html)
        self.assertIn("/static/js/live_title_quick_edit.js", scripts_html)

    def test_css_hidden_rules_and_line_budgets(self) -> None:
        dvr_css = (STATIC / "css" / "live_dvr.css").read_text(encoding="utf-8")
        trunc_css = (STATIC / "css" / "text_truncation.css").read_text(encoding="utf-8")
        self.assertNotIn("!important", dvr_css)
        self.assertNotIn("!important", trunc_css)
        for sel in [".live-dvr-pane[hidden]", ".live-dvr-hud-badge[hidden]", ".live-dvr-layout-switcher[hidden]", ".live-dvr-ctrl-btn[hidden]"]:
            self.assertIn(sel, dvr_css)
        self.assertIn(".video-card:fullscreen #video-wrapper[data-dvr-layout=\"split\"]", dvr_css)
        self.assertIn(".truncate-popover-edit-btn[hidden]", trunc_css)
        self.assertLess(len((STATIC / "index.html").read_text(encoding="utf-8").splitlines()), 180)
        self.assertLess(len((STATIC / "partials" / "tabs" / "live.html").read_text(encoding="utf-8").splitlines()), 220)
        self.assertLessEqual(len((STATIC / "studio.js").read_text(encoding="utf-8").splitlines()), 350)
        self.assertLessEqual(len((JS / "live_dvr_scrubber.js").read_text(encoding="utf-8").splitlines()), 349)


@unittest.skipUnless(shutil.which("node"), "Node.js required for JS VM tests")
class TestStep2Session5BehaviorVM(unittest.TestCase):
    """Node VM tests for DVR layouts, Pause/Studio jump, Studio cancel, and Title edit pencil."""

    def test_dvr_pip_default_split_single_hud_pause_and_studio(self) -> None:
        script = (
            "const fs = require('fs'), vm = require('vm');\n" + _dom_stub_js()
            + "const ids = ['video-wrapper','live-stream-pane','live-dvr-pane','live-stream-img','live-dvr-video','live-dvr-hud-badge','live-dvr-scrubber-bar','live-dvr-slider','live-dvr-time-label','live-dvr-mode-badge','btn-live-dvr-jump-live','btn-live-dvr-pause','btn-live-dvr-open-studio','live-dvr-layout-switcher','btn-live-dvr-swap','btn-live-dvr-preview-toggle'];\n"
            "const els = Object.fromEntries(ids.map((id) => [id, mkEl(id, id.includes('video') ? 'video' : 'div')]));\n"
            "const modeBtns = ['single', 'pip', 'split'].map((m) => { const b = mkEl('', 'button'); b.setAttribute('data-dvr-mode', m); return b; });\n"
            "const studioCalls = [], resizeCalls = [];\n"
            "const doc = { readyState: 'complete', getElementById: (id) => els[id] || null, querySelectorAll: (s) => s === '.live-dvr-mode-btn' ? modeBtns : [], addEventListener() {} };\n"
            "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, Promise, setTimeout, clearTimeout, InteractiveCanvas: { resize: () => resizeCalls.push(1) }, CameraRecording: { openInVideoStudio: (f) => studioCalls.push(f) }, DvrMsePlayer: { create: () => { let att = false, u = ''; return { attach(url) { att = true; u = url; return { ok: true }; }, detach() { att = false; }, seekTo() {}, getState: () => ({ attached: att, playlistUrl: u }) }; } } };\n"
            "sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_dvr_layout.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_dvr_scrubber.js'))}, 'utf8'), sb);\n"
            "sb.LiveDvrScrubber.onTelemetry({ camera_id: 'cam_1', dvr: { active: true, dvr_id: 'd1', filename: 'rec_1.mp4', playlist_url: '/api/dvr/d1/hls/index.m3u8', window_start_sec: 0, window_end_sec: 30 } });\n"
            "sb.LiveDvrScrubber.handleSliderInput(40);\n"
            "const pip = { layout: els['video-wrapper'].getAttribute('data-dvr-layout'), primary: els['video-wrapper'].getAttribute('data-dvr-primary'), hudHidden: els['live-dvr-hud-badge'].hidden, liveHidden: els['live-stream-pane'].hidden, dvrHidden: els['live-dvr-pane'].hidden };\n"
            "els['btn-live-dvr-swap'].emit('click');\n"
            "const swapped = { primary: els['video-wrapper'].getAttribute('data-dvr-primary'), hudHidden: els['live-dvr-hud-badge'].hidden };\n"
            "els['btn-live-dvr-preview-toggle'].emit('click');\n"
            "const noPrev = { dvrHidden: els['live-dvr-pane'].hidden };\n"
            "modeBtns[2].emit('click');\n"
            "const split = { layout: els['video-wrapper'].getAttribute('data-dvr-layout'), liveHidden: els['live-stream-pane'].hidden, dvrHidden: els['live-dvr-pane'].hidden, hudHidden: els['live-dvr-hud-badge'].hidden };\n"
            "modeBtns[0].emit('click');\n"
            "const single = { layout: els['video-wrapper'].getAttribute('data-dvr-layout'), liveHidden: els['live-stream-pane'].hidden, imgHidden: els['live-stream-img'].hidden };\n"
            "els['btn-live-dvr-pause'].emit('click');\n"
            "const paused = { vidPaused: els['live-dvr-video'].paused, pressed: els['btn-live-dvr-pause'].getAttribute('aria-pressed') };\n"
            "els['btn-live-dvr-open-studio'].emit('click');\n"
            "sb.LiveDvrScrubber.jumpToLive();\n"
            "const liveEnd = { layout: els['video-wrapper'].getAttribute('data-dvr-layout'), dvrHidden: els['live-dvr-pane'].hidden, hudHidden: els['live-dvr-hud-badge'].hidden };\n"
            "process.stdout.write(JSON.stringify({ pip, swapped, noPrev, split, single, paused, studioCalls, liveEnd, resizes: resizeCalls.length }));\n"
        )
        out = _run_node(script)
        self.assertEqual(out["pip"], {"layout": "pip", "primary": "dvr", "hudHidden": False, "liveHidden": False, "dvrHidden": False})
        self.assertEqual(out["swapped"], {"primary": "live", "hudHidden": True})
        self.assertTrue(out["noPrev"]["dvrHidden"])
        self.assertEqual(out["split"], {"layout": "split", "liveHidden": False, "dvrHidden": False, "hudHidden": False})
        self.assertEqual(out["single"], {"layout": "single", "liveHidden": True, "imgHidden": True})
        self.assertEqual(out["paused"], {"vidPaused": True, "pressed": "true"})
        self.assertEqual(out["studioCalls"], ["rec_1.mp4"])
        self.assertEqual(out["liveEnd"], {"layout": None, "dvrHidden": True, "hudHidden": True})
        self.assertGreater(out["resizes"], 0)

    def test_studio_tool_click_toggle_and_escape_cancel_respects_modals(self) -> None:
        script = (
            "const fs = require('fs'), vm = require('vm');\n"
            + _dom_stub_js()
            + "const modal = mkEl('modal-studio-zone'); modal.style.display = 'none';\n"
            "let mode = 'idle'; const keyListeners = [];\n"
            "const doc = { readyState: 'complete', querySelectorAll: (s) => (s.includes('.modal') ? [modal] : []) };\n"
            "const win = { addEventListener: (ev, fn) => { if (ev === 'keydown') keyListeners.push(fn); } };\n"
            "const sb = { window: win, document: doc, Math, console };\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'studio_shape_editor.js'))}, 'utf8'), sb);\n"
            "win.StudioShapeEditor.init(() => ({ mode }), { setMode: (m) => { mode = m; }, drawOverlay() {} });\n"
            "mode = 'draw_tripwire'; modal.style.display = 'flex';\n"
            "keyListeners.forEach((fn) => fn({ key: 'Escape' }));\n"
            "const withModal = mode;\n"
            "modal.style.display = 'none';\n"
            "keyListeners.forEach((fn) => fn({ key: 'Escape' }));\n"
            "const afterEsc = mode;\n"
            f"const studioSrc = fs.readFileSync({json.dumps(str(STATIC / 'studio.js'))}, 'utf8');\n"
            "const hasToggle = studioSrc.includes(\"studioState.mode === 'draw_zone' ? 'idle' : 'draw_zone'\");\n"
            "process.stdout.write(JSON.stringify({ withModal, afterEsc, hasToggle }));\n"
        )
        out = _run_node(script)
        self.assertEqual(out["withModal"], "draw_tripwire")
        self.assertEqual(out["afterEsc"], "idle")
        self.assertTrue(out["hasToggle"])

    def test_live_title_quick_edit_popover_button(self) -> None:
        script = (
            "const fs = require('fs'), vm = require('vm');\n"
            + _dom_stub_js()
            + "const titleEl = mkEl('video-stream-title', 'span'); titleEl.textContent = 'Camera Feed: Very Long Front Gate Camera';\n"
            "const otherEl = mkEl('some-other-badge', 'span'); otherEl.textContent = 'Other text';\n"
            "const camSel = mkEl('active-camera-select', 'select'); camSel.value = 'cam_front';\n"
            "const pop = mkEl('text-truncation-popover'), hdr = mkEl('', 'div'), pTitle = mkEl('', 'span'), pBody = mkEl('', 'div'), copyBtn = mkEl('', 'button');\n"
            "pTitle.className = 'truncate-popover-title'; pBody.className = 'truncate-popover-body'; copyBtn.className = 'truncate-popover-copy-btn'; hdr.className = 'truncate-popover-header';\n"
            "hdr.appendChild(pTitle); hdr.appendChild(copyBtn); pop.appendChild(hdr); pop.appendChild(pBody);\n"
            "pop.querySelector = (s) => ({ '.truncate-popover-header': hdr, '.truncate-popover-title': pTitle, '.truncate-popover-body': pBody, '.truncate-popover-copy-btn': copyBtn }[s] || null);\n"
            "const els = { 'video-stream-title': titleEl, 'active-camera-select': camSel, 'text-truncation-popover': pop };\n"
            "const created = {}; const edited = [];\n"
            "const doc = { readyState: 'complete', body: mkEl('body'), getElementById: (id) => els[id] || created[id] || null, createElement: (tag) => { const e = mkEl('', tag); const origDesc = Object.getOwnPropertyDescriptor(e, 'id'); Object.defineProperty(e, 'id', { set(v) { e._id = v; created[v] = e; }, get() { return e._id || ''; } }); return e; }, querySelectorAll: () => [], addEventListener() {} };\n"
            "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, setTimeout, clearTimeout, CameraManager: { editCamera: (id) => edited.push(id) } };\n"
            "sb.window = sb; sb.self = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'text_truncation_manager.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_title_quick_edit.js'))}, 'utf8'), sb);\n"
            "sb.TextTruncationManager.showPopover(titleEl, titleEl.textContent, 'Camera Feed');\n"
            "const onTitleHidden = created['btn-live-title-edit-camera']?.hidden;\n"
            "created['btn-live-title-edit-camera']?.emit('click');\n"
            "const popVisibleAfterClick = pop.classList.contains('visible');\n"
            "sb.TextTruncationManager.showPopover(otherEl, otherEl.textContent, 'Details');\n"
            "const onOtherHidden = created['btn-live-title-edit-camera']?.hidden;\n"
            "process.stdout.write(JSON.stringify({ onTitleHidden, edited, popVisibleAfterClick, onOtherHidden }));\n"
        )
        out = _run_node(script)
        self.assertFalse(out["onTitleHidden"])
        self.assertEqual(out["edited"], ["cam_front"])
        self.assertFalse(out["popVisibleAfterClick"])
        self.assertTrue(out["onOtherHidden"])

    def test_pip_inline_style_cleared_and_preview_hub_visibility_synced(self) -> None:
        script = (
            "const fs = require('fs'), vm = require('vm');\n" + _dom_stub_js()
            + "const ids = ['video-wrapper','live-stream-pane','live-dvr-pane','live-stream-img','live-dvr-video','live-dvr-hud-badge','live-dvr-layout-switcher','btn-live-dvr-swap','btn-live-dvr-preview-toggle','active-camera-select'];\n"
            "const els = Object.fromEntries(ids.map((id) => [id, mkEl(id, 'div')]));\n"
            "els['active-camera-select'].value = 'cam_1';\n"
            "const doc = { readyState: 'complete', getElementById: (id) => els[id] || null, querySelectorAll: () => [], addEventListener() {} };\n"
            "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, setTimeout, clearTimeout, InteractiveCanvas: { resize() {} } };\n"
            "sb.window = sb;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'hud_hub_manager.js'))}, 'utf8'), sb);\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_dvr_layout.js'))}, 'utf8'), sb);\n"
            "const pos = (id) => { const s = els[id].style; return [s.left || '', s.top || '', s.right || '', s.bottom || '']; };\n"
            "sb.LiveDvrLayout.applyTimeshift(true);\n"
            "sb.HudHubManager.setHubs('cam_1', { preview_hub: { x: 0.25, y: 0.3, visible: true } });\n"
            "const pip1 = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane'), liveHidden: els['live-stream-pane'].hidden };\n"
            "sb.LiveDvrLayout.swapPrimary();\n"
            "const swapped = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane') };\n"
            "sb.HudHubManager.setHubs('cam_1', { preview_hub: { x: 0.25, y: 0.3, visible: false } });\n"
            "sb.LiveDvrLayout.swapPrimary();\n"
            "const hiddenSwap = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane'), liveHidden: els['live-stream-pane'].hidden };\n"
            "sb.LiveDvrLayout.setMode('split');\n"
            "const split = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane') };\n"
            "sb.LiveDvrLayout.setMode('single');\n"
            "const single = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane') };\n"
            "sb.LiveDvrLayout.setMode('pip');\n"
            "sb.LiveDvrLayout.applyTimeshift(false);\n"
            "const liveOnly = { live: pos('live-stream-pane'), dvr: pos('live-dvr-pane') };\n"
            "process.stdout.write(JSON.stringify({ pip1, swapped, hiddenSwap, split, single, liveOnly }));\n"
        )
        out = _run_node(script)
        empty = ["", "", "", ""]
        self.assertEqual(out["pip1"], {"live": ["25%", "30%", "auto", "auto"], "dvr": empty, "liveHidden": False})
        self.assertEqual(out["swapped"], {"live": empty, "dvr": ["25%", "30%", "auto", "auto"]})
        self.assertEqual(out["hiddenSwap"], {"live": ["25%", "30%", "auto", "auto"], "dvr": empty, "liveHidden": False})
        self.assertEqual(out["split"], {"live": empty, "dvr": empty})
        self.assertEqual(out["single"], {"live": empty, "dvr": empty})
        self.assertEqual(out["liveOnly"], {"live": empty, "dvr": empty})

    def test_obs183_scrubber_resets_when_switching_or_offline(self) -> None:
        """OBS-183: switching away from a seekable video or offline camera hides #live-dvr-scrubber-bar."""
        script = (
            "const fs = require('fs'), vm = require('vm');\n" + _dom_stub_js()
            + "const ids = ['live-stream-img','live-dvr-video','live-dvr-scrubber-bar','live-dvr-slider','live-dvr-time-label','live-dvr-mode-badge','btn-live-dvr-jump-live','btn-live-dvr-pause','btn-live-dvr-open-studio','tab-live','live-stream-status-badge','live-stream-status-text'];\n"
            + "const els = Object.fromEntries(ids.map((id) => [id, mkEl(id, id === 'live-stream-img' ? 'img' : 'div')]));\n"
            + "els['tab-live'].classList.add('active');\n"
            + "const cams = [{ id: 'vid_1', status: 'online' }, { id: 'cam_live', status: 'online' }, { id: 'cam_off', status: 'offline' }];\n"
            + "const doc = { readyState: 'complete', getElementById: (id) => els[id] || null, querySelectorAll: () => [], addEventListener() {} };\n"
            + "const sb = { window: {}, document: doc, console, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, setTimeout, clearTimeout, encodeURIComponent, CameraManager: { getActiveCameras: () => cams } };\n"
            + "sb.window = sb;\n"
            + f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_dvr_scrubber.js'))}, 'utf8'), sb);\n"
            + f"vm.runInNewContext(fs.readFileSync({json.dumps(str(JS / 'live_player.js'))}, 'utf8'), sb);\n"
            + "sb.LiveDvrScrubber.onTelemetry({ camera_id: 'vid_1', is_seekable: true, media_duration_s: 42, media_offset_sec: 10 });\n"
            + "const onVid = { hidden: els['live-dvr-scrubber-bar'].hidden, mode: sb.LiveDvrScrubber.getState().mode };\n"
            + "sb.LivePlayer.attachLiveStream(els['live-stream-img'], 'cam_live', true);\n"
            + "const onLiveSwitch = { hidden: els['live-dvr-scrubber-bar'].hidden, mode: sb.LiveDvrScrubber.getState().mode, cam: sb.LiveDvrScrubber.getState().cameraId };\n"
            + "sb.LiveDvrScrubber.onTelemetry({ camera_id: 'vid_1', is_seekable: true, media_duration_s: 42, media_offset_sec: 5 });\n"
            + "sb.LivePlayer.attachLiveStream(els['live-stream-img'], 'cam_off', true);\n"
            + "const onOffline = { hidden: els['live-dvr-scrubber-bar'].hidden, mode: sb.LiveDvrScrubber.getState().mode };\n"
            + "process.stdout.write(JSON.stringify({ onVid, onLiveSwitch, onOffline }));\n"
        )
        out = _run_node(script)
        self.assertEqual(out["onVid"], {"hidden": False, "mode": "video_seek"})
        self.assertEqual(out["onLiveSwitch"], {"hidden": True, "mode": "hidden", "cam": "cam_live"})
        self.assertEqual(out["onOffline"], {"hidden": True, "mode": "hidden"})


if __name__ == "__main__":
    unittest.main()
