"""Session 8 Milestone 3 tests: BEV active-only filtering, toggle mirroring, and offline overlay suppression."""

import json
import pathlib
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from typing import Any

import numpy as np

from intelligent_tracker.homography import GroundPlaneHomography
from intelligent_tracker.world._minimap_render import draw_world_zones_and_transitions
from intelligent_tracker.world.graph import WorldGraph
from intelligent_tracker.world.minimap import WorldTacticalMinimap
from intelligent_tracker.world.nodes import CameraNode, TripwireNode, ZoneNode

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
JS_DIR = ROOT_DIR / "dashboard" / "static" / "js"

_VM_PRELUDE = r"""
const fs = require('fs'), vm = require('vm');
const byId = new Map(), fetchCalls = [], texts = [], arcs = [], clears = [];
function makeEl(id, extra = {}) {
  return {
    id, value: '', checked: false, hidden: false, innerHTML: '', textContent: '', src: '',
    width: 320, height: 240, style: {}, dataset: {}, options: [], selectedOptions: [],
    classList: { contains: () => false, add: () => {}, remove: () => {}, toggle: () => {} },
    addEventListener: () => {}, querySelectorAll: () => [],
    getContext: () => ({
      clearRect: (...a) => clears.push(a), fillRect: () => {}, strokeRect: () => {},
      beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, closePath: () => {},
      fill: () => {}, stroke: () => {}, arc: (...a) => arcs.push(a), save: () => {},
      restore: () => {}, setLineDash: () => {}, measureText: (t) => ({ width: String(t).length * 6 }),
      fillText: (t) => texts.push(String(t)),
    }),
    ...extra,
  };
}
const sandbox = {
  console, Date, Math, Set, Map, Array, Object, Number, String, Boolean, JSON, encodeURIComponent,
  fetch: (url, opts) => { fetchCalls.push({ url, opts }); return Promise.resolve({ ok: true, status: 200, json: async () => ({}) }); },
  document: { getElementById: (id) => byId.get(id) || null, querySelectorAll: () => [], addEventListener: () => {} },
  makeEl, byId, fetchCalls, texts, arcs, clears,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
"""


