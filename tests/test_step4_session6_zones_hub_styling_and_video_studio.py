"""Step 4 M3 tests: video_metadata, sparse HUD timeline, #videos HUD & #studio video bridge."""

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import numpy as np

from dashboard import dependencies as deps
from dashboard.app import create_app
from dashboard.services.live_recording_metadata import (
    capture_step_snapshot,
    create_live_stats,
    persist_live_video_metadata,
)
from dashboard.services.video_hud_timeline import extract_hud_search_fields
from dashboard.services.video_library_metadata import (
    build_video_metadata_index,
    enrich_video_entry,
)
from intelligent_tracker.database import TrackerDB

REPO_ROOT = Path(__file__).resolve().parents[1]


class _ConnProxy:
    """Thin proxy exposing rollback spy over a real sqlite3.Connection."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.rollbacks = 0

    def execute(self, sql, *args, **kwargs):
        if "INSERT" in str(sql).upper():
            raise sqlite3.OperationalError("simulated write failure")
        return self._conn.execute(sql, *args, **kwargs)

    def rollback(self):
        self.rollbacks += 1
        return self._conn.rollback()

    def __getattr__(self, name):
        return getattr(self._conn, name)


class TestVideoMetadataAndTimelineBackend(unittest.TestCase):
    """Verify video_metadata CRUD, rollback safety, sparse HUD timeline, and API."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "tracker.db")
        self.db = TrackerDB(db_path=self.db_path)
        self.addCleanup(self.db.close)

    def test_video_metadata_crud_and_transcode_root_parity(self):
        saved = self.db.upsert_video_metadata(
            "cam_north_20261208_120000_abcd.mp4",
            hubs={"custom_1": {"id": "custom_1", "kind": "custom", "label": "North Gate", "display_type": "title", "x": 0.1, "y": 0.2}},
            zones=[{"name": "Entry", "points": [[0, 0], [100, 0], [100, 100]], "active": True}],
            tripwires=[{"name": "LineA", "pt1": [10, 10], "pt2": [90, 90], "active": True}],
        )
        self.assertEqual(saved["transcode_root"], "cam_north_20261208_120000_abcd")
        fetched = self.db.get_video_metadata("cam_north_20261208_120000_abcd_h264.mp4")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["zones"][0]["name"], "Entry")
        self.assertIn("North Gate", fetched["hud_tags"])
        all_rows = self.db.list_video_metadata()
        self.assertIn(saved["transcode_root"], all_rows)
        self.assertTrue(self.db.delete_video_metadata("cam_north_20261208_120000_abcd_h264.mp4"))
        self.assertIsNone(self.db.get_video_metadata("cam_north_20261208_120000_abcd.mp4"))

    def test_upsert_video_metadata_rolls_back_on_error(self):
        real_conn = self.db._conn
        proxy = _ConnProxy(real_conn)
        self.db._conn = proxy
        try:
            with self.assertRaises(sqlite3.OperationalError):
                self.db.upsert_video_metadata("clip.mp4", hubs={"canvas_hub": {"x": 0.1, "y": 0.1}})
            self.assertEqual(proxy.rollbacks, 1)
        finally:
            self.db._conn = real_conn

    def test_sparse_hud_timeline_appends_only_on_change(self):
        state = {"hubs": {"canvas_hub": {"id": "canvas_hub", "kind": "canvas_hub", "label": "Lobby", "display_type": "title", "x": 0.02, "y": 0.02, "visible": True}}}
        stats = create_live_stats(overlays_getter=lambda: state)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        recorded: list = []
        meta = {"filename": "cam1_20261208_120000_aa11.mp4", "fps": 10.0}
        step = type("Step", (), {"frame": frame, "tracks": [], "detections": [], "timestamp": 1000.0, "inference_frame_seq": 1})()
        capture_step_snapshot(step, frame, meta, recorded, stats)
        capture_step_snapshot(step, frame, meta, recorded, stats)
        self.assertEqual(len(stats["_hud_timeline_state"]["hud_timeline"]), 1)
        state["hubs"]["canvas_hub"]["x"] = 0.55
        capture_step_snapshot(step, frame, meta, recorded, stats)
        self.assertEqual(len(stats["_hud_timeline_state"]["hud_timeline"]), 2)
        persisted = persist_live_video_metadata(lambda: self.db, meta, stats)
        self.assertIsNotNone(persisted)
        self.assertEqual(len(persisted["hud_timeline"]), 2)
        self.assertAlmostEqual(persisted["hud_timeline"][1]["hubs"]["canvas_hub"]["x"], 0.55)

    def test_video_library_metadata_enrichment_fields(self):
        self.db.upsert_video_metadata(
            "gate_clip.mp4",
            hubs={
                "custom_a": {"id": "custom_a", "kind": "custom", "label": "West Dock", "display_type": "title", "x": 0.1, "y": 0.1},
                "custom_b": {"id": "custom_b", "kind": "custom", "label": "NightShift", "display_type": "tag", "x": 0.2, "y": 0.2},
            },
        )
        meta_idx = build_video_metadata_index(self.db)
        enriched = enrich_video_entry({"filename": "gate_clip_h264.mp4"}, {}, meta_idx)
        self.assertTrue(enriched["has_video_metadata"])
        self.assertIn("West Dock", enriched["hud_titles"])
        self.assertIn("NightShift", enriched["hud_tags"])
        fields = extract_hud_search_fields({"c": {"label": "ZoneA", "display_type": "label"}})
        self.assertIn("ZoneA", fields["hud_labels"])


