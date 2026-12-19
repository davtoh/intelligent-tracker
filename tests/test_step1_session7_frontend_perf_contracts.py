"""Node VM contract tests for Step 1 Session 7 M3 frontend perf & Session 6 cleanups."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC = REPO_ROOT / "dashboard" / "static"
JS = STATIC / "js"


def _run_node(js_body: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node executable not available")
    proc = subprocess.run([node, "-"], input=js_body, capture_output=True, text=True, encoding="utf-8", check=False, timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep1Session7FrontendPerfContracts(unittest.TestCase):
    """Covers OBS-166 rAF coalescing, DOMRect caching, reflow guards, and AUD-27 contracts."""

    def test_live_render_scheduler_coalesces_raf_and_caches_rects(self) -> None:
        src = (JS / "live_render_scheduler.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let rafQueue = [], rafId = 0, roCb = null, rectCalls = 0, draws = 0;
          const listeners = {{}};
          global.window = global;
          global.requestAnimationFrame = (fn) => {{ rafQueue.push(fn); return ++rafId; }};
          global.cancelAnimationFrame = () => {{ rafQueue = []; }};
          global.addEventListener = (t, fn) => {{ (listeners[t] ||= []).push(fn); }};
          global.ResizeObserver = class {{ constructor(cb) {{ roCb = cb; }} observe() {{}} }};
          {src}
          const el = {{ getBoundingClientRect: () => {{ rectCalls += 1; return {{ left: 0, top: 0, width: 640, height: 360 }}; }} }};
          for (let i = 0; i < 30; i += 1) global.LiveRenderScheduler.schedule(() => {{ draws += 1; }});
          const beforeRaf = draws;
          const pending = rafQueue.slice(); rafQueue = [];
          pending.forEach((fn) => fn());
          const r1 = global.LiveRenderScheduler.getRect(el);
          const r2 = global.LiveRenderScheduler.getRect(el);
          roCb([{{ target: el }}]);
          const r3 = global.LiveRenderScheduler.getRect(el);
          console.log(JSON.stringify({{ beforeRaf, afterRaf: draws, rectCalls, w: r1.width, w2: r2.width, w3: r3.width }}));
        """)
        self.assertEqual(out, {"beforeRaf": 0, "afterRaf": 1, "rectCalls": 2, "w": 640, "w2": 640, "w3": 640})

    def test_app_routes_telemetry_via_scheduler_and_avoids_forced_reconnect(self) -> None:
        app_src = (STATIC / "app.js").read_text(encoding="utf-8")
        html_src = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn("live_render_scheduler.js", html_src)
        self.assertLess(html_src.index("live_render_scheduler.js"), html_src.index("interactive_canvas.js"))
        self.assertIn("LiveRenderScheduler.schedule(syncCanvas)", app_src)
        self.assertIn("attachLiveStream(false)", app_src)
        self.assertIn("LiveRenderScheduler?.getRect", app_src)

    def test_interactive_canvas_uses_cached_rects_and_toggle_refs(self) -> None:
        sched_src = (JS / "live_render_scheduler.js").read_text(encoding="utf-8")
        ic_src = (JS / "interactive_canvas.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let rectCalls = 0, idLookups = 0;
          const cb = {{ checked: true, isConnected: true }};
          const bar = {{ addEventListener() {{}} }};
          const parent = {{ getBoundingClientRect: () => {{ rectCalls += 1; return {{ left: 0, top: 0, width: 640, height: 480 }}; }} }};
          const videoImg = {{ parentElement: parent, clientWidth: 640, clientHeight: 480, naturalWidth: 640, naturalHeight: 480, getBoundingClientRect: () => {{ rectCalls += 1; return {{ left: 0, top: 0, width: 640, height: 480 }}; }} }};
          const ctx = {{ clearRect() {{}} }};
          const canvas = {{ style: {{}}, width: 640, height: 480, getContext: () => ctx }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.ResizeObserver = class {{ observe() {{}} }};
          global.UnifiedCanvasOverlay = {{ DEFAULT_VISIBILITY: {{ bboxes: true, zones: true }}, computeContainBox: () => ({{ offsetX: 0, offsetY: 0, renderW: 640, renderH: 480 }}), syncCanvasDpr() {{}}, resolveScaleFactors: () => ({{ scaleX: 1, scaleY: 1 }}), renderScene() {{}} }};
          global.document = {{ getElementById: (id) => {{ if (id.startsWith('overlay-toggle-')) {{ idLookups += 1; return cb; }} if (id === 'live-overlay-control-bar') return bar; return null; }} }};
          {sched_src}
          {ic_src}
          global.InteractiveCanvas.syncSize(videoImg, canvas);
          global.InteractiveCanvas.syncSize(videoImg, canvas);
          global.InteractiveCanvas.drawOverlay(ctx, canvas, videoImg, [], null, {{}});
          global.InteractiveCanvas.drawOverlay(ctx, canvas, videoImg, [], null, {{}});
          console.log(JSON.stringify({{ rectCalls, idLookups }}));
        """)
        self.assertEqual(out["rectCalls"], 2)
        self.assertEqual(out["idLookups"], 2)

    def test_telemetry_and_ui_helpers_skip_steady_state_reflows(self) -> None:
        tel_src = (JS / "telemetry.js").read_text(encoding="utf-8")
        helper_src = (JS / "app_ui_helpers.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let scrollReads = 0, helperScrollReads = 0;
          const makeTxt = (inc) => ({{ dataset: {{}}, textContent: '', title: '', get scrollWidth() {{ inc(); return 100; }}, get clientWidth() {{ return 120; }} }});
          const txt = makeTxt(() => {{ scrollReads += 1; }});
          const hTxt = makeTxt(() => {{ helperScrollReads += 1; }});
          global.window = global;
          global.TextTruncationManager = {{ apply() {{}}, clear() {{}} }};
          global.document = {{ getElementById: (id) => id === 'connection-status-text' ? txt : null }};
          {tel_src}
          global.TelemetryGateway.updateConnectionStatus({{ status: 'online', camera_id: 'cam_01' }}, 'cam_01');
          global.TelemetryGateway.updateConnectionStatus({{ status: 'online', camera_id: 'cam_01' }}, 'cam_01');
          global.TelemetryGateway.updateConnectionStatus({{ status: 'online', camera_id: 'cam_01' }}, 'cam_01');
          {helper_src}
          global.AppUIHelpers.syncConnectionStatusTruncation(hTxt, 'Connected (cam_01)', 24);
          global.AppUIHelpers.syncConnectionStatusTruncation(hTxt, 'Connected (cam_01)', 24);
          console.log(JSON.stringify({{ scrollReads, helperScrollReads }}));
        """)
        self.assertEqual(out["scrollReads"], 1)
        self.assertEqual(out["helperScrollReads"], 1)

    def test_studio_get_state_and_no_stale_readonly_copy(self) -> None:
        studio_src = (STATIC / "studio.js").read_text(encoding="utf-8")
        hud_hub_src = (JS / "hud_hub_manager.js").read_text(encoding="utf-8")
        self.assertNotIn("read-only", studio_src.lower())
        out = _run_node(f"""
          let docListeners = {{}}, changeCb = null, pillCalls = 0;
          const sel = {{ value: 'clip.mp4', selectedOptions: [{{ parentElement: {{ label: 'Recorded Videos' }}, textContent: 'clip.mp4' }}], addEventListener: (t, fn) => {{ if (t === 'change') changeCb = fn; }} }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.document = {{ readyState: 'loading', addEventListener: (t, fn) => {{ docListeners[t] = fn; }}, getElementById: (id) => id === 'studio-camera-select' ? sel : null, querySelectorAll: () => [] }};
          {studio_src}
          {hud_hub_src}
          global.HudHubManager.bindStudioControls();
          const st = global.Studio.getState();
          console.log(JSON.stringify({{ hasGetState: typeof global.Studio.getState === 'function', mode: st.mode, hasHudMgr: Boolean(global.HudHubManager), hasChange: Boolean(changeCb) }}));
        """)
        self.assertTrue(out["hasGetState"])
        self.assertEqual(out["mode"], "idle")
        self.assertTrue(out["hasChange"])

    def test_video_hud_overlay_observer_and_active_class(self) -> None:
        hud_src = (JS / "video_hud_overlay.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          const observed = [], classes = new Set();
          const btn = {{ attrs: {{}}, setAttribute(k, v) {{ this.attrs[k] = v; }}, classList: {{ toggle: (c, on) => on ? classes.add(c) : classes.delete(c) }}, addEventListener() {{}} }};
          const vp = {{ getBoundingClientRect: () => ({{ left: 0, top: 0, width: 800, height: 400 }}) }};
          const video = {{ videoWidth: 1600, videoHeight: 800, currentTime: 0, getBoundingClientRect: () => ({{ left: 0, top: 0, width: 800, height: 400 }}) }};
          const layer = {{ style: {{}}, hidden: true, innerHTML: '', parentElement: vp }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.ResizeObserver = class {{ constructor() {{}} observe(el) {{ observed.push(el); }} disconnect() {{}} }};
          global.document = {{ readyState: 'loading', addEventListener() {{}}, getElementById: (id) => id === 'video-hud-reposition-layer' ? layer : (id === 'scrubber-video-player' ? video : (id === 'btn-video-reposition-huds' ? btn : null)) }};
          {hud_src}
          global.VideoHudOverlay.syncRepositionLayer();
          global.VideoHudOverlay.setRepositionActive(true);
          const activeOn = classes.has('active') && btn.attrs['aria-pressed'] === 'true';
          global.VideoHudOverlay.setRepositionActive(false);
          const activeOff = !classes.has('active') && btn.attrs['aria-pressed'] === 'false';
          console.log(JSON.stringify({{ observedCount: observed.length, activeOn, activeOff }}));
        """)
        self.assertEqual(out, {"observedCount": 2, "activeOn": True, "activeOff": True})

    def test_live_player_studio_fallback_and_bev_track_id(self) -> None:
        lp_src = (JS / "live_player.js").read_text(encoding="utf-8")
        bev_src = (JS / "bev_minimap.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          const labels = [];
          const ctx = {{ clearRect() {{}}, fillRect() {{}}, strokeRect() {{}}, beginPath() {{}}, moveTo() {{}}, lineTo() {{}}, stroke() {{}}, arc() {{}}, fill() {{}}, fillText: (t) => labels.push(String(t)) }};
          const canvas = {{ width: 320, height: 240, getContext: () => ctx }};
          const studioImg = {{ dataset: {{}}, src: '' }};
          global.window = global;
          global.latestTelemetry = {{ camera_id: 'cam_01', active_tracks: [{{ track_id: 42, bbox: [10, 10, 20, 40] }}] }};
          global.document = {{ getElementById: () => null }};
          {lp_src}
          {bev_src}
          global.LivePlayer.attachStudioStream(studioImg, 'cam_01');
          global.BEVMinimap.render(canvas, null, [], 'cam_01');
          console.log(JSON.stringify({{ studioSrc: studioImg.src, hasTrack42: labels.includes('#42') }}));
        """)
        self.assertIn("/stream/cam_01?annotated=false&t=", out["studioSrc"])
        self.assertTrue(out["hasTrack42"])

    def test_process_monitor_dedupes_boot_fetch(self) -> None:
        pm_src = (JS / "process_monitor.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          (async () => {{
            let fetches = 0, currentRole = 'VIEW'; const listeners = {{}};
            const makeEl = () => ({{ style: {{}}, classList: {{ toggle() {{}} }}, dataset: {{}}, textContent: '', innerHTML: '', hidden: false, addEventListener() {{}} }});
            global.window = global;
            global.addEventListener = (t, fn) => {{ (listeners[t] ||= []).push(fn); }};
            global.document = {{ readyState: 'loading', addEventListener() {{}}, getElementById: () => makeEl(), querySelector: () => null }};
            global.fetch = async () => {{ fetches += 1; return {{ ok: true, json: async () => ({{ role: currentRole, summary: {{}}, jobs: [], dvr_rings: [], live_ai: {{}} }}) }}; }};
            {pm_src}
            global.ProcessMonitor.init();
            (listeners['auth-session-changed'] || []).forEach((fn) => fn({{ detail: {{ role: 'VIEW', subject: 'anon', authenticated: false }} }}));
            await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
            const afterBoot = fetches;
            (listeners['auth-session-changed'] || []).forEach((fn) => fn({{ detail: {{ role: 'VIEW', subject: 'anon', authenticated: false }} }}));
            await Promise.resolve(); await Promise.resolve();
            const afterSameAuth = fetches;
            currentRole = 'ADMIN';
            (listeners['auth-session-changed'] || []).forEach((fn) => fn({{ detail: {{ role: 'ADMIN', subject: 'admin', authenticated: true }} }}));
            await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
            console.log(JSON.stringify({{ afterBoot, afterSameAuth, afterRoleChange: fetches }}));
          }})();
        """)
        self.assertEqual(out, {"afterBoot": 1, "afterSameAuth": 1, "afterRoleChange": 2})


if __name__ == "__main__":
    unittest.main()
