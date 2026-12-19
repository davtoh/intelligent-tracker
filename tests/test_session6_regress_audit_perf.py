"""Regression & performance tests from Session 6 regress-audit (backend + Node VM)."""

import asyncio
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.services.live_recording_metadata import capture_step_snapshot, create_live_stats
from dashboard.services.multiview.session import MultiviewSession
from dashboard.services.multiview.telemetry_sender import (
    _send_frame_without_cancel,
    build_multiview_telemetry,
)
from dashboard.services.multiview.thumbnail_cache import ThumbnailCache
from dashboard.services.stream_subscribers import StreamSubscriberRegistry
from dashboard.services.stream_worker import StreamWorker
from dashboard.services.stream_worker_io import AsyncThumbnailDispatcher
from dashboard.services.video_hud_timeline import create_hud_timeline_state, sample_hud_timeline_tick
from dashboard.services.video_library_metadata import clear_probe_video_cache, probe_video_cached
from intelligent_tracker import onnx_session_pool as pool_mod
from intelligent_tracker.analytics.engine import AnalyticsEngine
from intelligent_tracker.geometry.tripwire import Tripwire
from intelligent_tracker.geometry.zone_roi import ZoneROI
from intelligent_tracker.matching.session_gallery import SessionGalleryManager
from intelligent_tracker.pipeline import FrameStepResult
from intelligent_tracker.pipeline.analytics_scheduler import AnalyticsScheduler
from intelligent_tracker.reid.metrics import batch_cosine_similarity, normalize_gallery_rows
from intelligent_tracker.reid.onnx_extractor import OnnxReIDExtractor
from intelligent_tracker.video._dvr_ffmpeg_helpers import (
    sync_dvr_ring_disk,
    write_cfr_raw_frames,
    write_playlist_atomic,
)
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_node(js_body: str) -> dict:
    proc = subprocess.run(["node", "-e", js_body], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestDvrAndRecordingAuditFixes(unittest.TestCase):
    """Verify DVR concurrency safety, batch eviction, _evicted pruning, and event-loop offload."""

    def test_write_cfr_raw_frames_catches_closed_and_reentrant_errors(self) -> None:
        lock = threading.Lock()
        for exc in (ValueError("closed"), RuntimeError("reentrant")):
            stdin = MagicMock()
            stdin.write.side_effect = exc
            ok, count = write_cfr_raw_frames(MagicMock(stdin=stdin), b"abc", 2, lock)
            self.assertEqual((ok, count), (False, 0))

    def test_sync_dvr_ring_single_write_eviction_and_pruned_evicted_set(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dvr_dir = Path(tmp)
            (dvr_dir / "init.mp4").write_bytes(b"i" * 100)
            for idx in range(5):
                (dvr_dir / f"seg_{idx:06d}.m4s").write_bytes(b"x" * 600_000)
            with patch("intelligent_tracker.video._dvr_ffmpeg_helpers.write_playlist_atomic", wraps=write_playlist_atomic) as spy:
                res = sync_dvr_ring_disk(
                    dvr_dir=dvr_dir, max_storage_mb=1.0, segment_seconds=2,
                    evicted={"seg_999999.m4s"}, deferred_reap=[], last_disk_playlist="", endlist=False,
                )
            self.assertLessEqual(spy.call_count, 2)
            self.assertNotIn("seg_999999.m4s", res["evicted"])
            self.assertFalse((dvr_dir / "seg_000000.m4s").exists())

    def test_rolling_dvr_playlist_cached_and_endlist_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dvr_dir = Path(tmp) / "ring"
            dvr_dir.mkdir()
            (dvr_dir / "init.mp4").write_bytes(b"init")
            (dvr_dir / "seg_000000.m4s").write_bytes(b"seg0")
            cfg = DvrRingConfig(dvr_id="t1", dvr_dir=dvr_dir, output_path=Path(tmp) / "out.mp4", ffmpeg_bin="")
            writer = RollingDvrWriter(cfg)
            self.addCleanup(writer.release)
            writer.using_fallback = False
            writer._is_open = True
            with patch("intelligent_tracker.video.dvr_ring.sync_dvr_ring_disk", wraps=sync_dvr_ring_disk) as sync_spy:
                p1 = writer.get_playlist_text()
                p2 = writer.get_playlist_text()
                self.assertEqual(p1, p2)
                self.assertEqual(sync_spy.call_count, 1)
                writer._is_open = False
                p3 = writer.get_playlist_text()
                self.assertIn("#EXT-X-ENDLIST", p3)

    def test_camera_recording_router_offloads_to_thread(self) -> None:
        from dashboard.routers import camera_recording as cr_mod

        mgr = MagicMock(camera_id="c1")
        mgr.start_recording.return_value = {"camera_id": "c1", "is_recording": True, "status": "recording"}
        mgr.stop_recording.return_value = {"camera_id": "c1", "is_recording": False, "status": "stopped"}
        with patch.object(cr_mod, "_resolve_camera_stream", return_value=mgr), patch.object(
            cr_mod.asyncio, "to_thread", wraps=asyncio.to_thread,
        ) as to_thread_spy:
            asyncio.run(cr_mod.start_camera_recording("c1", None, None, None))
            asyncio.run(cr_mod.stop_camera_recording("c1", None, None))
        self.assertEqual(to_thread_spy.call_count, 2)

    def test_cfr_metadata_timestamps_and_hud_version_skip(self) -> None:
        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        step = FrameStepResult(frame=frame, tracks={}, frame_count=1, timestamp=10.0, fps=10.0)
        stats = create_live_stats()
        frames: list[dict] = []
        stats["had_tracks"] = True
        capture_step_snapshot(step, frame, {"fps": 20.0}, frames, stats, cfr_frames_written=41)
        self.assertEqual(frames[0]["frame"], 40)
        self.assertEqual(frames[0]["time"], 2.0)

        calls = [0]

        class _Owner:
            ver = 1
            def get_overlays(self):
                calls[0] += 1
                return {"hubs": {"canvas_hub": {"id": "canvas_hub", "x": 0.1, "y": 0.1, "visible": True}}}
            def get_overlays_version(self):
                return self.ver

        owner = _Owner()
        hud_state = create_hud_timeline_state(owner.get_overlays)
        self.assertEqual(calls[0], 1)
        self.assertFalse(sample_hud_timeline_tick(hud_state, 0.5))
        self.assertEqual(calls[0], 1)
        owner.ver = 2
        self.assertFalse(sample_hud_timeline_tick(hud_state, 1.0))
        self.assertEqual(calls[0], 2)

    def test_probe_video_cached_reuses_stat_key(self) -> None:
        clear_probe_video_cache()
        self.addCleanup(clear_probe_video_cache)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "clip.mp4"
            p.write_bytes(b"0" * 64)
            with patch(
                "dashboard.services.video_transcoder.VideoTranscodeService.probe_video",
                return_value={"codec": "h264", "duration": 2.0},
            ) as spy:
                a = probe_video_cached(str(p))
                a["codec"] = "mutated"
                b = probe_video_cached(str(p))
            self.assertEqual((spy.call_count, b["codec"]), (1, "h264"))


class TestMultiviewOnnxReidAndMemoryFixes(unittest.TestCase):
    """Verify thumbnail-only leases, wakeup, timeout safety, ONNX options, batching, and bounds."""

    def test_thumbnail_only_lease_skips_raw_jpeg_encode(self) -> None:
        reg = StreamSubscriberRegistry()
        reg.add_subscriber("mv_1", annotated=False, thumbnail_only=True)
        self.assertEqual(reg.subscriber_count, 1)
        self.assertFalse(reg.has_raw_subscribers)
        self.assertFalse(reg.has_annotated_subscribers)

        mgr = MagicMock(
            _lock=threading.Lock(), _stop_event=threading.Event(), _latest_raw_jpeg=b"raw", _latest_jpeg=b"ann",
            has_raw_subscribers=False, has_annotated_subscribers=False,
            _processing_mode_service=MagicMock(mode="full_realtime", scheduler=None),
            _recording_controller=MagicMock(is_recording=False), thumbnail_cache=ThumbnailCache("cam_mv"),
            camera_id="cam_mv", start_time=0.0, overlays={}, draw_heatmap=False,
            analytics=None, rsac_manager=None, event_bus=None, homography=None,
        )
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        step = FrameStepResult(frame=frame, tracks={}, frame_count=1, timestamp=1.0, fps=15.0)
        with patch("dashboard.services.stream_worker.cv2.imencode") as enc:
            StreamWorker(mgr)._process_single_frame(step)
        enc.assert_not_called()

    def test_async_thumbnail_dispatcher_notifies_after_encode(self) -> None:
        notified = threading.Event()
        mgr = MagicMock(camera_id="c_wake", thumbnail_cache=ThumbnailCache("c_wake"))
        mgr.notify_frame_ready.side_effect = notified.set
        mgr.thumbnail_cache.acquire_lease("s1", 320, 30.0)
        disp = AsyncThumbnailDispatcher(mgr)
        disp.start()
        self.addCleanup(disp.stop)
        disp.submit(np.full((48, 64, 3), 100, dtype=np.uint8), 3, 1.0)
        self.assertTrue(notified.wait(timeout=2.0))
        self.assertIsNotNone(mgr.thumbnail_cache.get_latest(320))

    def test_multiview_send_json_timeout_flush_guard_and_include_recording_false(self) -> None:
        async def run():
            ws = MagicMock()
            async def slow_json(_):
                await asyncio.sleep(0.2)
            ws.send_json = slow_json
            sess = MultiviewSession(ws, pool=None, stream_manager=None)
            sess._limits = MagicMock(send_timeout_s=0.02)
            sess._send_lock = asyncio.Lock()
            await sess._send_json({"type": "pong"})
            self.assertEqual(sess._slow_skips, 1)
            await sess._flush_camera("unsubscribed_cam", MagicMock(), 320)

            async def slow_bytes(_):
                await asyncio.sleep(0.2)
            ws.send_bytes = slow_bytes
            sess._active["cam_slow"] = (MagicMock(), 320)
            await _send_frame_without_cancel(sess, "cam_slow", 42, b"pkt")
            self.assertEqual(sess._last_sent_seq["cam_slow"], 42)
            await _send_frame_without_cancel(sess, "cam_dropped", 99, b"pkt")
            self.assertNotIn("cam_dropped", sess._last_sent_seq)

        asyncio.run(run())
        mgr = MagicMock()
        mgr.get_latest_telemetry.return_value = {"fps": 12.0, "active_tracks": []}
        build_multiview_telemetry("c1", mgr, seq=1)
        mgr.get_latest_telemetry.assert_called_once_with(include_recording=False)

    def test_onnx_pool_directml_and_spin_wait_options(self) -> None:
        captured: list = []
        def fake_ctor(_path, sess_options=None, providers=None):
            captured.append((sess_options, providers))
            return MagicMock()
        with patch("onnxruntime.InferenceSession", side_effect=fake_ctor):
            pool_mod._build_session("m.onnx", ["DirectMLExecutionProvider", "CPUExecutionProvider"], 2, 1)
        opts, _ = captured[0]
        self.assertFalse(opts.enable_mem_pattern)

    def test_reid_batch_extract_and_pre_normalized_metrics(self) -> None:
        ext = OnnxReIDExtractor.__new__(OnnxReIDExtractor)
        ext.input_width, ext.input_height, ext._dim = 8, 16, 4
        ext.expected_batch_size = 4
        ext.input_name, ext.output_name = "in", "out"
        ext.session = MagicMock()
        ext.session.run.return_value = [np.eye(4, dtype=np.float32)]
        crops = [np.full((20, 10, 3), i * 20, dtype=np.uint8) for i in range(3)]
        vecs = ext.extract_crops(crops)
        self.assertEqual((len(vecs), ext.session.run.call_count), (3, 1))
        gal = normalize_gallery_rows(np.array([[3.0, 4.0], [0.0, 5.0]], dtype=np.float32))
        s1 = batch_cosine_similarity(gal, np.array([1.0, 0.0], dtype=np.float32), pre_normalized=True)
        s2 = batch_cosine_similarity(gal, np.array([1.0, 0.0], dtype=np.float32), pre_normalized=False)
        np.testing.assert_allclose(s1, s2, atol=1e-5)

    def test_bounded_events_session_gallery_and_idle_refinement(self) -> None:
        eng = AnalyticsEngine()
        z = ZoneROI(polygon=[(0, 0), (10, 0), (10, 10), (0, 10)], name="z")
        tw = Tripwire(line_segment=((0, 0), (10, 10)), name="tw")
        for obj in (eng.events, z.event_history, tw.event_history):
            self.assertIsInstance(obj, deque)
            self.assertEqual(obj.maxlen, 500)
        sg = SessionGalleryManager(max_entities=3)
        for i in range(5):
            t = MagicMock(track_id=i, label="person", centroid=(i, i))
            sg.allocate_new_session_entity(t, np.ones(4, dtype=np.float32), float(i))
        self.assertEqual(len(sg.session_entities), 3)
        sched = AnalyticsScheduler(max_concurrent_inferences=2, global_fps_budget=100.0, idle_refinement_hook=MagicMock())
        sched.record_inference_start("a", now=1.0)
        sched.record_inference_start("b", now=1.0)
        self.assertFalse(sched.maybe_run_idle_refinement(now=1.1))


class TestFrontendAuditPerfFixes(unittest.TestCase):
    """Node VM checks for auth guards, binary search, scrubber caching, observers, and telemetry."""

    def test_auth_view_guards_ignores_telemetry_container_mutations(self) -> None:
        src = (REPO_ROOT / "dashboard/static/js/auth_view_guards.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let rafs = [], qsaCount = 0, obsCb = null;
          global.window = global;
          global.requestAnimationFrame = (fn) => {{ rafs.push(fn); return rafs.length; }};
          global.MutationObserver = class {{ constructor(cb) {{ obsCb = cb; }} observe() {{}} }};
          global.document = {{
            body: {{}},
            querySelectorAll: () => {{ qsaCount += 1; return []; }},
          }};
          {src}
          global.AuthViewGuards.init();
          const before = qsaCount;
          obsCb([{{ target: {{ id: 'zones-container', parentElement: null }}, addedNodes: [{{ nodeType: 1, querySelectorAll: () => [] }}] }}]);
          console.log(JSON.stringify({{ before, pendingRafs: rafs.length, after: qsaCount }}));
        """)
        self.assertEqual(out["pendingRafs"], 0)
        self.assertEqual(out["before"], out["after"])

    def test_grid_tile_overlay_disconnects_resize_observers(self) -> None:
        src = (REPO_ROOT / "dashboard/static/js/multiview/grid_tile_overlay.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let disconnected = 0;
          const tile = {{ querySelector: () => ({{ getBoundingClientRect: () => ({{ width: 320, height: 180 }}), getContext: () => ({{ clearRect() {{}} }}), style: {{}} }}) }};
          const container = {{ querySelectorAll: () => [tile] }};
          global.window = global;
          global.addEventListener = () => {{}};
          global.document = {{ getElementById: () => null }};
          global.ResizeObserver = class {{ observe() {{}} disconnect() {{ disconnected += 1; }} }};
          global.UnifiedCanvasOverlay = {{ syncCanvasDpr() {{}}, computeCoverBox: () => ({{ offsetX: 0, offsetY: 0, scale: 1 }}), renderScene() {{}} }};
          {src}
          global.GridTileOverlay.renderTileTracks(tile, {{ camera_id: 'c1', tracks: [] }});
          global.GridTileOverlay.disconnectAllObservers(container);
          console.log(JSON.stringify({{ disconnected }}));
        """)
        self.assertEqual(out["disconnected"], 1)

    def test_video_hud_overlay_binary_search_and_telemetry_memo(self) -> None:
        hud_src = (REPO_ROOT / "dashboard/static/js/video_hud_overlay.js").read_text(encoding="utf-8")
        tel_src = (REPO_ROOT / "dashboard/static/js/telemetry.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          global.window = global;
          global.addEventListener = () => {{}};
          global.document = {{ getElementById: () => null }};
          {hud_src}
          const sc = {{ hud_timeline: [{{ time: 0, hubs: {{ a: {{ x: 0.1 }} }} }}, {{ time: 2, hubs: {{ a: {{ x: 0.2 }} }} }}, {{ time: 5, hubs: {{ a: {{ x: 0.5 }} }} }}] }};
          const h0 = global.VideoHudOverlay.resolveHubsAtTime(sc, 1.5);
          const h2 = global.VideoHudOverlay.resolveHubsAtTime(sc, 2.0);
          const h5 = global.VideoHudOverlay.resolveHubsAtTime(sc, 9.0);
          let writes = 0;
          const zEl = {{ set innerHTML(v) {{ writes += 1; this._h = v; }}, get innerHTML() {{ return this._h; }} }};
          global.document = {{ getElementById: (id) => id === 'zones-container' ? zEl : null }};
          {tel_src}
          global.TelemetryGateway.renderZones([{{ name: 'Z', occupancy: 1, capacity_limit: 5, active: true }}]);
          global.TelemetryGateway.renderZones([{{ name: 'Z', occupancy: 1, capacity_limit: 5, active: true }}]);
          console.log(JSON.stringify({{ h0: h0.a.x, h2: h2.a.x, h5: h5.a.x, writes }}));
        """)
        self.assertEqual(out, {"h0": 0.1, "h2": 0.2, "h5": 0.5, "writes": 1})


if __name__ == "__main__":
    unittest.main()
