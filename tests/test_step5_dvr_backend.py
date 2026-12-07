"""Unit and API tests for Step 5 Milestone 1: Rolling CMAF/fMP4 DVR & Live Video Seek."""

from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import cv2
from fastapi.testclient import TestClient
import numpy as np

from dashboard.app import app
import dashboard.dependencies as deps
from dashboard.services.dvr_service import DvrService, get_dvr_service, set_dvr_service, validate_dvr_asset_name
from dashboard.services.stream_recording import StreamRecordingController
from dashboard.services.stream_telemetry import build_stream_telemetry
from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
from intelligent_tracker.video.seek_helper import apply_pending_seek, compute_video_duration_s
from intelligent_tracker.video.source import VideoSource


def _make_bgr_frame(idx: int, width: int = 160, height: int = 120) -> np.ndarray:
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    x = (idx * 9) % max(1, width - 32)
    arr[:, x : x + 32, 1] = 200
    arr[10:50, 10:60, 0] = (idx * 13) % 255
    return arr


def _write_temp_mp4(path: Path, frames: int = 15, fps: float = 15.0) -> None:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (160, 120))
    for i in range(frames):
        writer.write(_make_bgr_frame(i, 160, 120))
    writer.release()


class TestRollingDvrWriter(unittest.TestCase):
    """Tests for RollingDvrWriter ring eviction, deferred reap, remux, and fallback."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_dvr_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_ffmpeg_missing_falls_back_to_pipeline_video_writer(self) -> None:
        cfg = DvrRingConfig(
            dvr_id="cam_fb",
            dvr_dir=self.root / ".dvr" / "cam_fb",
            output_path=self.root / "fallback.mp4",
            fps=15.0,
            resolution=(160, 120),
            ffmpeg_bin="",
        )
        writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        self.assertTrue(writer.using_fallback)
        self.assertTrue(writer.is_open)
        for i in range(5):
            self.assertTrue(writer.write(_make_bgr_frame(i)))
        writer.release()
        self.assertFalse(writer.is_open)
        self.assertTrue((self.root / "fallback.mp4").exists())
        self.assertEqual(writer.snapshot()["frames_written"], 5)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not available")
    def test_byte_cap_eviction_and_lossless_mp4_remux(self) -> None:
        dvr_dir = self.root / ".dvr" / "cam_evict"
        out_mp4 = self.root / "remuxed.mp4"
        cfg = DvrRingConfig(
            dvr_id="cam_evict",
            dvr_dir=dvr_dir,
            output_path=out_mp4,
            fps=15.0,
            resolution=(160, 120),
            segment_seconds=1,
            max_storage_mb=0.015,  # ~15 KB cap to force eviction across 4s of video
        )
        writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        self.assertFalse(writer.using_fallback)
        for i in range(60):  # 4 seconds at 15 FPS -> ~4 segments
            self.assertTrue(writer.write(_make_bgr_frame(i)))
        writer.release()
        manifest = writer.dvr_manifest()
        self.assertFalse(manifest["active"])
        self.assertGreaterEqual(manifest["evicted_count"], 1)
        self.assertTrue(manifest["remux_ok"])
        self.assertTrue(out_mp4.exists())
        self.assertGreater(out_mp4.stat().st_size, 0)
        playlist = writer.get_playlist_text()
        self.assertIn("#EXT-X-ENDLIST", playlist)
        self.assertIn('#EXT-X-MAP:URI="init.mp4"', playlist)

    def test_windows_deferred_reap_on_permission_error(self) -> None:
        dvr_dir = self.root / ".dvr" / "cam_reap"
        dvr_dir.mkdir(parents=True, exist_ok=True)
        (dvr_dir / "init.mp4").write_bytes(b"ftyp" + b"\x00" * 64)
        seg0 = dvr_dir / "seg_000000.m4s"
        seg1 = dvr_dir / "seg_000001.m4s"
        seg0.write_bytes(b"\x01" * 16384)
        seg1.write_bytes(b"\x02" * 16384)

        cfg = DvrRingConfig(
            dvr_id="cam_reap",
            dvr_dir=dvr_dir,
            output_path=self.root / "reap.mp4",
            fps=15.0,
            resolution=(160, 120),
            segment_seconds=2,
            max_storage_mb=0.02,  # ~20 KB -> must evict seg0
            ffmpeg_bin="",
        )
        writer = RollingDvrWriter(cfg)
        self.addCleanup(writer.release)
        writer.using_fallback = False

        real_unlink = Path.unlink
        calls = {"seg0_blocked": 0}

        def flaky_unlink(path_obj: Path, *args, **kwargs):
            if path_obj.name == "seg_000000.m4s" and calls["seg0_blocked"] == 0:
                calls["seg0_blocked"] += 1
                raise PermissionError("Simulated Windows file lock")
            return real_unlink(path_obj, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            writer._enforce_cap_and_sync(endlist=False)
            self.assertEqual(len(writer._deferred_reap), 1)
            self.assertIn("seg_000000.m4s", writer._evicted)
            # Second tick succeeds and clears deferred reap queue
            writer._enforce_cap_and_sync(endlist=False)
            self.assertEqual(len(writer._deferred_reap), 0)
            self.assertFalse(seg0.exists())
            self.assertTrue(seg1.exists())


class TestVideoSourceSeek(unittest.TestCase):
    """Tests for VideoSource.request_seek(), compute_video_duration_s, and apply_pending_seek."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_seek_")
        self.addCleanup(self._tmp.cleanup)
        self.mp4 = Path(self._tmp.name) / "sample.mp4"
        _write_temp_mp4(self.mp4, frames=30, fps=15.0)

    def test_synthetic_source_is_not_seekable(self) -> None:
        vs = VideoSource(source="synthetic", width=160, height=120, fps_limit=15.0)
        self.assertFalse(vs.is_seekable)
        self.assertFalse(vs.request_seek(1.0))

    def test_file_source_duration_and_apply_pending_seek(self) -> None:
        vs = VideoSource(source=str(self.mp4), loop_video=True)
        self.assertTrue(vs.is_seekable)
        cap = cv2.VideoCapture(str(self.mp4))
        self.addCleanup(cap.release)
        dur = compute_video_duration_s(cap, 15.0, True)
        self.assertIsNotNone(dur)
        self.assertGreater(dur or 0.0, 1.5)
        vs._cap = cap
        vs._duration_s = dur
        vs.source_fps = 15.0
        self.assertTrue(vs.request_seek(1.0))
        self.assertTrue(apply_pending_seek(vs))
        self.assertEqual(vs.seek_seq, 1)
        self.assertAlmostEqual(vs.last_media_time_s or 0.0, 1.0, places=1)


