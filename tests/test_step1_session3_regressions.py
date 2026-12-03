"""Step 1 Milestone 1 regression tests: OBS-071 (#review), OBS-095 (#gallery), OBS-058 (#timeline)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from dashboard.routers.analytics import _fetch_entities_summary
from dashboard.routers.review import _enrich_review_item, _fetch_review_queue_page
from dashboard.services.analytics_query_service import enrich_sighting
from intelligent_tracker.active_learning import ActiveLearningManager
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.enrollment import UniversalEnrollmentManager
from intelligent_tracker.matching._gallery_signals import emit_periodic_sighting
from intelligent_tracker.reid import MockFeatureExtractor
from intelligent_tracker.tracker import Track

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_node_script(script: str) -> dict:
    """Execute a Node.js snippet and parse its JSON stdout."""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    res = subprocess.run(
        [node],
        input=script,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(f"Node VM test failed (rc={res.returncode}):\n{res.stderr}\n{res.stdout}")
    return json.loads(res.stdout.strip().splitlines()[-1])


class TestStep1ReviewThumbnailRegression(unittest.TestCase):
    """OBS-071: #review crop persistence under TRACKER_CROPS_DIR + video: camera IDs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crops_dir = os.path.join(self._tmp.name, "crops")
        self.db = TrackerDB(db_path=os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)

    def test_video_camera_id_crop_saved_in_tracker_crops_dir_without_colon(self) -> None:
        """Batch review items with camera_id='video:sample.mp4' save valid JPEG in TRACKER_CROPS_DIR."""
        frame = np.full((240, 320, 3), 140, dtype=np.uint8)
        track = Track(track_id=7, bbox=(60, 40, 80, 100), label="person")
        with patch.dict(os.environ, {"TRACKER_CROPS_DIR": self.crops_dir}):
            al_mgr = ActiveLearningManager(db=self.db, debounce_interval=0.0)
            review_id = al_mgr.consider_candidate(
                track=track, frame=frame, similarity=0.55,
                camera_id="video:sample.mp4", timestamp=1700000100.0,
                video_filename="sample.mp4", media_offset_sec=12.5,
            )
        self.assertIsNotNone(review_id)
        item = self.db.get_review_item(int(review_id))
        assert item is not None
        crop_path = item["crop_path"]
        self.assertTrue(os.path.isfile(crop_path))
        self.assertEqual(os.path.abspath(os.path.dirname(crop_path)), os.path.abspath(self.crops_dir))
        self.assertNotIn(":", os.path.basename(crop_path))

    def test_review_queue_serializes_crop_url_and_entity_avatar_fallback(self) -> None:
        """_fetch_review_queue_page attaches crop_url/image_url and falls back to entity signature."""
        ent_id = self.db.add_entity(name="Alex", category="person")
        self.db.add_signature(
            entity_id=ent_id,
            embedding=np.ones(16, dtype=np.float32),
            crop_path=r"C:\tmp\crops\entity_alex_1.jpg",
            is_anchor=1,
            locked=1,
        )
        rid_crop = self.db.add_review_item(
            camera_id="cam_01", track_id=1, crop_path=r"data\crops\review_cam_01_1.jpg",
            suggested_entity_id=ent_id, suggested_name="Alex", similarity=0.58,
        )
        rid_empty = self.db.add_review_item(
            camera_id="video:demo.mp4", track_id=2, crop_path="",
            suggested_entity_id=ent_id, suggested_name="Alex", similarity=0.52,
        )
        page = _fetch_review_queue_page(self.db, "pending", 20, 0, None, None, "newest")
        by_id = {row["id"]: row for row in page["items"]}
        self.assertEqual(by_id[rid_crop]["crop_url"], "/crops/review_cam_01_1.jpg")
        self.assertEqual(by_id[rid_crop]["image_url"], "/crops/review_cam_01_1.jpg")
        self.assertEqual(by_id[rid_empty]["crop_url"], "/crops/entity_alex_1.jpg")
        self.assertEqual(by_id[rid_empty]["avatar_url"], "/crops/entity_alex_1.jpg")
        detail = _enrich_review_item(self.db.get_review_item(rid_empty) or {}, self.db)
        self.assertEqual(detail["crop_url"], "/crops/entity_alex_1.jpg")