def _run_node_vm(js_files: list[pathlib.Path], script: str) -> dict[str, Any]:
    if not shutil.which("node"):
        raise unittest.SkipTest("Node.js runtime unavailable")
    loaders = "\n".join(
        f"vm.runInContext(fs.readFileSync({json.dumps(str(p))}, 'utf8'), sandbox);"
        for p in js_files
    )
    proc = subprocess.run(
        ["node", "-"], input=_VM_PRELUDE + loaders + "\n" + script,
        capture_output=True, text=True, encoding="utf-8", timeout=15, check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestSession8BevAndWorldMapBackend(unittest.TestCase):
    """Backend tests for active-only BEV and World Map filtering (OBS-168)."""

    def _make_graph_with_mixed_active_items(self) -> WorldGraph:
        wg = WorldGraph()
        wg.register_camera(CameraNode(camera_id="cam_1", name="Cam 1", source="0"))
        z_pts = [(10.0, 10.0), (100.0, 10.0), (100.0, 100.0), (10.0, 100.0)]
        wg.register_zone(ZoneNode(zone_id="z_on", camera_id="cam_1", name="ActiveZone", points=z_pts, active=True))
        wg.register_zone(ZoneNode(zone_id="z_off", camera_id="cam_1", name="OffZone", points=z_pts, active=False))
        wg.register_tripwire(TripwireNode(tripwire_id="tw_on", camera_id="cam_1", name="ActiveTW", pt1=(0.0, 20.0), pt2=(80.0, 20.0), active=True))
        wg.register_tripwire(TripwireNode(tripwire_id="tw_off", camera_id="cam_1", name="OffTW", pt1=(0.0, 40.0), pt2=(80.0, 40.0), active=False))
        return wg

    def test_world_minimap_telemetry_filters_inactive_and_flags_active_tripwires(self) -> None:
        tel = WorldTacticalMinimap(self._make_graph_with_mixed_active_items()).build_world_minimap_telemetry()
        self.assertEqual([z["name"] for z in tel["zones"]], ["ActiveZone"])
        self.assertEqual([t["name"] for t in tel["tripwires"]], ["ActiveTW"])
        self.assertTrue(tel["tripwires"][0]["active"])
        self.assertEqual(tel["counts"]["zones"], 1)
        self.assertEqual(tel["counts"]["tripwires"], 1)

    def test_draw_world_zones_and_transitions_skips_inactive_items(self) -> None:
        canvas = np.zeros((200, 200, 3), dtype=np.uint8)
        zones = [{"name": "Off", "active": False, "global_polygon": [[10, 10], [80, 10], [80, 80]]}]
        tripwires = [{"name": "OffTW", "active": False, "global_line": [[10, 50], [90, 50]]}]
        draw_world_zones_and_transitions(canvas, zones, [], lambda x, y: (int(x), int(y)), tripwires=tripwires)
        self.assertEqual(int(canvas.sum()), 0)
        zones.append({"name": "On", "active": True, "global_polygon": [[10, 10], [80, 10], [80, 80]]})
        draw_world_zones_and_transitions(canvas, zones, [], lambda x, y: (int(x), int(y)), tripwires=tripwires)
        self.assertGreater(int(canvas.sum()), 0)

    def test_homography_bev_minimap_skips_inactive_zones(self) -> None:
        homo = GroundPlaneHomography(
            src_points=[(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)],
            metric_width=10.0, metric_height=10.0, camera_id="cam_1",
        )
        base = homo.render_bev_minimap(tracks={}, zones={}, canvas_size=(200, 200))
        poly = [(10.0, 10.0), (80.0, 10.0), (80.0, 80.0), (10.0, 80.0)]
        inactive_dict = {"z_dict": {"polygon": poly, "color": (0, 255, 0), "active": False}}
        inactive_obj = {"z_obj": SimpleNamespace(polygon=poly, color=(0, 255, 0), active=False)}
        img_off = homo.render_bev_minimap(tracks={}, zones={**inactive_dict, **inactive_obj}, canvas_size=(200, 200))
        np.testing.assert_array_equal(img_off, base)
        img_on = homo.render_bev_minimap(tracks={}, zones={"z_on": {"polygon": poly, "color": (0, 255, 0), "active": True}}, canvas_size=(200, 200))
        self.assertFalse(np.array_equal(img_on, base))


class TestSession8BevAndOfflineOverlaysVM(unittest.TestCase):
    """Node VM tests for BEV filtering, overlay mirroring (OBS-168), and offline guards (OBS-171)."""

    def test_bev_minimap_filters_inactive_unless_show_inactive(self) -> None:
        script = r"""
        const canvas = makeEl('bev', { width: 320, height: 240 });
        const zones = [
          { name: 'ActiveZ', active: true, polygon: [[10,10],[80,10],[80,80]] },
          { name: 'InactiveZ', active: false, polygon: [[90,10],[160,10],[160,80]] },
        ];
        const tripwires = [
          { name: 'ActiveTW', active: true, line_segment: [[10,90],[90,90]] },
          { name: 'InactiveTW', active: false, line_segment: [[10,110],[90,110]] },
        ];
        sandbox.BEVMinimap.render(canvas, null, zones, 'cam_1', { tripwires, skipBadge: true });
        const defaultTexts = texts.slice();
        texts.length = 0;
        sandbox.BEVMinimap.render(canvas, null, zones, 'cam_1', { tripwires, skipBadge: true, showInactive: true });
        console.log(JSON.stringify({ defaultTexts, showInactiveTexts: texts }));
        """
        out = _run_node_vm([JS_DIR / "bev_minimap.js"], script)
        self.assertIn("ActiveZ", out["defaultTexts"])
        self.assertIn("ActiveTW", out["defaultTexts"])
        self.assertNotIn("InactiveZ", out["defaultTexts"])
        self.assertNotIn("InactiveTW", out["defaultTexts"])
        self.assertIn("InactiveZ", out["showInactiveTexts"])
        self.assertIn("InactiveTW", out["showInactiveTexts"])

    def test_bev_minimap_mirrors_visibility_flags(self) -> None:
        script = r"""
        const canvas = makeEl('bev', { width: 320, height: 240 });
        const zones = [{ name: 'Z1', active: true, polygon: [[10,10],[80,10],[80,80]] }];
        const tripwires = [{ name: 'T1', active: true, line_segment: [[10,90],[90,90]] }];
        sandbox.latestTelemetry = { camera_id: 'cam_1', active_tracks: [{ id: 7, entity_name: 'Alice', bbox: [40, 40, 20, 40] }] };
        sandbox.BEVMinimap.render(canvas, null, zones, 'cam_1', {
          tripwires, skipBadge: true, visibility: { zones: false, tripwires: false, trails: false, bboxes: false, track_ids: false },
        });
        const hiddenTexts = texts.slice(), hiddenArcs = arcs.length;
        texts.length = 0; arcs.length = 0;
        sandbox.BEVMinimap.render(canvas, null, zones, 'cam_1', {
          tripwires, skipBadge: true, visibility: { zones: true, tripwires: true, trails: false, bboxes: true, track_ids: true },
        });
        console.log(JSON.stringify({ hiddenTexts, hiddenArcs, shownTexts: texts, shownArcs: arcs.length }));
        """
        out = _run_node_vm([JS_DIR / "bev_minimap.js"], script)
        self.assertNotIn("Z1", out["hiddenTexts"])
        self.assertNotIn("T1", out["hiddenTexts"])
        self.assertNotIn("Alice", out["hiddenTexts"])
        self.assertEqual(out["hiddenArcs"], 0)
        self.assertIn("Z1", out["shownTexts"])
        self.assertIn("T1", out["shownTexts"])
        self.assertIn("Alice", out["shownTexts"])
        self.assertGreater(out["shownArcs"], 0)

    def test_studio_overlays_hides_pip_when_offline_resets_404_and_mirrors_toggles(self) -> None:
        script = r"""
        const pip = makeEl('live-bev-pip-canvas', { hidden: false });
        const img = makeEl('live-stream-img', { src: 'data:image/svg+xml;utf8,offline' });
        const cbBev = makeEl('overlay-toggle-bev_minimap', { checked: true });
        const cbZones = makeEl('overlay-toggle-zones', { checked: true });
        const cbTw = makeEl('overlay-toggle-tripwires', { checked: false });
        const cbTrails = makeEl('overlay-toggle-trails', { checked: true });
        byId.set('live-bev-pip-canvas', pip); byId.set('live-stream-img', img);
        byId.set('overlay-toggle-bev_minimap', cbBev); byId.set('overlay-toggle-zones', cbZones);
        byId.set('overlay-toggle-tripwires', cbTw); byId.set('overlay-toggle-trails', cbTrails);
        const state = { activeCamera: 'cam_1', overlays: { bev_minimap: true, zones: true, tripwires: false, trails: true }, zones: [], tripwires: [] };
        let renderedOpts = null, camStatus = 'offline';
        sandbox.App = { getActiveCameraId: () => 'cam_1' };
        sandbox.LivePlayer = { OFFLINE_POSTER_SVG: 'data:image/svg+xml;utf8,offline', isBurnedAnnotationMode: () => false };
        sandbox.CameraManager = { getActiveCameras: () => [{ id: 'cam_1', status: camStatus }] };
        sandbox.BEVMinimap = { render: (_c, _h, _z, _id, opts) => { renderedOpts = opts; } };
        sandbox.fetch = async (url) => ({ ok: false, status: url.includes('/overlays') ? 404 : 200, json: async () => ({}) });
        sandbox.StudioOverlays.init(() => state);
        sandbox.StudioOverlays.syncLiveBevPip(true);
        const hiddenWhileOffline = pip.hidden;
        camStatus = 'online'; img.src = '/stream/cam_1?annotated=false';
        sandbox.StudioOverlays.syncLiveBevPip(true);
        const hiddenWhenOnline = pip.hidden, mirroredVis = renderedOpts?.visibility;
        (async () => {
          await sandbox.StudioOverlays.loadCameraOverlays('cam_1', { source: 'live' });
          console.log(JSON.stringify({ hiddenWhileOffline, hiddenWhenOnline, mirroredVis, bevAfter404: state.overlays.bev_minimap, pipAfter404: pip.hidden, cbAfter404: cbBev.checked }));
        })();
        """
        out = _run_node_vm([JS_DIR / "studio_overlays.js"], script)
        self.assertTrue(out["hiddenWhileOffline"])
        self.assertFalse(out["hiddenWhenOnline"])
        self.assertEqual(out["mirroredVis"], {"zones": True, "tripwires": False, "trails": True, "bboxes": True, "track_ids": True})
        self.assertFalse(out["bevAfter404"])
        self.assertTrue(out["pipAfter404"])
        self.assertFalse(out["cbAfter404"])

    def test_unified_canvas_overlay_suppresses_hud_and_custom_labels_when_offline(self) -> None:
        script = r"""
        let hudCalls = 0, customHubCalls = 0;
        const img = makeEl('live-stream-img', { src: 'data:image/svg+xml;utf8,offline' });
        const canvas = makeEl('interactive-canvas');
        byId.set('live-stream-img', img);
        sandbox.App = { getActiveCameraId: () => 'cam_off' };
        sandbox.LivePlayer = { OFFLINE_POSTER_SVG: 'data:image/svg+xml;utf8,offline', isBurnedAnnotationMode: () => false };
        sandbox.CanvasHudOverlay = { drawCanvasHud: () => { hudCalls += 1; } };
        sandbox.HudHubManager = { isHubVisible: () => true, drawCustomHubs: () => { customHubCalls += 1; } };
        const ctx = canvas.getContext('2d');
        sandbox.UnifiedCanvasOverlay.renderScene(ctx, { cameraId: 'cam_off', clearWidth: 320, clearHeight: 240, visibility: { hud_bar: true } });
        const offState = { hudCalls, customHubCalls, clears: clears.length };
        sandbox.UnifiedCanvasOverlay.renderScene(ctx, { clearWidth: 320, clearHeight: 240, visibility: { hud_bar: true } });
        const videoHudCalls = hudCalls;
        img.src = '/stream/cam_off?annotated=false';
        sandbox.UnifiedCanvasOverlay.renderScene(ctx, { cameraId: 'cam_off', clearWidth: 320, clearHeight: 240, visibility: { hud_bar: true } });
        console.log(JSON.stringify({ offState, videoHudCalls, recoveredHud: hudCalls, recoveredCustom: customHubCalls }));
        """
        out = _run_node_vm([JS_DIR / "unified_canvas_overlay.js"], script)
        self.assertEqual(out["offState"]["hudCalls"], 0)
        self.assertEqual(out["offState"]["customHubCalls"], 0)
        self.assertEqual(out["offState"]["clears"], 1)
        self.assertEqual(out["videoHudCalls"], 1)
        self.assertEqual(out["recoveredHud"], 2)
        self.assertEqual(out["recoveredCustom"], 2)

    def test_interactive_canvas_recovers_hidden_bev_pip_on_online_transition(self) -> None:
        script = r"""
        const pip = makeEl('live-bev-pip-canvas', { hidden: false });
        const img = makeEl('live-stream-img', { src: 'data:image/svg+xml;utf8,offline', naturalWidth: 640, naturalHeight: 480 });
        const canvas = makeEl('interactive-canvas', { width: 640, height: 360, style: { width: '640px', height: '360px' } });
        byId.set('live-bev-pip-canvas', pip); byId.set('live-stream-img', img);
        const state = { activeCamera: 'cam_1', overlays: { bev_minimap: true }, zones: [], tripwires: [] };
        let camStatus = 'offline', bevRenders = 0;
        sandbox.App = { getActiveCameraId: () => 'cam_1' };
        sandbox.LivePlayer = { OFFLINE_POSTER_SVG: 'data:image/svg+xml;utf8,offline', isPaused: () => false, isStreamPaused: () => false, isBurnedAnnotationMode: () => false };
        sandbox.CameraManager = { getActiveCameras: () => [{ id: 'cam_1', status: camStatus }] };
        sandbox.BEVMinimap = { render: () => { bevRenders += 1; } };
        sandbox.UnifiedCanvasOverlay = { DEFAULT_VISIBILITY: { bboxes: true }, resolveScaleFactors: () => ({ scaleX: 1, scaleY: 1 }), renderScene: () => {} };
        sandbox.StudioOverlays.init(() => state);
        sandbox.StudioOverlays.syncLiveBevPip(true);
        const hiddenWhileOffline = pip.hidden;
        camStatus = 'online'; img.src = '/stream/cam_1?annotated=false';
        sandbox.InteractiveCanvas.drawOverlay(canvas.getContext('2d'), canvas, img, [], null, { cameraId: 'cam_1' });
        const hiddenAfterRecovery = pip.hidden, rendersAfterRecovery = bevRenders;
        state.overlays.bev_minimap = false; pip.hidden = true;
        sandbox.InteractiveCanvas.drawOverlay(canvas.getContext('2d'), canvas, img, [], null, { cameraId: 'cam_1' });
        console.log(JSON.stringify({ hiddenWhileOffline, hiddenAfterRecovery, rendersAfterRecovery, hiddenWhenDisabled: pip.hidden, rendersWhenDisabled: bevRenders }));
        """
        out = _run_node_vm([JS_DIR / "studio_overlays.js", JS_DIR / "interactive_canvas.js"], script)
        self.assertTrue(out["hiddenWhileOffline"])
        self.assertFalse(out["hiddenAfterRecovery"])
        self.assertEqual(out["rendersAfterRecovery"], 1)
        self.assertTrue(out["hiddenWhenDisabled"])
        self.assertEqual(out["rendersWhenDisabled"], 1)

    def test_studio_authoring_stays_visible_when_offline_unless_explicit(self) -> None:
        script = r"""
        let hudCalls = 0, hubCalls = 0;
        const canvas = makeEl('studio-drawing-canvas', { width: 640, height: 480 });
        sandbox.CameraManager = { getActiveCameras: () => [{ id: 'cam_off', status: 'offline' }] };
        sandbox.LivePlayer = { OFFLINE_POSTER_SVG: 'data:image/svg+xml;utf8,offline', isBurnedAnnotationMode: () => false };
        byId.set('live-stream-img', makeEl('live-stream-img', { src: 'data:image/svg+xml;utf8,offline' }));
        sandbox.CanvasHudOverlay = { drawCanvasHud: () => { hudCalls += 1; } };
        sandbox.HudHubManager = { isHubVisible: () => true, drawCustomHubs: () => { hubCalls += 1; } };
        sandbox.StudioCanvas.drawOverlay(canvas.getContext('2d'), canvas, 'idle', [], null, { activeCamera: 'cam_off', overlayVisibility: { hud: true } });
        const afterStudio = { hudCalls, hubCalls };
        sandbox.StudioCanvas.drawOverlay(canvas.getContext('2d'), canvas, 'idle', [], null, { activeCamera: 'cam_off', offline: true, overlayVisibility: { hud: true } });
        console.log(JSON.stringify({ afterStudio, afterExplicitOffline: { hudCalls, hubCalls } }));
        """
        out = _run_node_vm([JS_DIR / "unified_canvas_overlay.js", JS_DIR / "studio_canvas.js"], script)
        self.assertEqual(out["afterStudio"], {"hudCalls": 1, "hubCalls": 1})
        self.assertEqual(out["afterExplicitOffline"], {"hudCalls": 1, "hubCalls": 1})

    def test_hibernating_tile_clears_overlay_and_passes_camera_id(self) -> None:
        script = r"""
        let seenScene = null, wsClient = null;
        const ovCanvas = makeEl('ov', { width: 320, height: 180 }), badge = makeEl('badge', { textContent: 'ONLINE', className: 'tile-status-badge online' });
        const container = makeEl('box', { getBoundingClientRect: () => ({ width: 320, height: 180 }) });
        const tile = makeEl('tile', { getAttribute: (k) => (k === 'data-id' ? 'cam_hib' : ''), querySelector: (s) => ({ 'canvas.tile-overlay-canvas': ovCanvas, '.tile-status-badge': badge, '.tile-video-container': container }[s] || null) });
        const grid = makeEl('multi-grid-container', { querySelectorAll: () => [tile] });
        byId.set('multi-grid-container', grid); byId.set('video-wrapper', makeEl('video-wrapper'));
        sandbox.setInterval = () => 1; sandbox.clearInterval = () => {};
        sandbox.FrameSurface = function () { return { resetSeq: () => {}, setStatus: () => {}, destroy: () => {} }; };
        sandbox.MultiviewWsClient = wsClient = { isDegraded: () => false, subscribe: () => {}, unsubscribeAll: () => {}, getState: () => ({ connected: true }) };
        sandbox.UnifiedCanvasOverlay = { syncCanvasDpr: () => 1, computeCoverBox: () => ({ offsetX: 0, offsetY: 0, scale: 1 }), renderScene: (_ctx, sc) => { seenScene = sc; } };
        sandbox.CameraGrid.setGridMode('2x2', [{ id: 'cam_hib', name: 'H', status: 'online' }], 'cam_hib', () => {});
        sandbox.GridTileOverlay.handleTelemetry({ camera_id: 'cam_hib', fps: 10, tracks: [{ id: 1, bbox: [1, 1, 10, 10] }] }, grid);
        const beforeClears = clears.length;
        wsClient.onSourceStatus('cam_hib', 'hibernating', 'idle');
        console.log(JSON.stringify({ cameraId: seenScene?.cameraId, cleared: clears.length > beforeClears, badge: badge.textContent }));
        """
        out = _run_node_vm([JS_DIR / "multiview" / "grid_tile_overlay.js", JS_DIR / "camera_grid.js"], script)
        self.assertEqual((out["cameraId"], out["cleared"], out["badge"]), ("cam_hib", True, "HIBERNATING"))

    def test_studio_overlays_invalidates_scenario_and_drops_stale_fetches(self) -> None:
        script = r"""
        const pip = makeEl('live-bev-pip-canvas', { hidden: false }), cbBev = makeEl('overlay-toggle-bev_minimap', { checked: true });
        byId.set('live-bev-pip-canvas', pip); byId.set('overlay-toggle-bev_minimap', cbBev);
        let activeCam = 'cam_a', renderedZones = [], scenHits = 0, resolveOv, resolveScen;
        const state = { activeCamera: 'cam_other', overlays: { bev_minimap: true }, zones: [{ name: 'Z1', active: true }], tripwires: [] };
        sandbox.App = { getActiveCameraId: () => activeCam };
        sandbox.LivePlayer = { isBurnedAnnotationMode: () => false, OFFLINE_POSTER_SVG: 'off' };
        sandbox.CameraManager = { getActiveCameras: () => [{ id: activeCam, status: 'online' }] };
        sandbox.BEVMinimap = { render: (_c, _h, z) => { renderedZones = z || []; } };
        sandbox.StudioOverlays.init(() => state);
        sandbox.fetch = (u) => (u.includes('/overlays') ? new Promise((r) => { resolveOv = r; }) : new Promise((r) => { scenHits += 1; resolveScen = r; }));
        const pOv = sandbox.StudioOverlays.loadCameraOverlays('cam_a', { source: 'live' });
        sandbox.StudioOverlays.syncLiveBevPip(true); activeCam = 'cam_b';
        resolveOv({ ok: false, status: 404, json: async () => ({}) });
        resolveScen({ ok: true, json: async () => ({ zones: [{ name: 'Stale' }], tripwires: [] }) });
        (async () => {
          const flush = async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); };
          await pOv; await flush();
          const staleBev = state.overlays.bev_minimap, staleZones = renderedZones.map((z) => z.name);
          activeCam = 'cam_a'; let zoneVer = 'Fresh', freshHits = 0;
          sandbox.fetch = async (u) => (u.includes('/api/scenarios/zones/') ? { ok: true, json: async () => ({}) } : (freshHits += 1, { ok: true, json: async () => ({ zones: [{ name: zoneVer }], tripwires: [] }) }));
          sandbox.StudioOverlays.syncLiveBevPip(true); await flush();
          const firstZones = renderedZones.map((z) => z.name); zoneVer = 'Updated';
          await sandbox.StudioOverlays.toggleScenarioActive('zone', 'cam_a', 'Z1', false);
          sandbox.StudioOverlays.syncLiveBevPip(true); await flush();
          console.log(JSON.stringify({ staleBev, staleZones, firstZones, updatedZones: renderedZones.map((z) => z.name), freshHits, scenHits }));
        })();
        """
        out = _run_node_vm([JS_DIR / "studio_overlays.js"], script)
        self.assertEqual((out["staleBev"], out["staleZones"], out["firstZones"], out["updatedZones"], out["freshHits"]), (True, [], ["Fresh"], ["Updated"], 2))


if __name__ == "__main__":
    unittest.main()
