"""Backend regression tests for Session 6 perf regress-audit P0/P1 follow-up fixes."""

import asyncio
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from dashboard.routers import dvr as dvr_router
from dashboard.routers import video_jobs as vj_router
from dashboard.routers import videos as videos_router
from dashboard.services.multiview.telemetry_sender import MultiviewTelemetrySender
from dashboard.services.multiview.thumbnail_cache import ThumbnailCache, maybe_update_manager_thumbnail
from dashboard.services.recording_dvr_bridge import is_stream_dvr_owner
from dashboard.services.stream_media import StreamMediaMixin
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.services.stream_subscribers import StreamSubscriberRegistry
from dashboard.services.stream_worker_io import AsyncThumbnailDispatcher
from intelligent_tracker.analytics.engine import AnalyticsEngine
from intelligent_tracker.geometry.zone_roi import ZoneROI
from intelligent_tracker.matching.gallery import GalleryMatcher
from intelligent_tracker.matching.session_gallery import SessionGalleryManager
from intelligent_tracker.reid.onnx_extractor import OnnxReIDExtractor
from intelligent_tracker.tracker import Track
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter


class _FakeGalleryDB:
    def __init__(self) -> None:
        self.n = 1
        self.sig_calls = 0

    def get_signatures(self, entity_id=None, anchors_only=False):
        if entity_id is None and not anchors_only:
            self.sig_calls += 1
        return [{"id": i, "entity_id": i, "crop_path": "", "embedding": np.ones(4, dtype=np.float32)} for i in range(self.n)]

    def add_sighting(self, **_kw):
        pass

    def update_entity_signature(self, *_a, **_kw):
        pass

    def get_gallery_embeddings(self, expected_dim=None):
        n = self.n
        return np.ones((n, 4), dtype=np.float32), list(range(n)), [f"E{i}" for i in range(n)], ["person"] * n


class _FakeExt:
    embedding_dim = 4

    def extract(self, _frame, _bbox):
        return np.ones(4, dtype=np.float32)


def _call_catch(fn, errs: list[Exception]) -> None:
    try:
        fn()
    except Exception as exc:
        errs.append(exc)