class TestStep1EnrollmentAvatarPersistence(unittest.TestCase):
    """OBS-095: Newly enrolled entity ROI avatar persists under TRACKER_CROPS_DIR across reloads."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crops_dir = os.path.join(self._tmp.name, "session_crops")
        self.db = TrackerDB(db_path=os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)

    def test_enroll_taxi_roi_persists_in_tracker_crops_dir_and_survives_reload(self) -> None:
        """Enrolling 'Taxi #1' writes ROI crop to TRACKER_CROPS_DIR and /entities resolves it."""
        crop = np.full((64, 96, 3), (0, 210, 255), dtype=np.uint8)
        with patch.dict(os.environ, {"TRACKER_CROPS_DIR": self.crops_dir}):
            mgr = UniversalEnrollmentManager(db=self.db, extractor=MockFeatureExtractor())
            res = mgr.enroll(
                name="Taxi #1", category="vehicle", crop=crop,
                video_filename="street.mp4", media_offset_sec=4.2,
            )
        crop_path = res["crop_path"]
        self.assertTrue(os.path.isfile(crop_path))
        self.assertEqual(os.path.abspath(os.path.dirname(crop_path)), os.path.abspath(self.crops_dir))
        self.assertNotIn("#", os.path.basename(crop_path))
        self.assertEqual(res["crop_url"], f"/crops/{os.path.basename(crop_path)}")
        # Add a second non-anchor signature with empty crop_path to confirm anchor thumbnail wins.
        self.db.add_signature(
            entity_id=int(res["entity_id"]),
            embedding=np.ones(64, dtype=np.float32),
            crop_path="",
            is_anchor=0,
            locked=0,
        )
        entities = _fetch_entities_summary(self.db, None)
        taxi = next(e for e in entities if e["id"] == res["entity_id"])
        self.assertEqual(taxi["thumbnail_url"], res["crop_url"])


class TestStep1TimelineSightingCrops(unittest.TestCase):
    """OBS-058: Sighting crops unpack (x, y, w, h) correctly and distinguish real vs fallback crops."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crops_dir = os.path.join(self._tmp.name, "sighting_crops")
        self.db = TrackerDB(db_path=os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)

    def test_emit_periodic_sighting_saves_xywh_crop_even_when_x_gt_w(self) -> None:
        """Track.bbox=(400, 300, 80, 120) must crop [300:420, 400:480], not return empty."""
        ent_id = self.db.add_entity(name="Runner", category="person")
        self.db.add_signature(
            entity_id=ent_id, embedding=np.ones(16, dtype=np.float32),
            crop_path=os.path.join(self.crops_dir, "entity_runner_avatar.jpg"),
            is_anchor=1, locked=1,
        )
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        frame[300:420, 400:480] = (10, 200, 50)
        track = Track(track_id=12, bbox=(400, 300, 80, 120), label="person")
        matcher = SimpleNamespace(
            db=self.db, sighting_interval=1.0, _last_sighting_time={},
            video_filename="", current_media_offset_sec=None, run_id="", camera_id="cam_01",
            fts_index=None, crops_dir=None,
        )
        with patch.dict(os.environ, {"TRACKER_CROPS_DIR": self.crops_dir}):
            ok1 = emit_periodic_sighting(
                matcher, entity_id=ent_id, name="Runner", category="person",
                track=track, confidence=0.91, source="cam_01", zone_id="lobby",
                timestamp=1700000010.0, frame=frame,
            )
            ok2 = emit_periodic_sighting(
                matcher, entity_id=ent_id, name="Runner", category="person",
                track=track, confidence=0.88, source="cam_01", zone_id="lobby",
                timestamp=1700000015.0, frame=frame,
            )
        self.assertTrue(ok1 and ok2)
        rows = self.db.query_sightings(entity_id=ent_id, limit=10)
        self.assertEqual(len(rows), 2)
        paths = [r["snapshot_path"] for r in rows]
        self.assertNotEqual(paths[0], paths[1])
        for p in paths:
            self.assertTrue(os.path.isfile(p))
            img = cv2.imread(p)
            assert img is not None
            self.assertEqual(img.shape[:2], (120, 80))
        enriched = enrich_sighting(rows[0], self.db)
        self.assertFalse(enriched["snapshot_is_fallback"])
        self.assertIn("sighting_", enriched["snapshot_url"])

    def test_enrich_sighting_marks_entity_avatar_fallback_when_no_snapshot(self) -> None:
        """Sightings without snapshot_path fall back to entity avatar and flag snapshot_is_fallback."""
        ent_id = self.db.add_entity(name="Visitor", category="person")
        self.db.add_signature(
            entity_id=ent_id, embedding=np.ones(16, dtype=np.float32),
            crop_path=r"C:\session\crops\entity_visitor_anchor.jpg",
            is_anchor=1, locked=1,
        )
        self.db.add_sighting(
            entity_id=ent_id, track_id=3, source="cam_02", timestamp=1700000020.0,
            zone_id="gate", bbox=(10, 10, 40, 60), confidence=0.85, snapshot_path="",
        )
        row = self.db.query_sightings(entity_id=ent_id, limit=1)[0]
        enriched = enrich_sighting(row, self.db)
        self.assertTrue(enriched["snapshot_is_fallback"])
        self.assertEqual(enriched["snapshot_url"], "/crops/entity_visitor_anchor.jpg")


