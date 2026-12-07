"""Milestone 3 Node VM regression tests: cross-tab seek, timeline filters, analytics View & recording reload."""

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
        "const byId = new Map(); const winListeners = {};\n"
        "const makeEl = (id, tag = 'div', extra = {}) => {\n"
        "  const el = {\n"
        "    id, tagName: tag.toUpperCase(), style: {}, dataset: {}, children: [], options: [],\n"
        "    hidden: false, value: '', textContent: '', innerHTML: '', src: '', _attrs: {},\n"
        "    classList: { _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); }, contains(c) { return this._s.has(c); }, toggle(c, f) { f ? this._s.add(c) : this._s.delete(c); } },\n"
        "    _listeners: {}, addEventListener(e, fn) { (this._listeners[e] ||= []).push(fn); },\n"
        "    dispatch(e, ev = {}) { (this._listeners[e] || []).forEach((fn) => fn(ev)); },\n"
        "    getAttribute(k) { return this._attrs[k] ?? null; }, setAttribute(k, v) { this._attrs[k] = String(v); },\n"
        "    removeAttribute(k) { delete this._attrs[k]; },\n"
        "    appendChild(c) { c.parentElement = this; this.children.push(c); return c; },\n"
        "    querySelector() { return null; }, querySelectorAll() { return []; }, ...extra,\n"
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
        "const bodyEl = makeEl('__body', 'body');\n"
        "const doc = {\n"
        "  readyState: 'complete', body: bodyEl,\n"
        "  getElementById: (id) => byId.get(id) || null,\n"
        "  querySelector: () => null, querySelectorAll: () => [],\n"
        "  addEventListener: () => {}, createElement: (tag) => makeEl('', tag),\n"
        "};\n"
        "class CustomEvent { constructor(t, o = {}) { this.type = t; this.detail = o.detail; } }\n"
        "const sb = {\n"
        "  document: doc, console, Date, Math, Number, String, Boolean, Array, Object, JSON, Map, Set, Promise,\n"
        "  encodeURIComponent, decodeURIComponent, URLSearchParams, CustomEvent,\n"
        "  CSS: { escape: (s) => String(s) },\n"
        "  setTimeout: (fn) => { fn(); return 1; }, clearTimeout: () => {},\n"
        "  setInterval: () => 1, clearInterval: () => {},\n"
        "  localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },\n"
        "  location: { hash: '#live', pathname: '/', search: '' },\n"
        "  history: { replaceState: () => {} },\n"
        "  fetch: async () => ({ ok: true, json: async () => [] }),\n"
        "  addEventListener: (e, fn) => { (winListeners[e] ||= []).push(fn); },\n"
        "  dispatchEvent: (ev) => { (winListeners[ev.type] || []).forEach((fn) => fn(ev)); return true; },\n"
        "  makeEl, byId, winListeners,\n"
        "};\n"
        "sb.window = sb; sb.globalThis = sb;\n"
        "const ctx = vm.createContext(sb);\n"
        f"for (const p of {paths_json}) {{ vm.runInContext(fs.readFileSync(p, 'utf8'), ctx, {{ filename: p }}); }}\n"
        "Promise.resolve().then(async () => {\n"
        f"  const __res = await vm.runInContext({json.dumps('(async () => {' + body + '})()')}, ctx);\n"
        "  process.stdout.write(JSON.stringify(__res));\n"
        "}).catch((err) => { console.error(err); process.exit(1); });\n"
    )
    proc = subprocess.run(["node"], input=harness, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout)


