"""Step 4 Milestone 2 tests: Review provenance cleanup (OBS-078) & Review<->Gallery coupling (OBS-077)."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

import dashboard.dependencies as deps
import dashboard.services.review_gallery_coupling as rg_coupling
import intelligent_tracker.active_learning_coupling as al_coupling
from dashboard.app import app
from dashboard.services.reversible_review_service import execute_review_action_with_audit, undo_review_decision
from dashboard.services.review_gallery_coupling import (
    extract_review_crop_embedding,
    get_entity_ground_truth_summary,
)
from intelligent_tracker.active_learning import ActiveLearningManager
from intelligent_tracker.active_learning_coupling import (
    fallback_canonical_embedding,
    get_canonical_reid_extractor,
)
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.matching._gallery_matching import _score_compatible_gallery
from intelligent_tracker.matching.gallery import GalleryMatcher
from intelligent_tracker.reid.onnx_extractor import OnnxReIDExtractor
from intelligent_tracker.reid.profile import CANONICAL_REID_DIM, resolve_canonical_reid_dim

ROOT = Path(__file__).resolve().parents[1]


def _make_crop(tmpdir: str, name: str = "crop.jpg", color: tuple[int, int, int] = (40, 140, 220)) -> str:
    """Create a deterministic synthetic BGR crop JPEG in ``tmpdir``."""
    img = np.zeros((96, 64, 3), dtype=np.uint8)
    img[:, :] = color
    cv2.rectangle(img, (12, 12), (52, 84), (255 - color[0], 180, 60), -1)
    path = os.path.join(tmpdir, name)
    cv2.imwrite(path, img)
    return path


class TestReviewGalleryCouplingBackend(unittest.TestCase):
    """Verify canonical DualModel embeddings, negative exemplars, rollback safety, and API routes."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "test_step4_m2.db")
        self.db = TrackerDB(self.db_path)
        self.addCleanup(self.db.close)
        self.crop_a = _make_crop(self._tmp.name, "crop_a.jpg", (40, 140, 220))
        self.crop_b = _make_crop(self._tmp.name, "crop_b.jpg", (210, 60, 40))

    def test_canonical_dualmodel_confirm_without_matcher_avoids_16d_dummy(self) -> None:
        eid = self.db.add_entity("Alice", "person")
        rid = self.db.add_review_item(
            track_id=1, suggested_entity_id=eid, suggested_name="Alice",
            similarity=0.62, crop_path=self.crop_a, camera_id="cam_1",
        )
        al_mgr = ActiveLearningManager(db=self.db, matcher=None)
        res = al_mgr.confirm_candidate(rid, notes="verified")
        self.assertEqual(res["status"], "confirmed")
        sigs = self.db.get_signatures(entity_id=eid)
        self.assertEqual(len(sigs), 1)
        expected_dim = resolve_canonical_reid_dim(get_canonical_reid_extractor())
        self.assertGreater(expected_dim, 16)
        self.assertEqual(int(sigs[0]["embedding"].size), expected_dim)
        self.assertEqual(sigs[0]["is_anchor"], 1)

        ext_emb = extract_review_crop_embedding(self.crop_a, matcher=None)
        self.assertIsNotNone(ext_emb)
        self.assertEqual(int(ext_emb.size), expected_dim)
        self.assertIsNone(extract_review_crop_embedding(os.path.join(self._tmp.name, "missing.jpg")))

    def test_no_onnx_fallback_embedding_matches_active_dualmodel_dim(self) -> None:
        with (
            patch.object(al_coupling, "_CANONICAL_REID_EXTRACTOR", None),
            patch.object(rg_coupling, "_CANONICAL_EXTRACTOR", None),
            patch.object(OnnxReIDExtractor, "_resolve_model_path", return_value=None),
        ):
            ext = get_canonical_reid_extractor()
            expected_dim = resolve_canonical_reid_dim(ext)
            self.assertEqual(expected_dim, 2432)
            crop_emb = extract_review_crop_embedding(self.crop_a, matcher=None)
            self.assertIsNotNone(crop_emb)
            self.assertEqual(int(crop_emb.size), expected_dim)
            fb_emb = fallback_canonical_embedding(matcher=None)
            self.assertEqual(int(fb_emb.size), expected_dim)

    def test_dismiss_creates_negative_suppresses_matcher_and_undo_reverts(self) -> None:
        eid = self.db.add_entity("Bob", "person")
        emb = extract_review_crop_embedding(self.crop_a, matcher=None)
        self.assertIsNotNone(emb)
        self.db.add_signature(entity_id=eid, embedding=emb, crop_path=self.crop_a, is_anchor=1, locked=1)

        rid = self.db.add_review_item(
            track_id=7, suggested_entity_id=eid, suggested_name="Bob",
            similarity=0.65, crop_path=self.crop_a, camera_id="cam_1",
        )
        matcher = GalleryMatcher(
            self.db, extractor=get_canonical_reid_extractor(), reid_threshold=0.5,
        )
        matcher.reload_gallery()
        track = SimpleNamespace(track_id=7, label="person")
        pre_sims, _, _ = _score_compatible_gallery(matcher, track, emb, "cam_1", "", 1000.0)
        self.assertIsNotNone(pre_sims)
        self.assertGreater(float(np.max(pre_sims)), 0.9)

        conf = MagicMock()
        reloader = MagicMock()
        al_mgr = ActiveLearningManager(db=self.db, matcher=None)
        res = execute_review_action_with_audit(
            self.db, al_mgr, action="dismiss", item_id=rid,
            reload_galleries=reloader, confidence_engine=conf, notes="false positive",
        )
        self.assertEqual(res["status"], "dismissed")
        self.assertIsNotNone(res.get("negative_exemplar_id"))
        self.assertEqual(reloader.call_count, 1)
        conf.record_human_feedback.assert_called_once()

        matcher.reload_gallery()
        post_sims, _, _ = _score_compatible_gallery(matcher, track, emb, "cam_1", "", 1001.0)
        self.assertTrue(post_sims is None or float(np.max(post_sims)) < 0.0)

        undo_res = undo_review_decision(
            self.db, review_id=rid, confidence_engine=conf, reload_galleries=reloader,
        )
        self.assertEqual(undo_res["status"], "undone")
        self.assertTrue(undo_res["reverted"]["negative_exemplar"])
        self.assertEqual(self.db.get_negative_exemplars(entity_id=eid), [])
        self.assertEqual(self.db.get_review_item(rid)["status"], "pending")

    def test_reassign_records_negative_against_prior_entity_and_undo_reverts(self) -> None:
        eid_old = self.db.add_entity("OldPerson", "person")
        eid_new = self.db.add_entity("NewPerson", "person")
        rid = self.db.add_review_item(
            track_id=9, suggested_entity_id=eid_old, suggested_name="OldPerson",
            similarity=0.61, crop_path=self.crop_b, camera_id="cam_2",
        )
        al_mgr = ActiveLearningManager(db=self.db, matcher=None)
        res = execute_review_action_with_audit(
            self.db, al_mgr, action="reassign", item_id=rid, target_entity_id=eid_new,
        )
        self.assertEqual(res["status"], "reassigned")
        self.assertIsNotNone(res.get("negative_exemplar_id"))
        negs_old = self.db.get_negative_exemplars(entity_id=eid_old)
        self.assertEqual(len(negs_old), 1)
        self.assertEqual(negs_old[0]["source"], "review_reassign")
        sigs_new = self.db.get_signatures(entity_id=eid_new)
        self.assertEqual(len(sigs_new), 1)
        expected_dim = resolve_canonical_reid_dim(get_canonical_reid_extractor())
        self.assertEqual(int(sigs_new[0]["embedding"].size), expected_dim)

        undo_res = undo_review_decision(self.db, decision_id=res["decision_id"])
        self.assertEqual(undo_res["status"], "undone")
        self.assertEqual(self.db.get_negative_exemplars(entity_id=eid_old), [])
        self.assertEqual(self.db.get_signatures(entity_id=eid_new), [])

    def test_anchor_safe_rollback_updates_only_latest_anchor(self) -> None:
        eid = self.db.add_entity("Anchored", "person")
        v1 = np.full(CANONICAL_REID_DIM, 0.1, dtype=np.float32)
        v2 = np.full(CANONICAL_REID_DIM, 0.9, dtype=np.float32)
        s1 = self.db.add_signature(entity_id=eid, embedding=v1, crop_path="v1.jpg", is_anchor=1, locked=1)
        self.db.record_descriptor_version(eid, v1, crop_path="v1.jpg", source="seed", is_anchor=1)
        s2 = self.db.add_signature(entity_id=eid, embedding=v2, crop_path="v2.jpg", is_anchor=1, locked=1)
        self.db.record_descriptor_version(eid, v2, crop_path="v2.jpg", source="confirm", is_anchor=1)

        ok = self.db.rollback_descriptor(entity_id=eid, version=1)
        self.assertTrue(ok)
        sigs = {s["id"]: s for s in self.db.get_signatures(entity_id=eid)}
        self.assertEqual(sigs[s1]["crop_path"], "v1.jpg")
        self.assertEqual(sigs[s2]["crop_path"], "v1.jpg")
        self.assertNotEqual(s1, s2)
        # Verify earlier anchor was NOT overwritten when rolling back to v2
        ok2 = self.db.rollback_descriptor(entity_id=eid, version=2)
        self.assertTrue(ok2)
        sigs2 = {s["id"]: s for s in self.db.get_signatures(entity_id=eid)}
        self.assertEqual(sigs2[s1]["crop_path"], "v1.jpg")
        self.assertEqual(sigs2[s2]["crop_path"], "v2.jpg")

    def test_api_ground_truth_entities_counts_and_bulk_dismiss_coupling(self) -> None:
        eid = self.db.add_entity("Charlie", "person")
        rid = self.db.add_review_item(
            track_id=12, suggested_entity_id=eid, suggested_name="Charlie",
            similarity=0.58, crop_path=self.crop_a, camera_id="cam_1",
        )
        old_deps_db = deps._db
        old_app_db = getattr(app.state, "db", None)
        deps._db = self.db
        app.state.db = self.db
        self.addCleanup(setattr, deps, "_db", old_deps_db)
        self.addCleanup(setattr, app.state, "db", old_app_db)

        with patch("dashboard.routers.review.reload_all_galleries") as reload_mock:
            client = TestClient(app)
            bulk_resp = client.post("/api/review/bulk-dismiss", json={"item_ids": [rid]})
            self.assertEqual(bulk_resp.status_code, 200)
            payload = bulk_resp.json()
            self.assertEqual(payload["dismissed"], 1)
            self.assertEqual(payload["negatives_created"], 1)
            self.assertEqual(reload_mock.call_count, 1)

            gt_resp = client.get(f"/api/entities/{eid}/ground-truth")
            self.assertEqual(gt_resp.status_code, 200)
            gt = gt_resp.json()
            self.assertEqual(gt["counts"]["negative_count"], 1)
            self.assertEqual(gt["counts"]["decision_count"], 1)
            self.assertEqual(len(gt["negatives"]), 1)

            self.assertEqual(client.get("/api/entities/999999/ground-truth").status_code, 404)

            ents_resp = client.get("/entities")
            self.assertEqual(ents_resp.status_code, 200)
            charlie = next(e for e in ents_resp.json() if e["id"] == eid)
            self.assertEqual(charlie["negative_count"], 1)
            self.assertEqual(charlie["anchor_count"], 0)

        summary = get_entity_ground_truth_summary(self.db, eid)
        self.assertIsNotNone(summary)
        self.assertEqual(summary["counts"]["negative_count"], 1)


