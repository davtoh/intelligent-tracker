"""Isolated tests for Session 9 Step 2 Milestone 2: Video-to-Live Promotion (OBS-172)."""

import copy
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.camera_pool import CameraPool
from dashboard.dependencies import bind_app_state, clear_app_state
from dashboard.services.video_promotion_service import (
    map_video_tripwire_to_live,
    map_video_zone_to_live,
    register_video_with_customizations,
    resolve_video_hubs_for_live,
)
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.scenarios import ScenarioManager
from intelligent_tracker.video import PipelineVideoWriter

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

_NODE_VM_MODAL_DRIVER = """
const vm = require('vm');
const assert = require('assert');
function makeEl(id) {
  return { id, value: '', textContent: '', title: '', checked: false, disabled: false,
    style: { display: 'none' }, classList: { remove() {}, add() {} },
    _listeners: {}, addEventListener(t, fn) { this._listeners[t] = fn; } };
}
const ids = ['modal-feed-promotion','feed-modal-filename-sub','feed-cam-id-input','feed-cam-name-input',
  'feed-cam-source-input','feed-detector-select','feed-tracker-select','feed-conf-range','feed-conf-input',
  'feed-conf-display','feed-classes-input','feed-tracked-categories-input','feed-copy-hubs-checkbox',
  'feed-copy-hubs-label','feed-copy-scenarios-checkbox','feed-copy-scenarios-label',
  'feed-customizations-status','feed-promotion-form','btn-feed-modal-submit'];
const els = Object.fromEntries(ids.map((id) => [id, makeEl(id)]));
const pending = [];
const posted = [];
const ctx = vm.createContext({
  console, setTimeout, clearTimeout, encodeURIComponent,
  alert() {},
  fetch(url, opts) {
    if (opts && opts.method === 'POST') {
      posted.push({ url, body: JSON.parse(opts.body) });
      return Promise.resolve({ ok: true, json: async () => ({ camera_id: 'vid_c' }) });
    }
    return new Promise((resolve) => pending.push({ url, resolve }));
  },
  document: {
    readyState: 'complete',
    getElementById: (id) => els[id] || null,
    querySelectorAll: () => [],
    addEventListener() {},
  },
});
ctx.window = ctx;
vm.runInContext(SRC_PLACEHOLDER, ctx);
(async () => {
  ctx.window.VideoFeedModal.open('a.mp4', 'data/videos/a.mp4');
  ctx.window.VideoFeedModal.open('b.mp4', 'data/videos/b.mp4');
  pending[0].resolve({ ok: true, json: async () => ({ has_video_metadata: true, hubs: { canvas_hub: {} }, zones: [{}], tripwires: [] }) });
  pending[1].resolve({ ok: true, json: async () => ({ has_video_metadata: false, hubs: { canvas_hub: {}, bev_hub: {} }, zones: [], tripwires: [] }) });
  for (let i = 0; i < 6; i++) await Promise.resolve();
  assert.strictEqual(els['feed-copy-hubs-checkbox'].checked, false);
  assert.strictEqual(els['feed-copy-hubs-checkbox'].disabled, true);
  assert.strictEqual(els['feed-copy-scenarios-checkbox'].checked, false);
  assert.ok(els['feed-copy-hubs-label'].textContent.includes('None saved'));
  ctx.window.VideoFeedModal.open('c.mp4', 'data/videos/c.mp4');
  pending[2].resolve({ ok: true, json: async () => ({ has_video_metadata: true, hubs: { canvas_hub: {}, custom_1: {} }, hud_timeline: [], zones: [{}], tripwires: [{}, {}] }) });
  for (let i = 0; i < 6; i++) await Promise.resolve();
  assert.strictEqual(els['feed-copy-hubs-checkbox'].checked, true);
  assert.strictEqual(els['feed-copy-hubs-checkbox'].disabled, false);
  assert.strictEqual(els['feed-copy-scenarios-checkbox'].checked, true);
  assert.ok(els['feed-copy-scenarios-label'].textContent.includes('1 zones, 2 tripwires'));
  els['feed-promotion-form']._listeners.submit({ preventDefault() {} });
  for (let i = 0; i < 6; i++) await Promise.resolve();
  assert.strictEqual(posted[0].body.copy_hubs, true);
  assert.strictEqual(posted[0].body.copy_scenarios, true);
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _write_synthetic_mp4(path: str) -> None:
    """Create a tiny valid synthetic MP4 clip using PipelineVideoWriter."""
    with PipelineVideoWriter(path, fps=10.0, resolution=(320, 240)) as writer:
        for idx in range(6):
            frame = np.full((240, 320, 3), 30 + idx * 10, dtype=np.uint8)
            cv2.rectangle(frame, (20 + idx * 5, 40), (80 + idx * 5, 140), (0, 220, 0), -1)
            writer.write(frame)


_SAMPLE_VIDEO_META: dict = {
    "hubs": {
        "canvas_hub": {
            "id": "canvas_hub", "kind": "canvas_hub", "label": "Initial Title", "display_type": "title",
            "x": 0.05, "y": 0.06, "anchor": "top-left", "visible": True,
            "style": {"bg_color": "#112233", "bg_opacity": 0.75, "text_color": "#ffffff"},
        },
        "custom_tag_1": {
            "id": "custom_tag_1", "kind": "custom", "label": "Gate Banner", "display_type": "tag",
            "x": 0.25, "y": 0.30, "anchor": "top-left", "visible": True,
        },
    },
    "hud_timeline": [
        {"time": 12.0, "hubs": {"canvas_hub": {"x": 0.40, "y": 0.22, "label": "Final Title"}}},
        {"time": 15.0, "hubs": {}},
        {"time": 2.0, "hubs": {"canvas_hub": {"x": 0.10, "y": 0.10, "label": "Mid Title"}}},
    ],
    "zones": [
        {
            "name": "Restricted Lobby", "points": [[10, 10], [200, 10], [200, 150], [10, 150]],
            "zone_type": "restricted", "max_occupancy": 2, "dwell_threshold_sec": 7.5,
            "color": [10, 20, 240], "active": True,
        },
        {"name": "General Entry", "points": [[0, 0], [100, 0], [100, 100]], "zone_type": "general", "active": True},
    ],
    "tripwires": [
        {"name": "Flip Gate", "pt1": [10, 50], "pt2": [250, 50], "direction_label_pos": "OUT", "direction_label_neg": "IN", "active": True},
        {"name": "OneWay Exit", "pt1": [20, 120], "pt2": [220, 120], "direction_label_pos": "OUT", "direction_label_neg": "", "active": True},
    ],
}


def _sample_video_metadata_payload() -> dict:
    """Return a fresh copy of representative saved video metadata."""
    return copy.deepcopy(_SAMPLE_VIDEO_META)


class TestVideoPromotionService(unittest.TestCase):
    """Pure unit tests for HUB timeline snapshot resolution and zone/tripwire mapping."""

    def test_resolve_video_hubs_merges_latest_non_empty_timeline_entry(self) -> None:
        overlays = resolve_video_hubs_for_live(_sample_video_metadata_payload())
        self.assertIsNotNone(overlays)
        assert overlays is not None
        hubs = overlays["hubs"]
        self.assertEqual(hubs["canvas_hub"]["x"], 0.40)
        self.assertEqual(hubs["canvas_hub"]["y"], 0.22)
        self.assertEqual(hubs["canvas_hub"]["label"], "Final Title")
        self.assertEqual(hubs["canvas_hub"]["style"]["bg_color"], "#112233")
        self.assertIn("custom_tag_1", hubs)
        self.assertEqual(overlays["hud_position"], {"x": 0.40, "y": 0.22, "anchor": "top-left"})

    def test_resolve_video_hubs_returns_none_when_empty(self) -> None:
        self.assertIsNone(resolve_video_hubs_for_live(None))
        self.assertIsNone(resolve_video_hubs_for_live({"hubs": {}, "hud_timeline": [{"time": 1, "hubs": {}}]}))

    def test_map_video_zone_to_live_fields(self) -> None:
        meta = _sample_video_metadata_payload()
        restricted = map_video_zone_to_live(meta["zones"][0])
        general = map_video_zone_to_live(meta["zones"][1])
        assert restricted is not None and general is not None
        self.assertEqual(restricted["polygon"], [[10.0, 10.0], [200.0, 10.0], [200.0, 150.0], [10.0, 150.0]])
        self.assertEqual(restricted["capacity_limit"], 2)
        self.assertEqual(restricted["dwell_threshold"], 7.5)
        self.assertEqual(restricted["category_filter"], "restricted")
        self.assertEqual(general["category_filter"], "")
        self.assertEqual(general["dwell_threshold"], 5.0)

    def test_map_video_tripwire_flip_and_one_way(self) -> None:
        meta = _sample_video_metadata_payload()
        flipped = map_video_tripwire_to_live(meta["tripwires"][0])
        one_way = map_video_tripwire_to_live(meta["tripwires"][1])
        assert flipped is not None and one_way is not None
        self.assertEqual(flipped["line_segment"], [[250.0, 50.0], [10.0, 50.0]])
        self.assertTrue(flipped["bidirectional"])
        self.assertEqual(one_way["line_segment"], [[20.0, 120.0], [220.0, 120.0]])
        self.assertFalse(one_way["bidirectional"])


class TestVideoPromotionAPI(unittest.TestCase):
    """Isolated TestClient tests for opt-in customization promotion on add_as_camera."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="it_vid_promo_")
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = tmp.name
        self.videos_dir = os.path.join(self.tmp_dir, "videos")
        os.makedirs(self.videos_dir, exist_ok=True)
        self.filename = "promo_source.mp4"
        _write_synthetic_mp4(os.path.join(self.videos_dir, self.filename))
        self.db_path = os.path.join(self.tmp_dir, "tracker.db")
        self.db = TrackerDB(self.db_path)
        self.addCleanup(self.db.close)
        self.pool = CameraPool(config_file=os.path.join(self.tmp_dir, "cameras.json"), db_path=self.db_path, autostart=False)
        self.addCleanup(self.pool.stop_all)
        self.sm = ScenarioManager(config_path=os.path.join(self.tmp_dir, "scenarios.yaml"), db=self.db, world_graph=self.pool.world_graph)
        self.pool._coordinator.scenario_manager = self.sm
        bind_app_state(app, camera_pool=self.pool, stream_manager=self.pool.primary_stream, scenario_manager=self.sm, db=self.db)
        self.addCleanup(clear_app_state, app)
        patcher = patch("dashboard.routers.videos.VIDEOS_DIR", self.videos_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        start_patcher = patch("dashboard.services.stream_pool_coordinator._start_stream_if_ready")
        start_patcher.start()
        self.addCleanup(start_patcher.stop)
        self.client = TestClient(app)
        self.db.upsert_video_metadata(self.filename, **_sample_video_metadata_payload())

    def test_add_as_camera_opt_in_false_copies_nothing(self) -> None:
        resp = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera",
            json={"camera_id": "vid_plain_01", "detector": "mock", "copy_hubs": False, "copy_scenarios": False},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual((body["copied_hubs_count"], body["copied_zones_count"], body["copied_tripwires_count"]), (0, 0, 0))
        self.assertNotIn("overlays", self.pool.camera_configs["vid_plain_01"])
        mgr = self.pool.get_stream("vid_plain_01")
        assert mgr is not None and mgr.analytics is not None
        self.assertEqual(len(mgr.analytics.zones), 0)
        self.assertEqual(len(mgr.analytics.tripwires), 0)

    def test_add_as_camera_opt_in_true_copies_hubs_zones_and_tripwires(self) -> None:
        resp = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera",
            json={"camera_id": "vid_promo_01", "detector": "mock", "copy_hubs": True, "copy_scenarios": True},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["copied_hubs_count"], 2)
        self.assertEqual(body["copied_zones_count"], 2)
        self.assertEqual(body["copied_tripwires_count"], 2)
        mgr = self.pool.get_stream("vid_promo_01")
        assert mgr is not None and mgr.analytics is not None
        self.assertEqual(mgr.get_overlays()["hubs"]["canvas_hub"]["label"], "Final Title")
        self.assertEqual(mgr.get_overlays()["hud_position"]["x"], 0.40)
        self.assertEqual(self.pool.camera_configs["vid_promo_01"]["overlays"]["hubs"]["canvas_hub"]["y"], 0.22)
        self.assertEqual(len(mgr.analytics.zones), 2)
        self.assertEqual(len(mgr.analytics.tripwires), 2)
        self.assertFalse(self.sm.cameras["vid_promo_01"]["tripwires"]["OneWay Exit"].bidirectional)

    def test_add_as_camera_partial_json_preserves_query_params(self) -> None:
        resp = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera?detector=mock&tracker=sort&confidence=0.8",
            json={"camera_id": "vid_partial_01", "copy_hubs": True},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["detector"], "mock")
        self.assertEqual(body["confidence"], 0.8)
        self.assertEqual(body["copied_hubs_count"], 2)
        saved = self.pool.camera_configs["vid_partial_01"]
        self.assertEqual(saved["detector"], "mock")
        self.assertEqual(saved["tracker"], "sort")
        self.assertEqual(saved["confidence"], 0.8)

    def test_add_as_camera_body_overrides_query_params(self) -> None:
        resp = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera?detector=mock&tracker=sort&confidence=0.8",
            json={"camera_id": "vid_override_01", "tracker": "centroid", "confidence": 0.55},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["confidence"], 0.55)
        self.assertEqual(self.pool.camera_configs["vid_override_01"]["tracker"], "centroid")

    def test_add_as_camera_rejects_duplicate_camera_id_with_409(self) -> None:
        first = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera",
            json={"camera_id": "vid_dup_01", "name": "Original", "detector": "mock"},
        )
        self.assertEqual(first.status_code, 200)
        dup = self.client.post(
            f"/api/videos/{self.filename}/add_as_camera",
            json={"camera_id": "vid_dup_01", "name": "Overwrite", "detector": "mock"},
        )
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(self.pool.camera_configs["vid_dup_01"]["name"], "Original")

    def test_register_rolls_back_camera_and_scenarios_on_midway_failure(self) -> None:
        orig_save_tw = self.sm.save_tripwire
        calls = {"count": 0}

        def _fail_second_tw(**kwargs: Any) -> Any:
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("tripwire persistence failure")
            return orig_save_tw(**kwargs)

        with patch.object(self.sm, "save_tripwire", side_effect=_fail_second_tw):
            with self.assertRaisesRegex(RuntimeError, "tripwire persistence failure"):
                register_video_with_customizations(
                    self.pool, self.db, self.sm,
                    safe_name=self.filename, camera_id="vid_rollback_01",
                    name="Rollback Test", source=os.path.join(self.videos_dir, self.filename),
                    detector="mock", tracker="centroid", confidence=0.4,
                    classes=None, tracked_categories=None, copy_hubs=True, copy_scenarios=True,
                )

        self.assertNotIn("vid_rollback_01", self.pool.camera_configs)
        self.assertIsNone(self.pool.get_stream("vid_rollback_01"))
        cam_entry = self.sm.cameras.get("vid_rollback_01", {})
        self.assertEqual(cam_entry.get("zones", {}), {})
        self.assertEqual(cam_entry.get("tripwires", {}), {})
        self.assertEqual(self.db.get_zones("vid_rollback_01"), [])
        self.assertEqual(self.db.get_tripwires("vid_rollback_01"), [])


class TestVideoFeedModalVM(unittest.TestCase):
    """Node VM tests for #modal-feed-promotion customization checkboxes and isolation."""

    def test_modal_fetch_auto_check_isolation_and_submit_payload(self) -> None:
        js_src = (REPO_ROOT / "dashboard/static/js/video_feed_modal.js").read_text(encoding="utf-8")
        driver = _NODE_VM_MODAL_DRIVER.replace("SRC_PLACEHOLDER", json.dumps(js_src))
        res = subprocess.run(["node", "-"], input=driver, text=True, encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(res.returncode, 0, msg=f"Node VM failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")


if __name__ == "__main__":
    unittest.main()
