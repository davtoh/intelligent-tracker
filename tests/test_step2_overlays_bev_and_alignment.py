"""Step 2 Milestone 2 tests: Live/Studio BEV projection (OBS-056) & recorded MP4 alignment (OBS-057)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from dashboard.services.stream_recording import StreamRecordingController
from intelligent_tracker.world.entity_bridge import WorldEntityBridge
from intelligent_tracker.world.graph import WorldGraph
from intelligent_tracker.world.minimap import WorldTacticalMinimap
from intelligent_tracker.world.nodes import CameraNode

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE_BIN = shutil.which("node")


def _run_node_vm(script: str) -> dict[str, Any]:
    """Execute a Node.js VM harness script and return parsed JSON stdout."""
    proc = subprocess.run(
        [NODE_BIN or "node", "-"],
        input=script,
        capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip())


def _read_js(rel_path: str) -> str:
    with open(os.path.join(REPO_ROOT, rel_path), encoding="utf-8") as fh:
        return fh.read()


@dataclass
class _StubTrack:
    track_id: int
    bbox: list[float]
    class_name: str = "car"
    confidence: float = 0.9
    entity_id: int | None = None
    session_id: int | None = None

    @property
    def centroid(self) -> tuple[float, float]:
        return (self.bbox[0] + self.bbox[2] / 2.0, self.bbox[1] + self.bbox[3] / 2.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id, "bbox": list(self.bbox),
            "class_name": self.class_name, "confidence": self.confidence,
        }


@dataclass
class _StubStep:
    timestamp: float
    frame: np.ndarray
    tracks: list[_StubTrack] = field(default_factory=list)


class TestStep2RecordedAlignmentBackend(unittest.TestCase):
    """Backend tests for OBS-057: CFR rel_time, bbox resolution parity, and empty-track clear."""

    def test_cfr_rel_time_bbox_rescaling_and_empty_transition(self) -> None:
        """Recorded snapshots use CFR PTS, rescale mismatched inference frames, and emit empty keyframes."""
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = StreamRecordingController(camera_id="cam_rec", output_dir=tmp, auto_transcode=False)
            self.addCleanup(lambda: ctrl.finalize_if_active())
            ctrl.start(fps=25.0, resolution=(1280, 720))

            base_ts = 1700000000.0
            wall_dts = [0.0, 0.13, 0.27, 0.42, 0.58]
            for idx, dt in enumerate(wall_dts):
                out_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
                inf_frame = np.zeros((360, 640, 3), dtype=np.uint8)
                tracks = [_StubTrack(1, [50.0 + idx * 20.0, 100.0, 40.0, 30.0])] if idx < 3 else []
                ctrl.write_frame(out_frame, annotated_frame=out_frame, step_res=_StubStep(base_ts + dt, inf_frame, tracks))

            recs = list(ctrl._recorded_frames)
            ctrl.stop()

        self.assertEqual([r["time"] for r in recs], [0.0, 0.04, 0.08, 0.12])
        self.assertEqual(recs[0]["source_resolution"], [1280, 720])
        # 640x360 -> 1280x720 scales bbox by 2x (delta == 0.0px <= 2px)
        self.assertEqual(recs[0]["tracks"][0]["bbox"], [100.0, 200.0, 80.0, 60.0])
        self.assertEqual(recs[2]["tracks"][0]["bbox"], [180.0, 200.0, 80.0, 60.0])
        # Frame 3 emits explicit empty keyframe; frame 4 does not duplicate empty records
        self.assertEqual(recs[3]["tracks"], [])


class TestStep2BevProjectionBackend(unittest.TestCase):
    """Backend tests for OBS-056: unenrolled Car ephemeral tracks, >=5 Hz updates, and EventBus throttle."""

    def test_unenrolled_moving_car_syncs_in_bounds_at_high_hz_with_throttled_events(self) -> None:
        """Moving unenrolled Car syncs into WorldGraph within bounds at >=5 Hz while EventBus stays <=2 Hz."""
        events: list[Any] = []

        class _Bus:
            def publish(self, ev: Any) -> None:
                events.append(ev)

        wg = WorldGraph(event_bus=_Bus())
        wg.register_camera(CameraNode(camera_id="cam_live", name="Live Cam", source="0"))
        bridge = WorldEntityBridge(wg, sync_interval=0.5, position_sync_interval=0.12)

        base_ts = 1700000000.0
        positions: list[tuple[float, float]] = []
        for i in range(10):
            t = base_ts + i * 0.1
            trk = _StubTrack(7, [80.0 + i * 45.0, 180.0, 80.0, 60.0], class_name="car")
            bridge.sync_camera_tracks("cam_live", {7: trk}, timestamp=t)
            ent = wg.get_node("trk:cam_live:7", node_type="entity")
            self.assertIsNotNone(ent)
            xy = ent.global_xy
            if xy and (not positions or positions[-1] != xy):
                positions.append(xy)

        hz = (len(positions) - 1) / 0.9
        self.assertGreaterEqual(hz, 5.0)
        state_events = [e for e in events if getattr(e, "event_type", "") == "world_entity_state_changed"]
        self.assertLessEqual(len(state_events), 3)

        tel = WorldTacticalMinimap(wg).build_world_minimap_telemetry()
        b = tel["bounds"]
        self.assertEqual(len(tel["entities"]), 1)
        ex, ey = tel["entities"][0]["global_xy"]
        self.assertTrue(b["min_x"] <= ex <= b["max_x"] and b["min_y"] <= ey <= b["max_y"])


@unittest.skipUnless(NODE_BIN, "node binary required for JS VM tests")
class TestStep2FrontendOverlaysAndBevVM(unittest.TestCase):
    """Node VM tests for OBS-056 (live BEV PiP + studio polling) & OBS-057 (empty-track clear + alignment)."""

    def test_scrubber_empty_keyframe_clears_immediately_and_preserves_alignment(self) -> None:
        """ScrubberOverlayRenderer returns empty keyframe cleanly without snapping to stale neighbor."""
        src = _read_js("dashboard/static/js/scrubber_overlay_renderer.js")
        script = f"""