class TestVideoScenariosApiAndIsolation(unittest.TestCase):
    """Verify /api/video-scenarios/*, /api/videos/*/metadata/hubs, and OBS-110 isolation."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TrackerDB(db_path=os.path.join(self._tmp.name, "api.db"))
        self.addCleanup(self.db.close)
        self._orig_db = deps._db
        deps._db = self.db
        self.addCleanup(lambda: setattr(deps, "_db", self._orig_db))
        env_patch = patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.app = create_app()
        self.app.state.db = self.db
        self.app.dependency_overrides[deps.get_db] = lambda: self.db
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)

    def test_video_scenarios_crud_and_obs110_camera_isolation(self):
        put_res = self.client.put(
            "/api/video-scenarios/demo_clip.mp4",
            json={
                "zones": [{"name": "VidZone", "points": [[10, 10], [100, 10], [100, 90]], "active": True}],
                "tripwires": [{"name": "VidLine", "pt1": [5, 5], "pt2": [80, 80], "active": False}],
                "hubs": {"custom_1": {"id": "custom_1", "kind": "custom", "label": "Dock Tag", "display_type": "tag", "x": 0.25, "y": 0.3}},
            },
        )
        self.assertEqual(put_res.status_code, 200, put_res.text)
        body = put_res.json()
        self.assertEqual(body["transcode_root"], "demo_clip")
        self.assertEqual(len(body["zones"]), 1)
        self.assertIn("Dock Tag", body["hud_tags"])

        get_h264 = self.client.get("/api/video-scenarios/demo_clip_h264.mp4")
        self.assertEqual(get_h264.status_code, 200)
        self.assertEqual(get_h264.json()["zones"][0]["name"], "VidZone")

        hub_res = self.client.put(
            "/api/videos/demo_clip.mp4/metadata/hubs",
            json={"hubs": {"canvas_hub": {"id": "canvas_hub", "kind": "canvas_hub", "x": 0.42, "y": 0.15}}},
        )
        self.assertEqual(hub_res.status_code, 200)
        self.assertAlmostEqual(hub_res.json()["hubs"]["canvas_hub"]["x"], 0.42)

        # OBS-110 invariant: /api/scenarios/* must still reject video filenames with 400
        cam_reject = self.client.post(
            "/api/scenarios/zones",
            json={"camera_id": "demo_clip.mp4", "name": "BadZone", "polygon": [[0, 0], [10, 0], [10, 10]]},
        )
        self.assertEqual(cam_reject.status_code, 400)


def _build_video_hud_node_script(vlf_src: str, vho_src: str) -> str:
    return f"""