def _build_preview_vm_script(review_js: str, timeline_js: str) -> str:
    """Build Node VM script rendering #review and #timeline cards."""
    return (
        "const vm = require('vm');\n"
        "const reviewContainer = { innerHTML: '', querySelectorAll: () => [] };\n"
        "const timelineList = { innerHTML: '', querySelectorAll: () => [] };\n"
        "const elements = { 'review-queue-container': reviewContainer, 'sightings-timeline-list': timelineList };\n"
        "const ctx = {\n"
        "  window: { location: { hash: '' } },\n"
        "  document: { getElementById: (id) => elements[id] || null, querySelectorAll: () => [], addEventListener: () => {} },\n"
        "  fetch: async (url) => ({\n"
        "    ok: true,\n"
        "    json: async () => url.startsWith('/api/review/queue')\n"
        "      ? { total: 2, total_pending: 2, items: [\n"
        "          { id: 1, track_id: 4, camera_id: 'video:demo.mp4', status: 'pending', similarity: 0.55, image_url: '/crops/review_video_demo.mp4_4.jpg' },\n"
        "          { id: 2, track_id: 5, camera_id: 'cam_01', status: 'pending', similarity: 0.51, crop_path: '' },\n"
        "        ] }\n"
        "      : { total: 1, has_more: false, items: [\n"
        "          { id: 9, track_id: 12, entity_name: 'Runner', entity_category: 'person', source: 'cam_01', snapshot_url: '/crops/sighting_1_12.jpg', confidence: 0.9 },\n"
        "        ] },\n"
        "  }),\n"
        "  setTimeout: () => 0, clearTimeout: () => {}, console,\n"
        "};\n"
        "ctx.window = ctx; vm.createContext(ctx);\n"
        f"vm.runInContext({review_js}, ctx); vm.runInContext({timeline_js}, ctx);\n"
        "(async () => {\n"
        "  await ctx.window.ReviewAndRSAC.loadQueue('pending');\n"
        "  await ctx.window.GalleryTimeline.loadSightings();\n"
        "  console.log(JSON.stringify({ reviewHtml: reviewContainer.innerHTML, timelineHtml: timelineList.innerHTML }));\n"
        "})();\n"
    )


class TestStep1FrontendPreviewVm(unittest.TestCase):
    """Node VM checks for #review and #timeline thumbnail fallback rendering."""

    def test_review_and_timeline_cards_render_valid_img_and_placeholder_onerror(self) -> None:
        """review_and_rsac.js and gallery_timeline.js render valid src and placeholder onerror."""
        review_js = json.dumps((REPO_ROOT / "dashboard/static/review_and_rsac.js").read_text(encoding="utf-8"))
        timeline_js = json.dumps((REPO_ROOT / "dashboard/static/js/gallery_timeline.js").read_text(encoding="utf-8"))
        out = _run_node_script(_build_preview_vm_script(review_js, timeline_js))
        self.assertIn('src="/crops/review_video_demo.mp4_4.jpg"', out["reviewHtml"])
        self.assertIn('src="/static/avatar-placeholder.svg"', out["reviewHtml"])
        self.assertIn('src="/crops/sighting_1_12.jpg"', out["timelineHtml"])
        self.assertNotIn("this.style.display='none'", out["timelineHtml"])
        self.assertIn("this.src='/static/avatar-placeholder.svg'", out["timelineHtml"])


if __name__ == "__main__":
    unittest.main()