class TestStep1Session3SeekAndRouting(unittest.TestCase):
    """Verify Milestone 3 fixes for OBS-059/060/064/067/072/096."""

    def test_seek_waits_for_loadedmetadata_pauses_and_avoids_double_load(self) -> None:
        res = _run_node_vm(
            [JS_DIR / "scrubber_library_bridge.js"],
            """
            const btnPlay = makeEl('scrubber-btn-play', 'button');
            btnPlay.textContent = '⏸ Pause';
            let pauseCount = 0; let loadCalls = 0; let overlayRenders = 0;
            window.ScrubberOverlay = { render: () => { overlayRenders += 1; }, loadDetections: () => {} };
            const player = makeEl('scrubber-video-player', 'video', {
              readyState: 0, duration: NaN, currentTime: 0, paused: false,
              pause() { this.paused = true; pauseCount += 1; },
            });
            let currentFn = 'clip_a.mp4';
            const ctx = {
              getCurrentFilename: () => currentFn,
              videoPlayer: player,
              loadVideoIntoPlayer: () => { loadCalls += 1; },
              updateTimeline: () => {},
            };
            window.ScrubberLibraryBridge.handleSeekRequest(
              { detail: { filename: 'clip_a.mp4', offsetSec: 12.5, runId: 'run_42' } }, ctx
            );
            const hasBefore = window.ScrubberLibraryBridge.hasPendingSeek('clip_a.mp4');
            player.readyState = 1; player.duration = 60.0;
            player.dispatch('loadedmetadata');
            const hasAfter = window.ScrubberLibraryBridge.hasPendingSeek('clip_a.mp4');
            player.dispatch('seeked');
            return {
              loadCalls, pauseCount, hasBefore, hasAfter,
              currentTime: player.currentTime, btnText: btnPlay.textContent, overlayRenders,
            };
            """,
        )
        self.assertEqual(res["loadCalls"], 0)
        self.assertGreaterEqual(res["pauseCount"], 1)
        self.assertTrue(res["hasBefore"])
        self.assertFalse(res["hasAfter"])
        self.assertAlmostEqual(res["currentTime"], 12.5, places=2)
        self.assertEqual(res["btnText"], "▶ Play")
        self.assertGreaterEqual(res["overlayRenders"], 2)

    def test_timeline_links_routes_via_app_navigate_and_skips_autoload(self) -> None:
        res = _run_node_vm(
            [JS_DIR / "video_timeline_links.js", JS_DIR / "app_navigation.js"],
            """
            const navCalls = [];
            window.App = { navigate: (tab, ref) => navCalls.push({ tab, ref }) };
            const html = window.VideoTimelineLinks.buildSeekInStudioButtonHtml('clip_b.mp4', 9.25, 'run_7');
            const btn = makeEl('', 'button');
            btn.setAttribute('data-video-filename', 'clip_b.mp4');
            btn.setAttribute('data-offset-sec', '9.25');
            btn.setAttribute('data-run-id', 'run_7');
            window.VideoTimelineLinks.seekFromButton(btn);
            const loadListOpts = []; const loadedVideos = []; const seekEvents = [];
            window.addEventListener('video-seek-request', (e) => seekEvents.push(e.detail));
            window.VideoScrubber = {
              loadVideosList: async (o) => { loadListOpts.push(o); return []; },
              getCurrentFilename: () => null,
              loadVideoIntoPlayer: (u, fn) => loadedVideos.push({ u, fn }),
              loadDetections: () => {},
            };
            window.switchTab = () => {};
            window.fetch = async () => ({ ok: true, json: async () => [{ filename: 'clip_b.mp4', video_url: '/videos/clip_b.mp4', web_compatible: true, codec: 'h264' }] });
            await window.AppNavigation.navigate('tab-videos', navCalls[0].ref);
            return { htmlHasRun: html.includes('data-run-id="run_7"'), navCalls, loadListOpts, loadedVideos, seekEvents };
            """,
        )
        self.assertTrue(res["htmlHasRun"])
        self.assertEqual(res["navCalls"][0]["tab"], "tab-videos")
        self.assertEqual(res["navCalls"][0]["ref"]["mediaOffsetSec"], 9.25)
        self.assertEqual(res["navCalls"][0]["ref"]["runId"], "run_7")
        self.assertTrue(res["loadListOpts"][0]["skipAutoLoad"])
        self.assertEqual(res["loadedVideos"][0]["fn"], "clip_b.mp4")
        self.assertEqual(res["seekEvents"][0]["offsetSec"], 9.25)

    def test_timeline_filter_persistence_across_tab_switches_until_reset(self) -> None:
        res = _run_node_vm(
            [JS_DIR / "timeline_filter_helpers.js", JS_DIR / "gallery_timeline.js"],
            """
            const entSel = makeEl('timeline-entity-select', 'select');
            const zoneSel = makeEl('timeline-zone-select', 'select');
            const srcSel = makeEl('timeline-source-select', 'select');
            entSel.value = 'ent_42'; zoneSel.value = 'Entrance'; srcSel.value = 'cam_01';
            window.fetch = async (url) => {
              if (url === '/entities') return { ok: true, json: async () => [{ id: 'ent_42', name: 'Alice', category: 'person' }] };
              if (url === '/zones') return { ok: true, json: async () => [{ name: 'Entrance' }] };
              if (url === '/sightings/sources') return { ok: true, json: async () => [{ source: 'cam_01', count: 3 }] };
              return { ok: true, json: async () => ({ items: [], total: 0 }) };
            };
            await window.GalleryTimeline.loadTimelineFilters();
            const afterReload = { ent: entSel.value, zone: zoneSel.value, src: srcSel.value };
            window.TimelineView.resetFilters();
            const afterReset = { ent: entSel.value, zone: zoneSel.value, src: srcSel.value };
            return { afterReload, afterReset };
            """,
        )
        self.assertEqual(res["afterReload"], {"ent": "ent_42", "zone": "Entrance", "src": "cam_01"})
        self.assertEqual(res["afterReset"], {"ent": "", "zone": "", "src": ""})

    def test_background_job_view_routes_to_specific_video_and_run_id(self) -> None:
        res = _run_node_vm(
            [JS_DIR / "video_jobs_ui.js", JS_DIR / "video_batch.js"],
            """
            const navCalls = []; const toasts = []; let viewBtn = null;
            window.App = { navigate: (tab, ref) => navCalls.push({ tab, ref }) };
            window.showToast = (title, msg, kind, actionLabel, onAction) => toasts.push({ title, actionLabel, onAction });
            const origCreate = document.createElement;
            document.createElement = (tag) => {
              const el = origCreate(tag);
              el.querySelector = (sel) => {
                if (sel !== '.btn-view-background-job') return null;
                viewBtn = makeEl('', 'button');
                const fm = el.innerHTML.match(/data-filename="([^"]+)"/), rm = el.innerHTML.match(/data-run-id="([^"]*)"/);
                if (fm) viewBtn.setAttribute('data-filename', fm[1]);
                if (rm) viewBtn.setAttribute('data-run-id', rm[1]);
                return viewBtn;
              };
              return el;
            };
            window.VideoJobUI.updateBackgroundPill({
              currentViewedFilename: 'active.mp4',
              getAllActiveJobs: () => [
                { filename: 'first.mp4', job_type: 'analytics', progress: 30, updated_at: 100, run_id: 'run_1' },
                { filename: 'target.mp4', job_type: 'analytics', progress: 80, updated_at: 250, result: { run_id: 'run_2' } },
              ],
            });
            viewBtn.dispatch('click');
            window.dispatchEvent(new CustomEvent('video-job-event', {
              detail: { type: 'job-finished', data: { filename: 'done.mp4', job_type: 'analytics', status: 'completed', result: { run_id: 'run_9' } } },
            }));
            toasts[0]?.onAction?.();
            return { pillHtml: document.body.children[0]?.innerHTML || '', navCalls, toast: toasts[0] };
            """,
        )
        self.assertIn("target.mp4", res["pillHtml"])
        self.assertIn("(+1 more)", res["pillHtml"])
        self.assertEqual(res["navCalls"][0], {"tab": "tab-videos", "ref": {"kind": "video", "videoFilename": "target.mp4", "runId": "run_2"}})
        self.assertEqual((res["toast"]["title"], res["toast"]["actionLabel"]), ("Analytics Complete", "View"))
        self.assertEqual(res["navCalls"][1], {"tab": "tab-videos", "ref": {"kind": "video", "videoFilename": "done.mp4", "runId": "run_9"}})

    def test_recording_completion_refreshes_library_and_reloads_player_cache_busted(self) -> None:
        res = _run_node_vm(
            [JS_DIR / "video_library_refresh.js"],
            """
            let cacheCleared = 0; let jobsRefreshed = 0; let noticeHidden = 0;
            const listOpts = []; const reloaded = [];
            window.NavTabsManager = { clearFetchDedupCache: () => { cacheCleared += 1; } };
            window.VideoJobClient = { refreshActiveJobs: () => { jobsRefreshed += 1; } };
            window.VideoLibrary = { hideCodecNotice: () => { noticeHidden += 1; } };
            window.VideoScrubber = {
              getCurrentFilename: () => 'rec_01.mp4',
              getVideoPlayer: () => ({ error: { code: 4 } }),
              loadVideosList: async (opts) => {
                listOpts.push(opts);
                return [{ filename: 'rec_01.mp4', video_url: '/videos/rec_01.mp4', web_compatible: true, codec: 'h264' }];
              },
              loadVideoIntoPlayer: (url, fn, webCompat, codec, opts) => reloaded.push({ url, fn, webCompat, codec, opts }),
            };
            const out = await window.VideoLibraryRefresh.handleRecordingCompleted({ filename: 'rec_01.mp4' });
            return { cacheCleared, jobsRefreshed, noticeHidden, listOpts, reloaded, out };
            """,
        )
        self.assertEqual(res["cacheCleared"], 1)
        self.assertEqual(res["jobsRefreshed"], 1)
        self.assertEqual(res["noticeHidden"], 1)
        self.assertTrue(res["listOpts"][0]["forceRefresh"])
        self.assertTrue(res["out"]["reloadedPlayer"])
        self.assertIn("_r=", res["reloaded"][0]["url"])
        self.assertEqual(res["reloaded"][0]["fn"], "rec_01.mp4")

    def test_scripts_wiring_and_line_budgets(self) -> None:
        scripts_studio = (STATIC_DIR / "partials" / "scripts_studio.html").read_text(encoding="utf-8")
        index_lines = len((STATIC_DIR / "index.html").read_text(encoding="utf-8").splitlines())
        lib_lines = len((JS_DIR / "video_library.js").read_text(encoding="utf-8").splitlines())
        self.assertIn("/static/js/video_library_refresh.js", scripts_studio)
        self.assertLess(index_lines, 180)
        self.assertLessEqual(lib_lines, 471)


if __name__ == "__main__":
    unittest.main()