const vm = require('vm');
const drawn = {{ zones: 0, tripwires: 0, canvasHud: 0, rects: 0 }};
const ctx = {{
  window: null, console, Map, Set, Array, Object, Number, String, Boolean, JSON, Math, Promise, encodeURIComponent,
  document: {{ readyState: 'complete', getElementById: () => null, addEventListener: () => {{}} }},
  fetch: async () => ({{ ok: true, json: async () => ({{
    filename: 'clip.mp4', has_video_metadata: true,
    zones: [{{ name: 'Z1', points: [[0,0],[10,0],[10,10]], active: true }}],
    tripwires: [{{ name: 'T1', pt1: [0,0], pt2: [10,10], active: true }}],
    hud_timeline: [
      {{ time: 0.0, hubs: {{ canvas_hub: {{ id: 'canvas_hub', visible: true, x: 0.1, y: 0.1, label: 'Start' }} }} }},
      {{ time: 5.0, hubs: {{ canvas_hub: {{ id: 'canvas_hub', visible: true, x: 0.6, y: 0.4, label: 'Moved' }}, custom_1: {{ id: 'custom_1', kind: 'custom', visible: true, x: 0.2, y: 0.3, label: 'VIP' }} }} }},
    ],
  }}) }}),
}};
ctx.window = ctx; ctx.window.addEventListener = () => {{}};
ctx.window.UnifiedCanvasOverlay = {{ drawZones: () => {{ drawn.zones += 1; }}, drawTripwires: () => {{ drawn.tripwires += 1; }} }};
ctx.window.CanvasHudOverlay = {{ drawCanvasHud: () => {{ drawn.canvasHud += 1; }} }};
vm.createContext(ctx);
vm.runInContext({json.dumps(vlf_src)}, ctx);
vm.runInContext({json.dumps(vho_src)}, ctx);
(async () => {{
  const files = [
    {{ filename: 'a.mp4', hud_titles: ['North Gate'], hud_labels: [], hud_tags: ['North Gate', 'VIP'], has_video_metadata: true }},
    {{ filename: 'b.mp4', hud_titles: [], hud_labels: [], hud_tags: [], has_video_metadata: false }},
  ];
  const matched = ctx.VideoLibraryFilters.filterVideos(files, {{ search: 'north gate', source: 'all', camera: 'all', date: '' }});
  const grouped = ctx.VideoLibraryFilters.groupVideos(files, 'hud_tag');
  const sc = await ctx.VideoHudOverlay.loadScenario('clip.mp4');
  const h0 = ctx.VideoHudOverlay.resolveHubsAtTime(sc, 1.0);
  const h6 = ctx.VideoHudOverlay.resolveHubsAtTime(sc, 6.0);
  const fakeCtx = {{ save(){{}}, restore(){{}}, beginPath(){{}}, rect(){{ drawn.rects += 1; }}, fill(){{}}, stroke(){{}}, fillText(){{}}, measureText: () => ({{ width: 40 }}) }};
  ctx.VideoHudOverlay.renderOnScrubberCanvas(fakeCtx, {{ filename: 'clip.mp4', currentTime: 6.0, offsetX: 0, offsetY: 0, renderW: 640, renderH: 360, videoW: 640, videoH: 360, visibility: {{ zones: true, tripwires: true, hud_bar: true }} }});
  console.log(JSON.stringify({{ matchedLen: matched.length, groupKeys: grouped.map(g => g.key), h0x: h0.canvas_hub.x, h6x: h6.canvas_hub.x, drawn }}));
}})();
"""


def _build_studio_bridge_node_script(bridge_src: str) -> str:
    return f"""
