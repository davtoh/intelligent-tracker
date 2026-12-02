"""Step 4 Milestone 3 Tests: Journey Accuracy, Filters/Pagination, Padded Cuts & Transcripts."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.dependencies import get_db
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.journey import TrajectoryJourneySearcher
from intelligent_tracker.repositories.sightings_query_helpers import _normalize_timestamp_bound

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_JS = REPO_ROOT / "dashboard" / "static" / "js"

_VM_PREAMBLE = """
const fs = require('fs'), vm = require('vm'), byId = new Map();
const makeClassList = () => {
  const s = new Set();
  return { add: (c) => s.add(c), remove: (c) => s.delete(c), contains: (c) => s.has(c) };
};
const makeEl = (id, props = {}) => {
  const listeners = {};
  const el = {
    id, value: '', textContent: '', innerHTML: '', checked: false, disabled: false,
    style: {}, dataset: {}, className: '', children: [], classList: makeClassList(),
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatchEvent(ev) { (listeners[ev.type || ev] || []).forEach((fn) => fn(ev)); },
    click() { (listeners.click || []).forEach((fn) => fn({ target: el })); },
    appendChild(c) { this.children.push(c); if (c?.id) byId.set(c.id, c); return c; },
    remove() {}, ...props,
  };
  byId.set(id, el); return el;
};
const sandbox = {
  console, URLSearchParams, setTimeout, clearTimeout, Date, Math, Number, String, Boolean, Array, Object, Set, JSON,
  location: { hash: '' }, history: { pushState() {} },
  document: {
    body: makeEl('__body__'), getElementById: (id) => byId.get(id) || null,
    addEventListener() {}, createElement: (tag) => makeEl(`__dyn_${tag}_${byId.size}`),
  },
  window: {}, fetch: async () => ({ ok: true, json: async () => ({}), text: async () => '' }),
};
sandbox.window = sandbox;
const ctx = vm.createContext(sandbox);
"""


def _run_node_vm(scripts: list[Path], body_js: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node binary not available")
    paths = json.dumps([str(p) for p in scripts])
    harness = (
        f"{_VM_PREAMBLE}\n"
        f"for (const p of {paths}) vm.runInContext(fs.readFileSync(p, 'utf8'), ctx);\n"
        f"(async () => {{ {body_js} }})().catch((err) => {{ console.error(err); process.exit(1); }});\n"
    )
    proc = subprocess.run([node], input=harness, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _write_synthetic_mp4(path: str, frames: int = 10, fps: int = 10) -> None:
    fourcc = getattr(cv2, "VideoWriter_fourcc")(*"mp4v")
    writer = cv2.VideoWriter(path, fourcc, float(fps), (160, 120))
    try:
        for i in range(frames):
            img = np.full((120, 160, 3), (20 + i * 15, 60, 180), dtype=np.uint8)
            cv2.putText(img, f"F{i}", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
            writer.write(img)
    finally:
        writer.release()


class TestJourneyEventsMergerAndFilters(unittest.TestCase):
    """Covers OBS-068 (alerts merged + free-space tagging) and OBS-069 (UTC ISO + pagination)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TrackerDB(os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)
        self.searcher = TrajectoryJourneySearcher(self.db)

    def test_iso_timestamp_bound_normalization(self) -> None:
        self.assertEqual(_normalize_timestamp_bound("2026-12-01T10:30:00Z"), "2026-12-01 10:30:00")
        self.assertEqual(_normalize_timestamp_bound("2026-12-01T05:30:00-05:00"), "2026-12-01 10:30:00")
        self.assertEqual(_normalize_timestamp_bound("2026-12-01T10:30"), "2026-12-01 10:30:00")

    def test_obs068_p1_alerts_merged_and_p2_free_space_toggle(self) -> None:
        p1_id = self.db.add_entity(name="P1", category="person")
        p2_id = self.db.add_entity(name="P2", category="person")
        base_ts = 1764580000.0
        self.db.add_sighting(entity_id=p1_id, track_id=1, source="cam_1", camera_id="cam_1", timestamp=base_ts, zone_id="Lobby")
        self.db.index_timeline_event(
            event_type="tripwire_crossed", entity_id=p1_id, entity_name="P1", category="person",
            camera_id="cam_1", zone_id="Vault", timestamp=base_ts + 25.0,
            title="Tripwire Crossed", summary="P1 crossed vault line",
            metadata={"severity": "high"}, is_alert=True,
        )
        self.db.index_timeline_event(
            event_type="zone_intrusion", entity_id=p1_id, entity_name="P1", category="person",
            camera_id="cam_2", zone_id="Server Room", timestamp=base_ts + 90.0,
            title="Intrusion", summary="P1 entered server room",
            metadata={"severity": "critical"}, is_alert=True,
        )
        j_p1 = self.searcher.search_journey(entity_id=p1_id)
        self.assertEqual(j_p1.total_hops, 3)
        self.assertIn("tripwire_crossed", j_p1.hops[1].event_types)
        self.assertEqual(j_p1.hops[1].max_severity, "high")
        self.assertEqual(j_p1.hops[2].max_severity, "critical")
        self.assertGreaterEqual(j_p1.hops[2].alert_count, 1)

        self.db.add_sighting(entity_id=p2_id, track_id=2, source="cam_1", camera_id="cam_1", timestamp=base_ts, zone_id="")
        self.db.add_sighting(entity_id=p2_id, track_id=2, source="cam_1", camera_id="cam_1", timestamp=base_ts + 80.0, zone_id="Gate")
        j_p2_all = self.searcher.search_journey(entity_id=p2_id)
        self.assertEqual(j_p2_all.total_hops, 2)
        self.assertTrue(j_p2_all.hops[0].is_free_space)
        self.assertFalse(j_p2_all.hops[1].is_free_space)
        j_p2_filtered = self.searcher.search_journey(entity_id=p2_id, zones_events_only=True)
        self.assertEqual(j_p2_filtered.total_hops, 1)
        self.assertEqual(j_p2_filtered.hops[0].zone_id, "Gate")

    def test_obs069_utc_date_filter_pagination_and_track_fallback(self) -> None:
        eid = self.db.add_entity(name="Walker", category="visitor")
        for idx, offset in enumerate((0, 120, 240, 360)):
            self.db.add_sighting(
                entity_id=eid, track_id=77, source=f"cam_{idx + 1}", camera_id=f"cam_{idx + 1}",
                timestamp=1764580000.0 + offset, zone_id=f"Z{idx + 1}",
            )
        p1 = self.searcher.search_journey(entity_id=eid, page=1, page_size=2)
        self.assertEqual(p1.total_hops, 4)
        self.assertEqual(len(p1.hops), 2)
        self.assertTrue(p1.has_more)
        p2 = self.searcher.search_journey(entity_id=eid, page=2, page_size=2)
        self.assertEqual(len(p2.hops), 2)
        self.assertFalse(p2.has_more)

        bounded = self.searcher.search_journey(
            entity_id=eid, start_time="2025-12-01T09:08:00Z", end_time="2025-12-01T09:11:00Z",
        )
        self.assertEqual(bounded.total_hops, 2)
        track_bounded = self.searcher.search_journey(
            track_id=77, start_time="2025-12-01T09:08:00Z", end_time="2025-12-01T09:11:00Z",
        )
        self.assertEqual(track_bounded.total_hops, 2)