const vm = require('vm');
const ctx = vm.createContext({{ window: {{}} }});
vm.runInContext({json.dumps(src)}, ctx);
const R = ctx.window.ScrubberOverlayRenderer;
const dets = [
  {{ time: 0.0, source_resolution: [1280, 720], tracks: [{{ track_id: 1, bbox: [100, 200, 80, 60] }}] }},
  {{ time: 0.04, source_resolution: [1280, 720], tracks: [{{ track_id: 1, bbox: [140, 200, 80, 60] }}] }},
  {{ time: 0.08, source_resolution: [1280, 720], tracks: [] }},
  {{ time: 0.30, source_resolution: [1280, 720], tracks: [{{ track_id: 2, bbox: [300, 200, 80, 60] }}] }},
];
const atActive = R.findClosestDetections(dets, 0.04, 0.35);
const atCleared = R.findClosestDetections(dets, 0.14, 0.35);
const box = R.computeVideoRenderBox({{ left: 0, top: 0, width: 640, height: 480 }}, {{ left: 0, top: 0 }}, 1280, 720);
const scales = R.resolveScaleFactors(box.renderW, box.renderH, atActive, 1280, 720);
console.log(JSON.stringify({{
  activeCount: atActive.tracks.length,
  clearedCount: atCleared ? atCleared.tracks.length : 0,
  offsetY: box.offsetY,
  renderW: box.renderW,
  renderH: box.renderH,
  scaleX: scales.scaleX,
  scaleY: scales.scaleY,
}}));
"""
        res = _run_node_vm(script)
        self.assertEqual(res["activeCount"], 1)
        self.assertEqual(res["clearedCount"], 0)
        self.assertAlmostEqual(res["offsetY"], 60.0, places=2)
        self.assertAlmostEqual(res["scaleX"], 0.5, places=4)
        self.assertAlmostEqual(res["scaleY"], 0.5, places=4)

    def test_live_bev_pip_redraws_on_telemetry_and_resolves_source_resolution(self) -> None:
        """BEVMinimap resolves tel.source_resolution and InteractiveCanvas triggers live BEV PiP redraw."""
        bev_src = _read_js("dashboard/static/js/bev_minimap.js")
        ic_src = _read_js("dashboard/static/js/interactive_canvas.js")
        script = f"""
