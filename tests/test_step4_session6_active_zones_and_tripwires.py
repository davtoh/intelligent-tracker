"""Step 4 Milestone 1 tests: active/inactive zones & tripwires (OBS-162)."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.dependencies import get_scenario_mgr
from dashboard.routers import scenarios as scenarios_router
from dashboard.services.frame_overlay import _draw_tripwires_layer, _draw_zones_layer
from dashboard.services.stream_telemetry import _build_tripwires_data, _build_zones_data
from intelligent_tracker.analytics.engine import AnalyticsEngine
from intelligent_tracker.analytics.zone_stats import (
    evaluate_tripwire_crossings,
    evaluate_zone_capacity_limits,
    evaluate_zone_updates,
)
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.geometry import Tripwire, ZoneROI
from intelligent_tracker.scenarios import ScenarioManager
from intelligent_tracker.world import WorldGraph

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_active_zones_vm_script(js_paths: dict[str, str]) -> str:
    return (
        "const fs = require('fs'), vm = require('vm'); const elements = {};\n"
        "const mkEl = (id) => (elements[id] = { id, innerHTML: '', textContent: '', addEventListener() {}, querySelectorAll: () => [] });\n"
        "['studio-zones-list','studio-tripwires-list','topology-links-list','zones-container','zone-count-badge','tripwires-container'].forEach(mkEl);\n"
        "const fetches = []; const ctx = vm.createContext({\n"
        "  console, encodeURIComponent, JSON, Array, Object, Math, Number, Boolean, String, Set, Map,\n"
        "  escapeHtml: (s) => String(s),\n"
        "  fetch: async (url, opts) => { fetches.push({ url, opts }); return { ok: true, json: async () => ({}) }; },\n"
        "  window: { escapeHtml: (s) => String(s), Studio: { drawOverlay: () => {} } },\n"
        "  document: { getElementById: (id) => elements[id] || null, querySelectorAll: () => [] },\n"
        "}); ctx.window.document = ctx.document;\n"
        f"vm.runInContext(fs.readFileSync({json.dumps(js_paths['overlay'])}, 'utf8'), ctx);\n"
        f"vm.runInContext(fs.readFileSync({json.dumps(js_paths['studio_overlays'])}, 'utf8'), ctx);\n"
        f"vm.runInContext(fs.readFileSync({json.dumps(js_paths['telemetry'])}, 'utf8'), ctx);\n"
        "ctx.window.StudioOverlays.init(() => ({ activeCamera: 'cam_01', isVideo: false, topologyLinks: [],\n"
        "  zones: [{ name: 'Z1', polygon: [[0,0],[10,0],[10,10]], dwell_threshold: 5, color: [0,200,100], active: false }],\n"
        "  tripwires: [{ name: 'T1', line_segment: [[0,0],[10,10]], bidirectional: true, color: [0,255,255], active: false }], }));\n"
        "ctx.window.StudioOverlays.renderScenarioListUI();\n"
        "const drawnLabels = []; const fakeCtx = { save(){}, restore(){}, beginPath(){}, moveTo(){}, lineTo(){}, closePath(){},\n"
        "  fill(){}, stroke(){}, setLineDash(){}, fillRect(){}, measureText: (t) => ({ width: String(t).length * 6 }),\n"
        "  fillText: (t) => drawnLabels.push(String(t)) };\n"
        "const z = [{ name: 'Z1', polygon: [[0,0],[20,0],[20,20]], active: false }], t = [{ name: 'T1', line: [[0,0],[20,20]], active: false }];\n"
        "ctx.window.UnifiedCanvasOverlay.drawZones(fakeCtx, z, {}); ctx.window.UnifiedCanvasOverlay.drawTripwires(fakeCtx, t, {});\n"
        "const liveCount = drawnLabels.length;\n"
        "ctx.window.UnifiedCanvasOverlay.drawZones(fakeCtx, z, {}, { showInactive: true });\n"
        "ctx.window.UnifiedCanvasOverlay.drawTripwires(fakeCtx, t, {}, { showInactive: true });\n"
        "ctx.window.TelemetryGateway.renderZones([{ name: 'ActiveZ', occupancy: 1, active: true }, { name: 'OffZ', occupancy: 0, active: false }]);\n"
        "ctx.window.TelemetryGateway.renderTripwires([{ name: 'OffT', in_count: 1, out_count: 0, active: false }]);\n"
        "(async () => { await ctx.window.StudioOverlays.toggleScenarioActive('zone', 'cam_01', 'Z1', true);\n"
        "  console.log(JSON.stringify({ studioZoneHtml: elements['studio-zones-list'].innerHTML, studioTwHtml: elements['studio-tripwires-list'].innerHTML,\n"
        "    liveCount, drawnLabels, liveZonesHtml: elements['zones-container'].innerHTML, liveBadge: elements['zone-count-badge'].textContent,\n"
        "    liveTwHtml: elements['tripwires-container'].innerHTML, fetchUrl: fetches[0]?.url, fetchBody: fetches[0]?.opts?.body })); })();\n"
    )


class TestStep4ActiveZonesAndTripwires(unittest.TestCase):
    """Verify v8 schema migration, API toggle, analytics gating, and UI filtering."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "tracker.db")
        self.yaml_path = os.path.join(self.tmp.name, "scenarios.yaml")

    def _create_v7_legacy_db(self, path: str) -> None:
        seed_db = TrackerDB(path)
        seed_db.close()
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            DROP TABLE spatial_zones;
            DROP TABLE spatial_tripwires;
            CREATE TABLE spatial_zones (
                id INTEGER PRIMARY KEY AUTOINCREMENT, camera_id TEXT NOT NULL, name TEXT NOT NULL,
                polygon_json TEXT NOT NULL, category_filter TEXT DEFAULT '',
                dwell_threshold REAL DEFAULT 5.0, capacity_limit INTEGER, color TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(camera_id, name)
            );
            CREATE TABLE spatial_tripwires (
                id INTEGER PRIMARY KEY AUTOINCREMENT, camera_id TEXT NOT NULL, name TEXT NOT NULL,
                line_segment_json TEXT NOT NULL, bidirectional INTEGER DEFAULT 1, color TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(camera_id, name)
            );
            INSERT INTO spatial_zones (camera_id, name, polygon_json) VALUES ('cam_01', 'lobby', '[[0,0],[50,0],[50,50],[0,50]]');
            INSERT INTO spatial_tripwires (camera_id, name, line_segment_json) VALUES ('cam_01', 'door', '[[0,25],[50,25]]');
            PRAGMA user_version = 7;
            """
        )
        conn.commit()
        conn.close()

    def test_v8_migration_idempotent_on_v7_db(self) -> None:
        legacy_path = os.path.join(self.tmp.name, "legacy_v7.db")
        self._create_v7_legacy_db(legacy_path)
        db = TrackerDB(legacy_path)
        self.addCleanup(db.close)
        self.assertGreaterEqual(db.get_schema_version(), 8)
        zones = db.get_zones("cam_01")
        tripwires = db.get_tripwires("cam_01")
        self.assertEqual(len(zones), 1)
        self.assertTrue(zones[0]["active"])
        self.assertEqual(len(tripwires), 1)
        self.assertTrue(tripwires[0]["active"])
        db._init_schema()
        self.assertGreaterEqual(db.get_schema_version(), 8)

    def test_put_active_toggle_clears_occupancy_preserves_history(self) -> None:
        db = TrackerDB(self.db_path)
        self.addCleanup(db.close)
        wg = WorldGraph()
        sm = ScenarioManager(config_path=self.yaml_path, db=db, world_graph=wg)
        self.addCleanup(sm.close)
        zone = sm.save_zone("cam_01", "vault", [[10, 10], [100, 10], [100, 100], [10, 100]], capacity_limit=1)
        sm.save_tripwire("cam_01", "gate", [[0, 50], [120, 50]])
        analytics = AnalyticsEngine(camera_id="cam_01")
        analytics.add_zone(zone)
        analytics.add_tripwire(sm.cameras["cam_01"]["tripwires"]["gate"])
        zone.update({1: (50.0, 50.0), 2: (60.0, 60.0)}, timestamp=1000.0)
        zone._threshold_breached = True
        self.assertEqual(zone.occupancy, 2)
        self.assertEqual(zone.total_entries, 2)
        fake_mgr = SimpleNamespace(analytics=analytics)
        app = FastAPI()
        app.include_router(scenarios_router.router)
        app.dependency_overrides[get_scenario_mgr] = lambda: sm
        client = TestClient(app)
        with patch.object(scenarios_router, "get_active_stream_manager", return_value=fake_mgr):
            z_res = client.put("/api/scenarios/zones/cam_01/vault", json={"active": False})
            tw_res = client.put("/api/scenarios/tripwires/cam_01/gate", json={"active": False})
            get_res = client.get("/api/scenarios/cam_01")
        self.assertEqual(z_res.status_code, 200)
        self.assertFalse(z_res.json()["zone"]["active"])
        self.assertEqual(tw_res.status_code, 200)
        self.assertFalse(tw_res.json()["tripwire"]["active"])
        self.assertEqual(zone.occupancy, 0)
        self.assertFalse(zone._threshold_breached)
        self.assertEqual(zone.total_entries, 2)
        self.assertFalse(db.get_zones("cam_01")[0]["active"])
        self.assertFalse(db.get_tripwires("cam_01")[0]["active"])
        self.assertFalse(get_res.json()["zones"][0]["active"])
        self.assertFalse(get_res.json()["tripwires"][0]["active"])

    def test_analytics_gating_and_overlay_skip_inactive(self) -> None:
        zone = ZoneROI([[0, 0], [100, 0], [100, 100], [0, 100]], name="z1", capacity_limit=1, active=False)
        zone.current_occupants[7] = {"entry_time": 1.0, "last_seen": 1.0, "dwell_emitted": False}
        zone._threshold_breached = True
        tw = Tripwire([[0, 50], [100, 50]], name="tw1", active=False)
        trk: Any = SimpleNamespace(centroid=(50.0, 60.0), bbox=(40, 40, 20, 20))
        tracks: dict[int, Any] = {7: trk}
        events_log: list[Any] = []
        z_evs = evaluate_zone_updates(tracks, {"z1": zone}, "cam_01", None, None, None, None, 2.0, events_log)
        cap_evs = evaluate_zone_capacity_limits({"z1": zone}, "cam_01", None, None, 2.0, events_log)
        tw_evs = evaluate_tripwire_crossings(tracks, {7: (50.0, 40.0)}, {"tw1": tw}, "cam_01", None, None, 2.0, events_log)
        self.assertEqual(z_evs, [])
        self.assertEqual(cap_evs, [])
        self.assertEqual(tw_evs, [])
        self.assertEqual(zone.occupancy, 0)
        self.assertFalse(zone._threshold_breached)
        analytics = AnalyticsEngine(camera_id="cam_01")
        analytics.add_zone(zone)
        analytics.add_tripwire(tw)
        frame = np.zeros((120, 120, 3), dtype=np.uint8)
        _draw_zones_layer(frame, analytics, {"zones": True})
        _draw_tripwires_layer(frame, analytics, {"tripwires": True})
        self.assertEqual(int(frame.sum()), 0)
        self.assertFalse(_build_zones_data(analytics)[0]["active"])
        self.assertFalse(_build_tripwires_data(analytics)[0]["active"])

    def test_frontend_studio_dimmed_and_live_hidden_vm(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node runtime unavailable")
        js_paths = {
            "overlay": os.path.join(_REPO_ROOT, "dashboard/static/js/unified_canvas_overlay.js"),
            "studio_overlays": os.path.join(_REPO_ROOT, "dashboard/static/js/studio_overlays.js"),
            "telemetry": os.path.join(_REPO_ROOT, "dashboard/static/js/telemetry.js"),
        }
        script = _build_active_zones_vm_script(js_paths)
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=15)
        out = json.loads(proc.stdout.strip())
        self.assertIn("is-inactive", out["studioZoneHtml"])
        self.assertIn('data-action="toggle-zone"', out["studioZoneHtml"])
        self.assertIn('data-action="toggle-tripwire"', out["studioTwHtml"])
        self.assertEqual(out["liveCount"], 0)
        self.assertTrue(any("[Inactive]" in lbl for lbl in out["drawnLabels"]))
        self.assertIn("ActiveZ", out["liveZonesHtml"])
        self.assertNotIn("OffZ", out["liveZonesHtml"])
        self.assertEqual(out["liveBadge"], "1 zone")
        self.assertIn("No tripwires defined", out["liveTwHtml"])
        self.assertEqual(out["fetchUrl"], "/api/scenarios/zones/cam_01/Z1")
        self.assertEqual(json.loads(out["fetchBody"]), {"active": True})


if __name__ == "__main__":
    unittest.main()