class TestP0BackendFollowups(unittest.TestCase):
    """Verify P0 backend follow-up fixes: thumbnails, DVR eviction, gallery lock, analytics count, videos router."""

    def test_thumbnail_cache_bool_stops_duplicate_notify(self) -> None:
        cache = ThumbnailCache("c_dup")
        cache.acquire_lease("s1", 320, 1.0)
        mgr = MagicMock(camera_id="c_dup", thumbnail_cache=cache)
        frame = np.full((32, 32, 3), 80, dtype=np.uint8)
        self.assertTrue(maybe_update_manager_thumbnail(mgr, frame, 1, 1.0, mono_s=10.0))
        self.assertFalse(maybe_update_manager_thumbnail(mgr, frame, 2, 1.1, mono_s=10.1))

        notified: list[int] = []
        mgr.notify_frame_ready.side_effect = lambda: notified.append(1)
        disp = AsyncThumbnailDispatcher(mgr)
        disp.start()
        self.addCleanup(disp.stop)
        disp.submit(frame, 3, 1.2, mono_s=10.2)
        time.sleep(0.08)
        self.assertEqual(len(notified), 0)

    def test_dvr_evicted_count_is_cumulative_and_fallback_refreshes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dvr_dir = Path(tmp) / "ring"
            dvr_dir.mkdir()
            (dvr_dir / "init.mp4").write_bytes(b"i" * 64)
            for idx in range(4):
                (dvr_dir / f"seg_{idx:06d}.m4s").write_bytes(b"x" * 700_000)
            cfg = DvrRingConfig(
                dvr_id="cum1", dvr_dir=dvr_dir, output_path=Path(tmp) / "out.mp4",
                max_storage_mb=1.0, ffmpeg_bin="",
            )
            writer = RollingDvrWriter(cfg)
            self.addCleanup(writer.release)
            writer.using_fallback = False
            writer._is_open = True
            writer._enforce_cap_and_sync(endlist=False)
            m1 = writer.dvr_manifest()
            self.assertGreaterEqual(m1["evicted_count"], 2)
            self.assertEqual(len(writer._evicted), 0)
            writer._enforce_cap_and_sync(endlist=False)
            self.assertEqual(writer.dvr_manifest()["evicted_count"], m1["evicted_count"])
            writer._is_open = False
            self.assertFalse(writer.dvr_manifest()["active"])

    def test_gallery_atomic_reload_concurrent_with_match_tracks(self) -> None:
        db = _FakeGalleryDB()
        matcher = GalleryMatcher(
            db=db, extractor=_FakeExt(), reid_threshold=0.5,
            auto_session_gallery=False, auto_adaptive_memory=False,
        )
        self.assertEqual(db.sig_calls, 1)
        errors: list[Exception] = []
        stop = threading.Event()

        def reloader():
            while not stop.is_set():
                try:
                    db.n = 1 if db.n == 3 else 3
                    matcher.reload_gallery()
                except Exception as exc:
                    errors.append(exc)

        t = threading.Thread(target=reloader, daemon=True)
        t.start()
        try:
            frame = np.zeros((32, 32, 3), dtype=np.uint8)
            for i in range(60):
                trk = Track(track_id=1, bbox=(0, 0, 20, 20), label="person", confidence=0.9)
                trk.hits = 5
                matcher.match_tracks({1: trk}, frame, timestamp=float(i))
        finally:
            stop.set()
            t.join(timeout=2.0)
        self.assertEqual(errors, [])

    def test_analytics_engine_total_events_exceeds_maxlen(self) -> None:
        eng = AnalyticsEngine(heatmap_enabled=False)
        eng.add_zone(ZoneROI(polygon=[(0, 0), (100, 0), (100, 100), (0, 100)], name="z1"))
        for i in range(260):
            t_in = {1: Track(track_id=1, bbox=(10, 10, 20, 20), label="person", confidence=0.9)}
            eng.update(t_in, timestamp=float(i * 2))
            eng.update({}, timestamp=float(i * 2 + 1))
        summary = eng.export_summary()
        self.assertEqual(len(eng.events), 500)
        self.assertGreater(summary["total_events_recorded"], 500)

    def test_videos_router_delete_guards_active_recording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vp = Path(tmp) / "rec.mp4"
            vp.write_bytes(b"mp4")
            with patch.object(videos_router, "VIDEOS_DIR", tmp), patch.object(
                videos_router, "active_recording_conflict", return_value=MagicMock(status_code=409),
            ):
                resp = asyncio.run(videos_router.delete_video("rec.mp4", pool=None, sm=None))
            self.assertEqual(resp.status_code, 409)
            self.assertTrue(vp.exists())