class TestJourneyExportApiAndPaddedCuts(unittest.TestCase):
    """Covers OBS-070 (padded MP4 cut + unrecorded fallback) and OBS-073 (SRT/VTT/JSON/CSV)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.videos_dir = os.path.join(self._tmp.name, "videos")
        os.makedirs(self.videos_dir, exist_ok=True)
        self.db = TrackerDB(os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def test_obs070_padded_cut_sidecars_and_unrecorded_fallback(self) -> None:
        src_name = "demo_clip.mp4"
        _write_synthetic_mp4(os.path.join(self.videos_dir, src_name), frames=10, fps=10)
        eid = self.db.add_entity(name="ClipTarget", category="person")
        self.db.add_sighting(
            entity_id=eid, track_id=5, source="cam_1", camera_id="cam_1",
            timestamp=1764580000.0, zone_id="Hall", video_filename=src_name, media_offset_sec=0.2,
        )
        self.db.add_sighting(
            entity_id=eid, track_id=5, source="cam_1", camera_id="cam_1",
            timestamp=1764580002.0, zone_id="Hall", video_filename=src_name, media_offset_sec=0.6,
        )
        with patch("dashboard.routers.topology.VIDEOS_DIR", self.videos_dir), \
             patch("dashboard.routers.videos.VIDEOS_DIR", self.videos_dir):
            res = self.client.post("/api/journey/export", json={"entity_id": eid, "pad_sec": 0.5})
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertGreaterEqual(data["source_cuts_used"], 1)
            self.assertTrue(data["subtitle_vtt_url"].endswith(".vtt"))
            self.assertTrue(data["subtitle_srt_url"].endswith(".srt"))
            vtt_res = self.client.get(data["subtitle_vtt_url"])
            self.assertEqual(vtt_res.status_code, 200)
            self.assertIn("text/vtt", vtt_res.headers.get("content-type", ""))
            self.assertIn("WEBVTT", vtt_res.text)
            self.assertIn("ClipTarget", vtt_res.text)

        eid2 = self.db.add_entity(name="LiveOnly", category="person")
        self.db.add_sighting(entity_id=eid2, track_id=9, source="cam_9", camera_id="cam_9", timestamp=1764580100.0, zone_id="")
        with patch("dashboard.routers.topology.VIDEOS_DIR", self.videos_dir):
            res2 = self.client.post("/api/journey/export", json={"entity_id": eid2})
            self.assertEqual(res2.status_code, 200)
            d2 = res2.json()
            self.assertEqual(d2["source_cuts_used"], 0)
            self.assertTrue(os.path.exists(os.path.join(self.videos_dir, d2["video_file"])))
            self.assertTrue(os.path.exists(os.path.join(self.videos_dir, d2["subtitle_vtt_file"])))

    def test_obs073_transcript_export_formats_and_validation(self) -> None:
        eid = self.db.add_entity(name="TranscriptSubject", category="person")
        self.db.add_sighting(entity_id=eid, track_id=3, source="cam_1", camera_id="cam_1", timestamp=1764580000.0, zone_id="Vault")
        for fmt, expected_token in (("vtt", "WEBVTT"), ("srt", "-->"), ("json", '"entity_name"'), ("csv", "hop_index,camera_id")):
            res = self.client.get(f"/api/journey/export-transcript?format={fmt}&entity_id={eid}")
            self.assertEqual(res.status_code, 200, f"format={fmt} failed")
            self.assertIn(expected_token, res.text)
        bad = self.client.get(f"/api/journey/export-transcript?format=docx&entity_id={eid}")
        self.assertEqual(bad.status_code, 400)


_JOURNEY_UI_BODY_JS = """
const qInput = makeEl('journey-search-query', { value: 'P1' });
makeEl('journey-suggest-list'); makeEl('btn-journey-search'); makeEl('journey-start-time');
makeEl('journey-end-time'); makeEl('journey-zones-events-only'); makeEl('journey-pagination-bar');
makeEl('btn-journey-prev'); makeEl('journey-filters-bar');
const btnExport = makeEl('btn-journey-export');
const statusDiv = makeEl('journey-export-status');
const resultsDiv = makeEl('journey-results-container');
const nextBtn = makeEl('btn-journey-next');
const pageInfo = makeEl('journey-page-info');
const calls = [];
sandbox.fetch = async (url, opts) => {
  calls.push({ url, method: opts?.method || 'GET', body: opts?.body || null });
  if (url.startsWith('/api/journey/search')) {
    return {
      ok: true,
      json: async () => ({
        entity_name: 'P1', category: 'person', total_hops: 3, total_duration_seconds: 18,
        summary_narrative: 'P1 journey', page: 1, page_size: 2, has_more: true,
        hops: [
          { hop_index: 1, camera_id: 'cam_1', camera_name: 'CAM_1', zone_id: null, is_free_space: true,
            start_time: 1764580000, end_time: 1764580005, duration_seconds: 5, sightings_count: 2, event_types: [] },
          { hop_index: 2, camera_id: 'cam_2', camera_name: 'CAM_2', zone_id: 'Vault', is_free_space: false,
            start_time: 1764580010, end_time: 1764580018, duration_seconds: 8, sightings_count: 1,
            event_types: ['tripwire_crossed'], alert_count: 1, max_severity: 'high' },
        ],
      }),
    };
  }
  if (url === '/api/journey/export') {
    return {
      ok: true,
      json: async () => ({
        status: 'success', video_file: 'p1.mp4', video_url: '/videos/p1.mp4',
        subtitle_vtt_url: '/videos/p1.vtt', subtitle_srt_url: '/videos/p1.srt', source_cuts_used: 1,
      }),
    };
  }
  return { ok: true, text: async () => 'WEBVTT\\n\\n00:00:00.000 --> 00:00:05.000\\nHop 1\\n' };
};
sandbox.JourneySearch.bind();
await sandbox.AppNavigation.applySourceRef('tab-journey', { entityName: 'P1', from: '2026-12-01T00:00:00Z' });
const hasFreeSpace = resultsDiv.innerHTML.includes('Free Space (No Zone)') && resultsDiv.innerHTML.includes('Seen: 5s');
const hasEventBadge = resultsDiv.innerHTML.includes('tripwire_crossed');
const pageText = pageInfo.textContent;
const nextEnabled = !nextBtn.disabled;
btnExport.click();
const modalOpen = Boolean(byId.get('modal-export-dialog'));
await sandbox.JourneySearch.exportVideo('P1');
const hasTrackTag = statusDiv.innerHTML.includes('<track kind="subtitles"') && statusDiv.innerHTML.includes('/videos/p1.vtt');
console.log(JSON.stringify({ hasFreeSpace, hasEventBadge, pageText, nextEnabled, modalOpen, hasTrackTag, calls }));
"""


class TestJourneyControlsFrontendVM(unittest.TestCase):
    """Node VM tests for journey_controls.js, journey_search.js, and app_navigation.js."""

    def test_journey_ui_free_space_pagination_export_dialog_and_deeplink(self) -> None:
        out = _run_node_vm(
            [STATIC_JS / "export_dialog.js", STATIC_JS / "journey_controls.js", STATIC_JS / "journey_search.js", STATIC_JS / "app_navigation.js"],
            _JOURNEY_UI_BODY_JS,
        )
        self.assertTrue(out["hasFreeSpace"])
        self.assertTrue(out["hasEventBadge"])
        self.assertIn("Page 1 of 2", out["pageText"])
        self.assertTrue(out["nextEnabled"])
        self.assertTrue(out["modalOpen"])
        self.assertTrue(out["hasTrackTag"])
        self.assertTrue(any("start_time=2026-12-01T00%3A00%3A00Z" in c["url"] for c in out["calls"]))


if __name__ == "__main__":
    unittest.main()