const vm = require('vm');
const calls = [];
const ctx = {{
  window: null, console, Array, Object, Number, String, Boolean, JSON, Math, Promise, Date, encodeURIComponent,
  confirm: () => true,
  document: {{ readyState: 'complete', getElementById: () => null, addEventListener: () => {{}} }},
  fetch: async (url, opts) => {{
    calls.push({{ url, method: (opts && opts.method) || 'GET' }});
    return {{ ok: true, json: async () => ({{ zones: [{{ name: 'VZ', points: [[0,0],[50,0],[50,50]], active: true }}], tripwires: [], hubs: {{ canvas_hub: {{ id: 'canvas_hub', x: 0.3, y: 0.4 }} }} }}) }};
  }},
}};
ctx.window = ctx;
ctx.window.HudHubManager = {{
  getHub: () => ({{ id: 'canvas_hub', kind: 'canvas_hub', x: 0.1, y: 0.1 }}), setHubs: () => {{}},
  saveHubPosition: async () => {{ calls.push({{ url: '/api/cameras/LEGACY', method: 'POST' }}); }},
  setHubVisibility: async () => {{}}, upsertCustomHub: async () => {{}}, deleteCustomHub: async () => {{}},
}};
const st = {{ activeCamera: 'clip.mp4', isVideo: true, zones: [], tripwires: [] }};
ctx.window.StudioOverlays = {{ renderScenarioListUI: () => {{}}, _getState: () => st }};
ctx.window.Studio = {{ drawOverlay: () => {{}}, deleteZone: async () => {{ calls.push({{ url: '/api/scenarios/LEGACY', method: 'DELETE' }}); }}, deleteTripwire: async () => {{}} }};
vm.createContext(ctx);
vm.runInContext({json.dumps(bridge_src)}, ctx);
(async () => {{
  await ctx.VideoStudioBridge.loadIntoStudio('clip.mp4', st);
  await ctx.VideoStudioBridge.saveVideoZone({{ camera_id: 'clip.mp4', name: 'VZ', polygon: [[0,0],[50,0],[50,50]] }}, st);
  await ctx.HudHubManager.saveHubPosition('clip.mp4', 'canvas_hub', {{ x: 0.3, y: 0.4 }});
  await ctx.Studio.deleteZone('clip.mp4', 'VZ');
  console.log(JSON.stringify({{ calls }}));
}})();
"""


class TestVideoHudAndStudioBridgeNodeVM(unittest.TestCase):
    """Node VM tests for video_hud_overlay.js and video_studio_bridge.js."""

    def _run_node(self, js_code: str) -> dict:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        res = subprocess.run([node], input=js_code, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(res.returncode, 0, f"Node failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
        return json.loads(res.stdout.strip())

    def test_video_hud_overlay_filters_timeline_and_render(self):
        vlf_src = (REPO_ROOT / "dashboard/static/js/video_library_filters.js").read_text(encoding="utf-8")
        vho_src = (REPO_ROOT / "dashboard/static/js/video_hud_overlay.js").read_text(encoding="utf-8")
        out = self._run_node(_build_video_hud_node_script(vlf_src, vho_src))
        self.assertEqual(out["matchedLen"], 1)
        self.assertIn("VIP", out["groupKeys"])
        self.assertAlmostEqual(out["h0x"], 0.1)
        self.assertAlmostEqual(out["h6x"], 0.6)
        self.assertEqual(out["drawn"]["zones"], 1)
        self.assertEqual(out["drawn"]["tripwires"], 1)
        self.assertEqual(out["drawn"]["canvasHud"], 1)
        self.assertEqual(out["drawn"]["rects"], 1)

    def test_video_studio_bridge_routes_video_edits_isolated_from_scenarios_api(self):
        bridge_src = (REPO_ROOT / "dashboard/static/js/video_studio_bridge.js").read_text(encoding="utf-8")
        out = self._run_node(_build_studio_bridge_node_script(bridge_src))
        urls = [c["url"] for c in out["calls"]]
        self.assertTrue(any("/api/video-scenarios/clip.mp4" in u for u in urls))
        self.assertTrue(any("/api/videos/clip.mp4/metadata/hubs" in u for u in urls))
        self.assertFalse(any("/api/scenarios/" in u or "/api/cameras/" in u for u in urls))


if __name__ == "__main__":
    unittest.main()