_OBS078_NODE_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const grid = { innerHTML: '', querySelectorAll: () => [] };
const ctx = {
  window: {}, console, URLSearchParams,
  document: { getElementById: (id) => (id === 'review-queue-container' ? grid : null), querySelectorAll: () => [], addEventListener: () => {} },
  fetch: async () => ({ ok: true, json: async () => ({ items: [
    { id: 1, status: 'pending', camera_id: 'video:clip.mp4', video_filename: 'clip.mp4', run_id: 'run_77', media_offset_sec: 12.5, suggested_entity_id: 42, suggested_name: 'Alice', similarity: 0.72, crop_path: '/crops/a.jpg' },
    { id: 2, status: 'pending', camera_id: 'cam_front', video_filename: '', suggested_entity_id: 55, suggested_name: 'Bob', similarity: 0.64, crop_path: '/crops/b.jpg' },
  ], total: 2 }) }),
};
ctx.window = ctx; vm.createContext(ctx);
vm.runInContext(fs.readFileSync('dashboard/static/js/video_timeline_links.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync('dashboard/static/review_and_rsac.js', 'utf8'), ctx);
const defaultBtns = ctx.VideoTimelineLinks.buildSourceJumpButtonsHtml({ cameraId: 'cam_1', videoFilename: 'clip.mp4' });
const noStudioBtns = ctx.VideoTimelineLinks.buildSourceJumpButtonsHtml({ cameraId: 'cam_1' }, { includeStudio: false });
const noLiveBtns = ctx.VideoTimelineLinks.buildSourceJumpButtonsHtml({ cameraId: 'cam_1' }, { includeLive: false, includeStudio: false });
ctx.ReviewAndRSAC.loadQueue('pending').then(() => {
  const html = grid.innerHTML;
  console.log(JSON.stringify({
    defaultHasStudio: defaultBtns.includes('btn-jump-studio'), noStudioHasStudio: noStudioBtns.includes('btn-jump-studio'),
    noStudioHasLive: noStudioBtns.includes('btn-jump-live'), noLiveEmpty: noLiveBtns.trim() === '',
    reviewHasStudio: html.includes('btn-jump-studio') || html.includes('tab-studio'),
    reviewHasRunId: html.includes('data-run-id="run_77"'), reviewHasSeekBtn: html.includes('btn-seek-studio'),
    liveBtnCount: (html.match(/btn-jump-live/g) || []).length, liveRefHasSuggestedEntity: html.includes('&quot;entityId&quot;:55'),
  }));
});
"""

_OBS077_NODE_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
let deleteCalledUrl = '', galleryRefreshed = 0, badgeHtml = '';
const clickHandlers = [];
const container = {
  innerHTML: '', insertAdjacentHTML(_p, h) { this.innerHTML += h; },
  querySelectorAll: (sel) => (sel === '.btn-delete-negative' ? [{ getAttribute: () => '99', addEventListener: (_e, fn) => clickHandlers.push(fn) }] : []),
};
const modal = { style: { display: 'none' }, addEventListener: () => {} }, title = { textContent: '' };
const card = { getAttribute: () => '5', querySelector: (s) => (s === '.entity-stats' ? { insertAdjacentHTML: (_p, h) => { badgeHtml = h; } } : null) };
const ctx = {
  window: {}, console, showToast: () => {}, confirm: () => true,
  GalleryTimeline: { loadGallery: () => { galleryRefreshed += 1; } },
  document: {
    getElementById: (id) => ({ 'modal-descriptor-versions': modal, 'versions-modal-title': title, 'versions-timeline-container': container }[id] || null),
    querySelectorAll: (s) => (s === '.entity-card[data-id]' ? [card] : []), addEventListener: () => {},
  },
  fetch: async (url, opts) => {
    if (opts && opts.method === 'DELETE') { deleteCalledUrl = url; return { ok: true, json: async () => ({ status: 'success', deleted: true }) }; }
    if (url === '/api/entities/5/ground-truth') return { ok: true, json: async () => ({
      entity: { id: 5, name: 'Alice' },
      versions: [{ version_num: 1, source: 'active_learning_confirm', is_anchor: 1, crop_path: '/crops/v1.jpg', created_at: '2026-12-01T10:00:00Z' }],
      anchors: [{ id: 1, is_anchor: true }],
      negatives: [{ id: 99, source: 'review_dismiss', notes: 'wrong match', crop_path: 'data/crops/neg99.jpg', created_at: '2026-12-01T10:05:00Z' }],
      review_decisions: [{ id: 10, action: 'dismiss' }], counts: { anchor_count: 1, negative_count: 1, decision_count: 1 },
    }) };
    return { ok: false, status: 404 };
  },
};
ctx.window = ctx; vm.createContext(ctx);
vm.runInContext(fs.readFileSync('dashboard/static/js/rsac_versions.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync('dashboard/static/js/gallery_ground_truth.js', 'utf8'), ctx);
(async () => {
  await ctx.RSACVersions.openVersionsModal(5, 'Alice');
  const htmlBefore = container.innerHTML;
  if (clickHandlers[0]) await clickHandlers[0]();
  ctx.GalleryGroundTruth.decorateGalleryCards([{ id: 5, anchor_count: 2, negative_count: 1 }]);
  console.log(JSON.stringify({
    hasAnchorPill: htmlBefore.includes('1 Anchors'), hasNegPill: htmlBefore.includes('1 Negatives'),
    hasNegItem: htmlBefore.includes('review_dismiss') && htmlBefore.includes('/crops/neg99.jpg'),
    deleteCalledUrl, galleryRefreshed, badgeHasAnchor: badgeHtml.includes('2 anchors'), badgeHasNeg: badgeHtml.includes('1 neg'),
  }));
})();
"""


class TestReviewProvenanceAndGroundTruthFrontend(unittest.TestCase):
    """Node VM tests for OBS-078 review provenance buttons and OBS-077 ground-truth modal UI."""

    def _run_node(self, script: str) -> dict:
        proc = subprocess.run(
            ["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        if proc.returncode != 0:
            self.fail(f"Node VM failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_obs078_review_cards_omit_studio_and_gate_live_vs_video(self) -> None:
        out = self._run_node(_OBS078_NODE_SCRIPT)
        self.assertTrue(out["defaultHasStudio"])
        self.assertFalse(out["noStudioHasStudio"])
        self.assertTrue(out["noStudioHasLive"])
        self.assertTrue(out["noLiveEmpty"])
        self.assertFalse(out["reviewHasStudio"])
        self.assertTrue(out["reviewHasRunId"])
        self.assertTrue(out["reviewHasSeekBtn"])
        self.assertEqual(out["liveBtnCount"], 1)
        self.assertTrue(out["liveRefHasSuggestedEntity"])

    def test_obs077_ground_truth_modal_renders_negatives_deletes_and_decorates_cards(self) -> None:
        out = self._run_node(_OBS077_NODE_SCRIPT)
        self.assertTrue(out["hasAnchorPill"])
        self.assertTrue(out["hasNegPill"])
        self.assertTrue(out["hasNegItem"])
        self.assertEqual(out["deleteCalledUrl"], "/api/tag/negatives/99")
        self.assertGreaterEqual(out["galleryRefreshed"], 1)
        self.assertTrue(out["badgeHasAnchor"])
        self.assertTrue(out["badgeHasNeg"])


if __name__ == "__main__":
    unittest.main()
