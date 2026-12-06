"""Step 3 (Session 5) tests for Video Library metadata, filters/grouping/sort & marker timeline."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from dashboard.routers import videos as videos_router
from dashboard.services.video_library_metadata import (
    build_video_run_index,
    compute_transcode_root,
    enrich_video_entry,
    parse_camera_id_from_filename,
)
from intelligent_tracker.database import TrackerDB

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dashboard" / "static"
JS = STATIC / "js"


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _vm_dom_helper_js() -> str:
    return (
        "function mkEl(id, tag) {\n"
        "  const attrs = {}, listeners = {}, classes = new Set();\n"
        "  const el = {\n"
        "    id: id || '', tagName: (tag || 'DIV').toUpperCase(), style: {}, dataset: {}, children: [],\n"
        "    hidden: false, value: '', textContent: '', innerHTML: '', duration: 100, currentTime: 0,\n"
        "    classList: {\n"
        "      add: (...c) => c.forEach((k) => classes.add(k)),\n"
        "      remove: (...c) => c.forEach((k) => classes.delete(k)),\n"
        "      contains: (k) => classes.has(k),\n"
        "    },\n"
        "    setAttribute: (k, v) => { attrs[k] = String(v); }, getAttribute: (k) => (k in attrs ? attrs[k] : null),\n"
        "    appendChild: (c) => { c.parentElement = el; el.children.push(c); return c; },\n"
        "    querySelector: (s) => (s.startsWith('.') ? el.children.find((c) => c.classList.contains(s.slice(1))) || null : null),\n"
        "    querySelectorAll: (s) => {\n"
        "      if (s === '.scrubber-timeline-marker') {\n"
        "        const out = []; const re = /data-marker-idx=\"(\\d+)\"/g; let m;\n"
        "        while ((m = re.exec(el.innerHTML))) { out.push(mkEl('m_' + m[1], 'BUTTON')); out[out.length - 1].setAttribute('data-marker-idx', m[1]); }\n"
        "        el._markers = out; return out;\n"
        "      }\n"
        "      return [];\n"
        "    },\n"
        "    getBoundingClientRect: () => ({ left: 0, width: 200 }),\n"
        "    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },\n"
        "    emit: (ev, p = {}) => { (listeners[ev] || []).forEach((fn) => fn({ target: el, stopPropagation() {}, ...p })); },\n"
        "  };\n"
        "  Object.defineProperty(el, 'className', { get: () => Array.from(classes).join(' '), set: (v) => { classes.clear(); String(v || '').split(/\\s+/).filter(Boolean).forEach((k) => classes.add(k)); } });\n"
        "  return el;\n"
        "}\n"
    )


class TestStep3Session5BackendMetadata(unittest.TestCase):
    """Backend metadata extraction and GET /api/videos enrichment tests."""

    def test_transcode_root_and_camera_id_parsing(self) -> None:
        self.assertEqual(compute_transcode_root("cam_01_20261203_120000_abcdef.mp4"), "cam_01_20261203_120000_abcdef")
        self.assertEqual(compute_transcode_root("cam_01_20261203_120000_abcdef_h264.mp4"), "cam_01_20261203_120000_abcdef")
        self.assertEqual(compute_transcode_root("clip_h264.mp4"), "clip")
        self.assertEqual(parse_camera_id_from_filename("cam_front_20261203_120000_a1b2c3_h264.mp4"), "cam_front")
        self.assertIsNone(parse_camera_id_from_filename("uploaded_demo.mp4"))

    def test_build_run_index_and_enrich_video_entry(self) -> None:
        self.assertEqual(build_video_run_index(None), {})
        with tempfile.TemporaryDirectory() as tmpdir:
            db = TrackerDB(db_path=os.path.join(tmpdir, "tracker.db"))
            try:
                db.save_video_run(
                    video_filename="cam_02_20261203_093000_abc123.mp4",
                    report={"camera_id": "cam_02", "entities": []},
                    run_type="live_capture",
                    started_at=1700000000.0,
                )
                db.save_video_run(
                    video_filename="cam_02_20261203_093000_abc123_h264.mp4",
                    report={"entities": []},
                    run_type="batch",
                )
                idx = build_video_run_index(db)
                enriched = enrich_video_entry({"filename": "cam_02_20261203_093000_abc123_h264.mp4"}, idx)
                self.assertEqual(enriched["camera_id"], "cam_02")
                self.assertEqual(enriched["source_type"], "live_capture")
                self.assertEqual(enriched["transcode_root"], "cam_02_20261203_093000_abc123")
                self.assertTrue(enriched["has_analytics"])
                self.assertEqual(enriched["run_count"], 2)
                self.assertEqual(enriched["recorded_at"], 1700000000.0)
            finally:
                db.close()

    def test_list_videos_enriches_with_temp_db_and_supports_zero_arg(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vid = Path(tmpdir) / "cam_01_20261203_100000_deadbf.mp4"
            vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            up = Path(tmpdir) / "uploaded.mp4"
            up.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            db = TrackerDB(db_path=os.path.join(tmpdir, "tracker.db"))
            try:
                db.save_video_run(video_filename="uploaded.mp4", report={"entities": []}, run_type="batch")
                fake_probe = {"codec": "h264", "web_compatible": True, "width": 320, "height": 240, "duration": 4.0, "fps": 10.0}
                with (
                    patch("dashboard.routers.videos.VIDEOS_DIR", tmpdir),
                    patch("dashboard.routers.videos.VideoTranscodeService.probe_video", return_value=fake_probe),
                ):
                    items = asyncio.run(videos_router.list_videos(db=db))
                    by_name = {i["filename"]: i for i in items}
                    self.assertEqual(by_name[vid.name]["source_type"], "live_capture")
                    self.assertEqual(by_name[vid.name]["camera_id"], "cam_01")
                    self.assertEqual(by_name["uploaded.mp4"]["source_type"], "uploaded")
                    self.assertTrue(by_name["uploaded.mp4"]["has_analytics"])
                    direct = asyncio.run(videos_router.list_videos())
                    self.assertEqual(len(direct), 2)
            finally:
                db.close()


class TestStep3Session5BudgetsAndMarkup(unittest.TestCase):
    """Markup, CSS [hidden] contract, and near-cap file preservation checks."""

    def test_near_cap_files_unchanged_and_markup_present(self) -> None:
        videos_html = (STATIC / "partials" / "tabs" / "videos.html").read_text(encoding="utf-8")
        scripts_html = (STATIC / "partials" / "scripts_dvr_admin.html").read_text(encoding="utf-8")
        css_text = (STATIC / "css" / "video_library_and_markers.css").read_text(encoding="utf-8")
        for el_id in [
            "video-library-count", "video-library-controls", "video-filter-search",
            "video-filter-source", "video-filter-camera", "video-filter-date",
            "video-group-by", "video-sort-by", "btn-video-filters-reset",
        ]:
            self.assertIn(f'id="{el_id}"', videos_html)
        for asset in ["video_library_and_markers.css", "video_library_filters.js", "scrubber_timeline_markers.js"]:
            self.assertIn(asset, scripts_html)
        self.assertNotIn("!important", css_text)
        self.assertIn("#btn-video-filters-reset[hidden]", css_text)
        self.assertIn(".scrubber-marker-popover[hidden]", css_text)
        self.assertLess(len((STATIC / "index.html").read_text(encoding="utf-8").splitlines()), 180)
        self.assertEqual(len((JS / "video_library.js").read_text(encoding="utf-8").splitlines()), 471)
        self.assertEqual(len((JS / "scrubber_library_bridge.js").read_text(encoding="utf-8").splitlines()), 347)
        self.assertEqual(len((JS / "scrubber_overlay.js").read_text(encoding="utf-8").splitlines()), 344)
        self.assertEqual(len((JS / "overlay_layers.js").read_text(encoding="utf-8").splitlines()), 346)


def _filters_vm_script() -> str:
    return (
        "const fs = require('fs'), vm = require('vm');\n"
        + _vm_dom_helper_js()
        + "const ids = ['video-filter-search','video-filter-source','video-filter-camera','video-filter-date','video-group-by','video-sort-by','btn-video-filters-reset','video-library-count','video-recordings-list'];\n"
        "const els = Object.fromEntries(ids.map((i) => [i, mkEl(i)]));\n"
        "let activeMarked = null;\n"
        "const files = [\n"
        "  { filename: 'cam_01_20261203_100000_aa.mp4', camera_id: 'cam_01', source_type: 'live_capture', transcode_root: 'cam_01_20261203_100000_aa', recorded_at: 1700000050, size_bytes: 200, duration: 15, has_analytics: true, run_count: 2 },\n"
        "  { filename: 'cam_01_20261203_100000_aa_h264.mp4', camera_id: 'cam_01', source_type: 'live_capture', transcode_root: 'cam_01_20261203_100000_aa', recorded_at: 1700000050, size_bytes: 120, duration: 15, has_analytics: true, run_count: 2 },\n"
        "  { filename: 'demo_upload.mp4', camera_id: null, source_type: 'uploaded', transcode_root: 'demo_upload', modified: 1700086400, size_bytes: 500, duration: 40, has_analytics: false, run_count: 0 },\n"
        "];\n"
        "const sandbox = { window: {}, document: { readyState: 'complete', getElementById: (id) => els[id] || null } };\n"
        "sandbox.window = sandbox; sandbox.globalThis = sandbox;\n"
        "sandbox.VideoLibrary = { renderVideoFileCard: (f) => `<div class=\"card\">${f.filename}<div class=\"video-file-actions\"></div></div>`, setActiveVideoCard: (fn) => { activeMarked = fn; } };\n"
        "sandbox.ScrubberLibraryBridge = { loadVideosList: async () => files, bindVideoCardActions: () => {} };\n"
        "vm.runInNewContext(fs.readFileSync('dashboard/static/js/video_library_filters.js', 'utf8'), sandbox);\n"
        "(async () => {\n"
        "  await sandbox.ScrubberLibraryBridge.loadVideosList({ videoFilesList: els['video-recordings-list'], getCurrentFilename: () => 'demo_upload.mp4', loadVideoIntoPlayer: () => {}, reloadList: () => {} });\n"
        "  const rootHtml = els['video-recordings-list'].innerHTML;\n"
        "  const liveOnly = sandbox.VideoLibraryFilters.setState({ source: 'live_capture', camera: 'cam_01' });\n"
        "  const bySize = sandbox.VideoLibraryFilters.sortVideos(files, 'size_desc').map((f) => f.filename);\n"
        "  const byCam = sandbox.VideoLibraryFilters.groupVideos(files, 'camera');\n"
        "  const dateStr = sandbox.VideoLibraryFilters.formatLocalDateKey(1700086400);\n"
        "  const byDate = sandbox.VideoLibraryFilters.setState({ source: 'all', camera: 'all', date: dateStr });\n"
        "  sandbox.VideoLibraryFilters.reset();\n"
        "  console.log(JSON.stringify({\n"
        "    hasGroupDetails: rootHtml.includes('<details class=\"video-group-section\"'),\n"
        "    hasMetaBadges: rootHtml.includes('video-meta-badge-indexed'),\n"
        "    liveCount: liveOnly.length, bySize0: bySize[0], camGroups: byCam.length,\n"
        "    dateMatch: byDate.map((f) => f.filename), resetHidden: els['btn-video-filters-reset'].hidden,\n"
        "    activeMarked, countAfterReset: els['video-library-count'].textContent,\n"
        "  }));\n"
        "})();\n"
    )


@unittest.skipUnless(shutil.which("node"), "Node.js required for JS VM tests")
class TestStep3Session5BehaviorVM(unittest.TestCase):
    """Node VM tests for VideoLibraryFilters and ScrubberTimelineMarkers."""

    def test_video_library_filters_grouping_and_sorting_vm(self) -> None:
        res = _run_node(_filters_vm_script())
        self.assertTrue(res["hasGroupDetails"])
        self.assertTrue(res["hasMetaBadges"])
        self.assertEqual(res["liveCount"], 2)
        self.assertEqual(res["bySize0"], "demo_upload.mp4")
        self.assertEqual(res["camGroups"], 2)
        self.assertEqual(res["dateMatch"], ["demo_upload.mp4"])
        self.assertTrue(res["resetHidden"])
        self.assertEqual(res["activeMarked"], "demo_upload.mp4")
        self.assertEqual(res["countAfterReset"], "3")

    def test_scrubber_timeline_markers_filtering_popover_and_seek_vm(self) -> None:
        script = (
            "const fs = require('fs'), vm = require('vm');\n"
            + _vm_dom_helper_js()
            + "const wrap = mkEl('wrap'), ticks = mkEl('scrubber-timeline-ticks'), player = mkEl('scrubber-video-player', 'VIDEO');\n"
            "wrap.appendChild(ticks); ticks.parentElement = wrap;\n"
            "const seekEvents = []; let vis = { bboxes: true, tripwires: true, zones: true }; let activeIds = ['r1', 'r2'];\n"
            "const descs = [\n"
            "  { runId: 'r1', shortLabel: 'R1', palette: { stroke: '#06b6d4' }, run: { report: { entities: [{ entity: { name: 'Alice', category: 'person' }, first_seen_sec: 10, confidence: 0.92 }], tripwire_events: [{ media_offset_sec: 25, tripwire_name: 'Gate' }] } } },\n"
            "  { runId: 'r2', shortLabel: 'R2', palette: { stroke: '#f59e0b' }, run: { report: { alerts: [{ media_offset_sec: 50, event_type: 'restricted_zone', message: 'Vault Alarm' }] } } },\n"
            "];\n"
            "const sandbox = { window: {}, CustomEvent: class { constructor(t, i) { this.type = t; this.detail = i?.detail; } }, document: { readyState: 'complete', createElement: (t) => mkEl('', t), getElementById: (id) => ({ 'scrubber-timeline-ticks': ticks, 'scrubber-video-player': player }[id] || null) }, dispatchEvent: (e) => seekEvents.push(e.detail) };\n"
            "sandbox.window = sandbox; sandbox.globalThis = sandbox;\n"
            "sandbox.OverlayLayers = { getLayerDescriptors: () => descs, getActiveRunIds: () => activeIds, toggleLayer: (id) => { activeIds = activeIds.filter((x) => x !== id); } };\n"
            "sandbox.ScrubberOverlay = { getFeatureVisibility: () => vis, setFeatureVisibility: (k, v) => { vis[k] = v; }, getActiveLayers: () => new Map(), render: () => {} };\n"
            "sandbox.ScrubberPlaybackState = { getBaseEpoch: () => 1700000000, updateTimelineUI: () => {} };\n"
            "vm.runInNewContext(fs.readFileSync('dashboard/static/js/wall_clock_format.js', 'utf8'), sandbox);\n"
            "vm.runInNewContext(fs.readFileSync('dashboard/static/js/scrubber_timeline_markers.js', 'utf8'), sandbox);\n"
            "const allMarkers = sandbox.ScrubberTimelineMarkers.refresh();\n"
            "ticks._markers[0].emit('mouseenter');\n"
            "const pop = wrap.children.find((c) => c.classList.contains('scrubber-marker-popover'));\n"
            "const popHtml = pop.innerHTML, popVisible = !pop.hidden;\n"
            "ticks._markers[1].emit('click'); const seekAfterClick = player.currentTime;\n"
            "sandbox.OverlayLayers.toggleLayer('r2'); const afterLayerToggle = sandbox.ScrubberTimelineMarkers.refresh().length;\n"
            "sandbox.ScrubberOverlay.setFeatureVisibility('bboxes', false); const afterBboxHide = sandbox.ScrubberTimelineMarkers.refresh().map((m) => m.kind);\n"
            "console.log(JSON.stringify({ total: allMarkers.length, popVisible, hasAlice: popHtml.includes('Alice'), hasR1: popHtml.includes('R1'), seekAfterClick, seekEvtCount: seekEvents.length, afterLayerToggle, afterBboxHide }));\n"
        )
        res = _run_node(script)
        self.assertEqual(res["total"], 3)
        self.assertTrue(res["popVisible"])
        self.assertTrue(res["hasAlice"])
        self.assertTrue(res["hasR1"])
        self.assertEqual(res["seekAfterClick"], 25)
        self.assertEqual(res["seekEvtCount"], 1)
        self.assertEqual(res["afterLayerToggle"], 2)
        self.assertEqual(res["afterBboxHide"], ["crossing"])