const vm = require('vm');
let pipRedraws = 0;
const noop = () => {{}};
const mockCtx = {{ clearRect: noop, fillRect: noop, strokeRect: noop, beginPath: noop, moveTo: noop, lineTo: noop, stroke: noop, fill: noop, arc: noop, closePath: noop, fillText: noop }};
const pipCanvas = {{ width: 200, height: 200, hidden: false, getContext: () => mockCtx }};
const liveCanvas = {{ width: 640, height: 360, style: {{ width: '640px', height: '360px' }}, getContext: () => mockCtx }};
const doc = {{ getElementById: (id) => (id === 'live-bev-pip-canvas' ? pipCanvas : null) }};
const win = {{
  latestTelemetry: {{ camera_id: 'cam_1', source_resolution: [1280, 720], active_tracks: [{{ id: 7, bbox: [640, 360, 80, 60], entity_name: 'Car' }}] }},
  UnifiedCanvasOverlay: {{
    DEFAULT_VISIBILITY: {{ bboxes: true }},
    resolveScaleFactors: () => ({{ scaleX: 0.5, scaleY: 0.5 }}),
    renderScene: noop,
  }},
  LivePlayer: {{ isPaused: () => false, isBurnedAnnotationMode: () => false }},
  StudioOverlays: {{ syncLiveBevPip: (en) => {{ if (en) pipRedraws += 1; }} }},
}};
const ctx = vm.createContext({{ window: win, document: doc }});
vm.runInContext({json.dumps(bev_src)}, ctx);
vm.runInContext({json.dumps(ic_src)}, ctx);
const dims = ctx.window.BEVMinimap.resolveSourceDimensions(null, 'cam_1');
ctx.window.InteractiveCanvas.drawOverlay(mockCtx, liveCanvas, {{ naturalWidth: 1280, naturalHeight: 720 }}, win.latestTelemetry.active_tracks, null, {{ sourceRes: [1280, 720] }});
ctx.window.LivePlayer.isPaused = () => true;
ctx.window.InteractiveCanvas.drawOverlay(mockCtx, liveCanvas, {{ naturalWidth: 1280, naturalHeight: 720 }}, win.latestTelemetry.active_tracks, null, {{ sourceRes: [1280, 720] }});
console.log(JSON.stringify({{ dims, pipRedraws }}));
"""
        res = _run_node_vm(script)
        self.assertEqual(res["dims"], {"srcW": 1280, "srcH": 720})
        self.assertEqual(res["pipRedraws"], 1)

    def test_world_minimap_polls_under_200ms_when_studio_active_and_pauses_when_hidden(self) -> None:
        """WorldTacticalMinimapView polls <=200ms when #tab-studio is active and pauses when hidden."""
        wm_src = _read_js("dashboard/static/js/world_minimap.js")
        script = f"""
const vm = require('vm');
let fetchCount = 0;
let nowMs = 1000;
let tabActive = true;
const noop = () => {{}};
const mockCtx = {{ clearRect: noop, fillRect: noop, beginPath: noop, moveTo: noop, lineTo: noop, stroke: noop, fill: noop, arc: noop, closePath: noop, fillText: noop, save: noop, restore: noop, setLineDash: noop }};
const canvas = {{ width: 320, height: 320, getContext: () => mockCtx }};
const tabEl = {{ classList: {{ contains: (c) => c === 'active' && tabActive }} }};
const doc = {{ getElementById: (id) => (id === 'tab-studio' ? tabEl : null) }};
const win = {{}};
const fakeDate = {{ now: () => nowMs }};
const fakeFetch = async () => {{
  fetchCount += 1;
  return {{ ok: true, json: async () => ({{ bounds: {{ min_x: -2, max_x: 14, min_y: -8, max_y: 8 }}, cameras: [{{ camera_id: 'cam_1', world_pose: {{ origin_x: 0, origin_y: 0, yaw_deg: 0 }} }}], zones: [], entities: [{{ world_entity_id: 'trk:cam_1:7', name: 'car', calibrated: false, global_xy: [4.2, 1.1] }}] }}) }};
}};
const ctx = vm.createContext({{ window: win, document: doc, Date: fakeDate, fetch: fakeFetch, console }});
vm.runInContext({json.dumps(wm_src)}, ctx);
(async () => {{
  const WM = ctx.window.WorldTacticalMinimapView;
  await WM.fetchAndRender(canvas, 'cam_1', null, []);
  nowMs += 190;
  await WM.fetchAndRender(canvas, 'cam_1', null, []);
  const activeFetches = fetchCount;
  tabActive = false;
  nowMs += 500;
  await WM.fetchAndRender(canvas, 'cam_1', null, []);
  console.log(JSON.stringify({{ activeFetches, hiddenFetches: fetchCount }}));
}})();
"""
        res = _run_node_vm(script)
        self.assertEqual(res["activeFetches"], 2)
        self.assertEqual(res["hiddenFetches"], 2)


if __name__ == "__main__":
    unittest.main()
