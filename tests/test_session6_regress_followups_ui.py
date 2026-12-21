"""Node VM regression tests for Session 6 perf regress-audit frontend follow-ups."""

import json
from pathlib import Path
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_node(js_body: str) -> dict:
    proc = subprocess.run(["node", "-"], input=js_body, capture_output=True, text=True, encoding="utf-8", check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestFrontendFollowups(unittest.TestCase):
    """Node VM checks for scrubber frame-0 readiness, reposition layer math, recording lock, and tile reflow cache."""

    def test_scrubber_overlay_renders_frame0_after_metadata(self) -> None:
        src = (REPO_ROOT / "dashboard/static/js/scrubber_overlay.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let draws = 0;
          const ctx = {{ save() {{}}, restore() {{}}, clearRect() {{}}, scale() {{}} }};
          const vp = {{ getBoundingClientRect: () => ({{ width: 640, height: 360 }}) }};
          const video = {{ currentTime: 0, videoWidth: 0, videoHeight: 0, paused: true, getBoundingClientRect: () => ({{ left: 0, top: 0, width: 640, height: 360 }}) }};
          const canvas = {{ parentElement: vp, width: 0, height: 0, style: {{}}, getContext: () => ctx }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.document = {{ readyState: 'complete', getElementById: (id) => id === 'scrubber-video-player' ? video : (id === 'scrubber-overlay-canvas' ? canvas : null) }};
          global.ScrubberOverlayRenderer = {{
            computeVideoRenderBox: () => ({{ offsetX: 0, offsetY: 0, renderW: 640, renderH: 360 }}),
            findClosestDetections: () => ({{ tracks: [{{ bbox: [1, 2, 3, 4] }}] }}),
            resolveScaleFactors: () => ({{ scaleX: 1, scaleY: 1 }}),
            renderLayerRecord: () => {{ draws += 1; }},
          }};
          {src}
          global.ScrubberOverlay.setDetections([{{ time: 0, tracks: [{{ bbox: [1, 2, 3, 4] }}] }}]);
          const beforeMeta = draws;
          video.videoWidth = 640; video.videoHeight = 360;
          global.ScrubberOverlay.render();
          console.log(JSON.stringify({{ beforeMeta, afterMeta: draws }}));
        """)
        self.assertEqual(out, {"beforeMeta": 0, "afterMeta": 1})

    def test_video_hud_reposition_uses_domrects_and_no_nan(self) -> None:
        hud = (REPO_ROOT / "dashboard/static/js/video_hud_overlay.js").read_text(encoding="utf-8")
        uco = (REPO_ROOT / "dashboard/static/js/unified_canvas_overlay.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          const layer = {{ style: {{}}, parentElement: {{ getBoundingClientRect: () => ({{ left: 10, top: 20, width: 800, height: 400 }}) }} }};
          const video = {{ videoWidth: 1600, videoHeight: 800, getBoundingClientRect: () => ({{ left: 10, top: 20, width: 800, height: 400 }}) }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.document = {{ readyState: 'loading', addEventListener() {{}}, getElementById: (id) => id === 'video-hud-reposition-layer' ? layer : (id === 'scrubber-video-player' ? video : null) }};
          {uco}
          {hud}
          const res = global.VideoHudOverlay.syncRepositionLayer();
          console.log(JSON.stringify({{ left: layer.style.left, top: layer.style.top, res }}));
        """)
        self.assertEqual(out["left"], "0px")
        self.assertEqual(out["top"], "0px")
        self.assertEqual(out["res"]["width"], 800)

    def test_rbac_lock_selectors_and_camera_recording_preserves_lock(self) -> None:
        guards = (REPO_ROOT / "dashboard/static/js/auth_view_guards.js").read_text(encoding="utf-8")
        rec = (REPO_ROOT / "dashboard/static/js/camera_recording.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          const recBtn = {{ disabled: true, dataset: {{ rbacViewLocked: '1' }}, title: 'Admin login required (VIEW mode)', className: '', setAttribute() {{}} }};
          const bar = {{ getAttribute: () => 'c1', setAttribute() {{}} }};
          global.window = global;
          global.AuthSession = {{ isAdmin: () => false }};
          global.addEventListener = () => {{}};
          global.document = {{ readyState: 'loading', addEventListener() {{}}, querySelectorAll: () => [], getElementById: (id) => id === 'btn-record-start' ? recBtn : (id === 'camera-recording-bar' ? bar : null) }};
          {guards}
          {rec}
          const sels = global.AuthViewGuards.getViewLockedSelectors();
          global.CameraRecording.applyStatusToDom({{ camera_id: 'c1', is_recording: false, status: 'idle' }});
          console.log(JSON.stringify({{ hasRec: sels.includes('#btn-record-start'), hasRepo: sels.includes('#btn-video-reposition-huds'), disabled: recBtn.disabled, title: recBtn.title }}));
        """)
        self.assertTrue(out["hasRec"])
        self.assertTrue(out["hasRepo"])
        self.assertTrue(out["disabled"])
        self.assertEqual(out["title"], "Admin login required (VIEW mode)")

    def test_grid_tile_overlay_caches_dimensions_and_preserves_view_title(self) -> None:
        src = (REPO_ROOT / "dashboard/static/js/multiview/grid_tile_overlay.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let rectCalls = 0;
          const container = {{ getBoundingClientRect: () => {{ rectCalls += 1; return {{ width: 320, height: 180 }}; }} }};
          const canvas = {{ parentElement: container, style: {{}}, getContext: () => ({{ clearRect() {{}} }}) }};
          const tile = {{ querySelector: (s) => s === '.tile-video-container' ? container : canvas }};
          const btn = {{ dataset: {{ armed: 'true', aiActive: 'true', tier: 'P1', rbacViewLocked: '1' }}, textContent: '🛡 AI ON', title: 'LOCK', classList: {{ toggle() {{}} }} }};
          global.window = global;
          global.AuthSession = {{ isAdmin: () => false }};
          global.ResizeObserver = class {{ observe() {{}} disconnect() {{}} }};
          global.UnifiedCanvasOverlay = {{ syncCanvasDpr() {{}}, computeCoverBox: () => ({{ offsetX: 0, offsetY: 0, scale: 1 }}), renderScene() {{}} }};
          {src}
          global.GridTileOverlay.renderTileTracks(tile, {{ camera_id: 'c1', tracks: [] }});
          global.GridTileOverlay.renderTileTracks(tile, {{ camera_id: 'c1', tracks: [] }});
          global.GridTileOverlay.applyArmedButtonUi(btn, true, 'P1', true);
          console.log(JSON.stringify({{ rectCalls, title: btn.title }}));
        """)
        self.assertEqual(out, {"rectCalls": 1, "title": "LOCK"})


if __name__ == "__main__":
    unittest.main()