class TestDvrAndSeekApi(unittest.TestCase):
    """API tests for /api/dvr/*, POST /api/cameras/{id}/seek, telemetry, and /api/videos."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_dvr_api_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_dvr = get_dvr_service()
        self.dvr_svc = DvrService()
        set_dvr_service(self.dvr_svc)
        app.state.dvr_service = self.dvr_svc
        self.addCleanup(self._restore_state)
        self.client = TestClient(app)

    def _restore_state(self) -> None:
        self.dvr_svc.clear()
        set_dvr_service(self._orig_dvr)
        app.state.dvr_service = self._orig_dvr

    def _register_fake_dvr(self, dvr_id: str = "cam1_abc123", camera_id: str = "cam1") -> Path:
        dvr_dir = self.root / ".dvr" / dvr_id
        dvr_dir.mkdir(parents=True, exist_ok=True)
        (dvr_dir / "init.mp4").write_bytes(b"ftypisom" + b"\x00" * 32)
        (dvr_dir / "seg_000000.m4s").write_bytes(b"moof" + b"\x01" * 64)
        m3u8 = (
            "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n"
            "#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-MAP:URI=\"init.mp4\"\n"
            "#EXTINF:2.000000,\nseg_000000.m4s\n"
        )
        (dvr_dir / "index.m3u8").write_text(m3u8, encoding="utf-8")
        writer = MagicMock()
        writer.dvr_dir = dvr_dir
        writer.started_at = 1700000000.0
        writer.get_playlist_text.return_value = m3u8
        writer.dvr_manifest.return_value = {
            "dvr_id": dvr_id, "active": True, "using_fallback": False,
            "segment_seconds": 2, "segment_count": 1, "evicted_count": 0,
            "deferred_reap_count": 0, "window_start_sec": 0.0, "window_end_sec": 2.0,
            "duration_s": 2.0, "ring_bytes": 108, "max_storage_mb": 512.0,
            "playlist_url": f"/api/dvr/{dvr_id}/hls/index.m3u8", "remux_ok": False,
        }
        self.dvr_svc.register_session(dvr_id, camera_id, f"{camera_id}_live.mp4", writer)
        return dvr_dir

    def test_dvr_sessions_manifest_mime_and_path_traversal_rejection(self) -> None:
        self._register_fake_dvr("cam1_live01", "cam1")
        r_list = self.client.get("/api/dvr/sessions?active_only=true")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.json()["sessions"]), 1)

        r_man = self.client.get("/api/dvr/cam1_live01/manifest")
        self.assertEqual(r_man.status_code, 200)
        self.assertEqual(r_man.json()["dvr_id"], "cam1_live01")

        r_m3u8 = self.client.get("/api/dvr/cam1_live01/hls/index.m3u8")
        self.assertEqual(r_m3u8.status_code, 200)
        self.assertIn("application/vnd.apple.mpegurl", r_m3u8.headers["content-type"])

        r_init = self.client.get("/api/dvr/cam1_live01/hls/init.mp4")
        self.assertEqual(r_init.status_code, 200)
        self.assertIn("video/mp4", r_init.headers["content-type"])

        r_seg = self.client.get("/api/dvr/cam1_live01/hls/seg_000000.m4s")
        self.assertEqual(r_seg.status_code, 200)
        self.assertIn("video/iso.segment", r_seg.headers["content-type"])

        for bad in ("../secret.txt", "..\\secret.txt", "nested/seg_000000.m4s", "evil.exe"):
            with self.assertRaises(ValueError):
                validate_dvr_asset_name(bad)
        r_bad = self.client.get("/api/dvr/cam1_live01/hls/evil.exe")
        self.assertEqual(r_bad.status_code, 400)
        r_trav = self.client.get("/api/dvr/cam1_live01/hls/sub/seg_000000.m4s")
        self.assertEqual(r_trav.status_code, 400)

    def test_post_camera_seek_resets_zone_tripwire_and_rejects_non_seekable(self) -> None:
        zone = SimpleNamespace(current_occupants={1: 100.0})
        analytics = SimpleNamespace(_prev_centroids={1: (10, 20)}, zones={"z1": zone})
        tracker = MagicMock()
        vs_seek = SimpleNamespace(is_seekable=True, duration_s=12.5, request_seek=MagicMock(return_value=True))
        sm_seek = SimpleNamespace(
            camera_id="file_cam", video_source=vs_seek,
            _pipeline_bundle=SimpleNamespace(analytics=analytics, tracker=tracker, world_bridge=None),
        )
        vs_live = SimpleNamespace(is_seekable=False, duration_s=None, request_seek=MagicMock(return_value=False))
        sm_live = SimpleNamespace(camera_id="rtsp_cam", video_source=vs_live, _pipeline_bundle=None)
        fake_pool = MagicMock()
        fake_pool.get_stream.side_effect = lambda cid: {"file_cam": sm_seek, "rtsp_cam": sm_live}.get(cid)

        from dashboard.dependencies import get_camera_pool

        self.client.app.dependency_overrides[get_camera_pool] = lambda: fake_pool
        try:
            r_ok = self.client.post("/api/cameras/file_cam/seek", json={"offset_sec": 4.2})
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json()["offset_sec"], 4.2)
            vs_seek.request_seek.assert_called_once_with(4.2)
            self.assertEqual(zone.current_occupants, {})
            self.assertEqual(analytics._prev_centroids, {})
            tracker.reset.assert_called_once()

            r_live = self.client.post("/api/cameras/rtsp_cam/seek", json={"offset_sec": 2.0})
            self.assertEqual(r_live.status_code, 400)

            r_missing = self.client.post("/api/cameras/unknown_cam/seek", json={"offset_sec": 2.0})
            self.assertEqual(r_missing.status_code, 404)
        finally:
            self.client.app.dependency_overrides.pop(get_camera_pool, None)

    def test_telemetry_includes_media_offset_and_dvr_and_videos_lists_active_dvr(self) -> None:
        self._register_fake_dvr("cam1_rec99", "cam1")
        vs = SimpleNamespace(last_media_time_s=3.25, duration_s=30.0, is_seekable=True)
        mgr = SimpleNamespace(
            camera_id="cam1", video_source=vs, detector=None, homography=None,
            overlays={}, analytics=None, event_bus=None, _processing_mode_service=None,
            is_armed=False, get_recording_status=lambda: {"is_recording": True},
        )
        tel = build_stream_telemetry(mgr, {}, 1700000001.0, 20.0, (120, 160, 3), 5)
        self.assertEqual(tel["media_offset_sec"], 3.25)
        self.assertEqual(tel["media_duration_s"], 30.0)
        self.assertTrue(tel["is_seekable"])
        self.assertIsNotNone(tel["dvr"])
        self.assertEqual(tel["dvr"]["dvr_id"], "cam1_rec99")

        with patch("dashboard.routers.videos.VIDEOS_DIR", str(self.root)):
            r_vids = self.client.get("/api/videos")
        self.assertEqual(r_vids.status_code, 200)
        items = r_vids.json()
        self.assertTrue(any(
            it.get("is_recording") is True
            and it.get("dvr_id") == "cam1_rec99"
            and it.get("dvr_playlist_url") == "/api/dvr/cam1_rec99/hls/index.m3u8"
            and it.get("web_compatible") is True
            for it in items
        ))

    def test_stream_recording_controller_uses_custom_writer_factory_unchanged(self) -> None:
        fake_writer = MagicMock()
        fake_writer.is_open = True
        fake_writer.write.return_value = True
        fake_writer.snapshot.return_value = {"frames_written": 1, "codec": "mp4v", "size_bytes": 128}
        ctrl = StreamRecordingController(
            camera_id="cam_custom", output_dir=str(self.root),
            writer_factory=lambda *a, **kw: fake_writer, auto_transcode=False,
        )
        status = ctrl.start(fps=15.0, resolution=(160, 120))
        self.assertTrue(status["is_recording"])
        self.assertIsNone(status.get("dvr_id"))
        ctrl.stop()


if __name__ == "__main__":
    unittest.main()