class TestP1BackendFollowups(unittest.TestCase):
    """Verify P1 backend follow-ups: overlays version, multiview seq, dvr alias, heartbeat, dvr owner, stop race, dynamic ONNX, session eviction."""

    def test_overlays_version_getter_and_multiview_seq_guard(self) -> None:
        class _Host(StreamMediaMixin):
            def __init__(self) -> None:
                self._lock = threading.RLock()
                self.overlays = {"hubs": {}}
                self._overlays_version = 0

        h = _Host()
        self.assertEqual(h.get_overlays_version(), 0)
        sender = MultiviewTelemetrySender()
        sender.enqueue_frame("c1", 7, b"bytes")
        self.assertTrue(sender.has_seq("c1", 7))
        sender.clear_camera("c1")
        self.assertFalse(sender.has_seq("c1", 7))

    def test_dvr_rejects_primary_default_alias(self) -> None:
        pool = SimpleNamespace(camera_configs={"cam_a": {}}, streams={"cam_a": object()})
        self.assertIsNone(dvr_router._resolve_camera_stream("primary", pool))
        self.assertIsNone(dvr_router._resolve_camera_stream("default", pool))
        self.assertIsNotNone(dvr_router._resolve_camera_stream("cam_a", pool))

    def test_heartbeat_reregisters_expired_not_removed_subscriber(self) -> None:
        resumed: list[int] = []
        reg = StreamSubscriberRegistry(resume_callback=lambda: resumed.append(1), lease_ttl=0.05)
        reg.add_subscriber("sub_a", annotated=False)
        time.sleep(0.08)
        self.assertEqual(reg.subscriber_count, 0)
        reg.heartbeat_subscriber("sub_a")
        self.assertEqual(reg.subscriber_count, 1)
        self.assertTrue(reg.has_raw_subscribers)
        reg.remove_subscriber("sub_a")
        reg.heartbeat_subscriber("sub_a")
        self.assertEqual(reg.subscriber_count, 0)

    def test_is_stream_dvr_owner_and_stop_during_start(self) -> None:
        non_dvr_ctrl = SimpleNamespace(_active_meta={"dvr_id": None})
        stream = SimpleNamespace(is_recording=True, _recording_controller=non_dvr_ctrl, get_recording_status=lambda: {"dvr_id": None})
        self.assertFalse(is_stream_dvr_owner(stream, "orphan_1"))

        entered, release = threading.Event(), threading.Event()
        fake_writer = MagicMock(is_open=True)
        fake_writer.snapshot.return_value = {"frames_written": 0}

        def slow_create(*_a, **_kw):
            entered.set()
            release.wait(timeout=2.0)
            return fake_writer, None

        with tempfile.TemporaryDirectory() as tmp:
            ctrl = StreamRecordingController("c_race", output_dir=tmp, auto_transcode=False)
            errs: list[Exception] = []
            with patch("dashboard.services.stream_recording.create_recording_writer", side_effect=slow_create):
                t = threading.Thread(target=lambda: _call_catch(ctrl.start, errs), daemon=True)
                t.start()
                self.assertTrue(entered.wait(timeout=2.0))
                self.assertIsNone(ctrl.finalize_if_active())
                release.set()
                t.join(timeout=2.0)
            self.assertFalse(ctrl.is_recording)
            self.assertTrue(fake_writer.release.called)

    def test_video_jobs_offloads_cancel_and_reports(self) -> None:
        fake_mgr = MagicMock()
        fake_mgr.get_job.return_value = SimpleNamespace(created_by="admin")
        req = SimpleNamespace(state=SimpleNamespace(auth=SimpleNamespace(role=vj_router.Role.ADMIN, subject="admin")))
        with patch.object(vj_router, "get_video_job_manager", return_value=fake_mgr), patch.object(
            vj_router.asyncio, "to_thread", wraps=asyncio.to_thread,
        ) as spy, patch.object(vj_router, "list_report_runs", return_value=[]):
            asyncio.run(vj_router.cancel_video_job("j1", req))
            asyncio.run(vj_router.get_video_reports("clip.mp4"))
        self.assertGreaterEqual(spy.call_count, 2)

    def test_dynamic_batch_onnx_and_session_gallery_eviction_clears_active_id(self) -> None:
        ext = OnnxReIDExtractor.__new__(OnnxReIDExtractor)
        ext.input_width, ext.input_height, ext._dim = 8, 16, 4
        ext.expected_batch_size, ext._is_dynamic_batch = 16, True
        ext.input_name, ext.output_name = "in", "out"
        seen_shapes: list[tuple] = []
        ext.session = MagicMock()
        ext.session.run.side_effect = lambda _o, feed: (seen_shapes.append(feed["in"].shape), [np.eye(len(feed["in"]), 4, dtype=np.float32)])[1]
        vecs = ext.extract_crops([np.ones((20, 10, 3), dtype=np.uint8) for _ in range(3)])
        self.assertEqual((len(vecs), seen_shapes[0][0]), (3, 3))

        sg = SessionGalleryManager(max_entities=2)
        t1 = SimpleNamespace(track_id=1, label="person", centroid=(0, 0), session_id=None, identity_label=None, missed_frames=0)
        t2 = SimpleNamespace(track_id=2, label="person", centroid=(1, 1), session_id=None, identity_label=None, missed_frames=0)
        t3 = SimpleNamespace(track_id=3, label="person", centroid=(2, 2), session_id=None, identity_label=None, missed_frames=0)
        sg.allocate_new_session_entity(t1, np.ones(4, dtype=np.float32), 1.0, {1: t1})
        sg.allocate_new_session_entity(t2, np.ones(4, dtype=np.float32), 2.0, {1: t1, 2: t2})
        sg.allocate_new_session_entity(t3, np.ones(4, dtype=np.float32), 3.0, {1: t1, 2: t2, 3: t3})
        self.assertIsNone(t1.session_id)


if __name__ == "__main__":
    unittest.main()
