"""Milestone 6 tests (RA-S8-04): DB path guard & post-wipe runtime cache invalidation."""

import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dashboard.services import stream_telemetry
from dashboard.services.admin_wipe_service import wipe_custom_data
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.events.bus import EventBus
from intelligent_tracker.events.types import BaseEvent
from intelligent_tracker.memory.confidence import ConfidenceEngine
from intelligent_tracker.world.graph import WorldGraph
from intelligent_tracker.world.nodes import CameraNode, WorldEntity, ZoneNode


class TestWipeDbPathGuardAndInvalidation(unittest.TestCase):
    """Verify mismatched DB handles are refused and matching wipes clear runtime caches."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "data" / "tracker.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = TrackerDB(db_path=str(self.db_path))
        self.addCleanup(self.db.close)
        self._env_patch = patch.dict(os.environ, {"TRACKER_DB_PATH": str(self.db_path)}, clear=False)
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def test_db_wipe_refuses_mismatched_explicit_db(self) -> None:
        other_db = TrackerDB(db_path=str(self.tmp_path / "other" / "data" / "tracker.db"))
        self.addCleanup(other_db.close)
        keep_eid = other_db.add_entity("KeepMe", category="person")
        self.assertGreater(self.db.add_entity("WipeMe", category="person"), 0)

        res = wipe_custom_data(["db"], "WIPE", base_dir=self.tmp_path, db=other_db)
        self.assertEqual(res["status"], "ok")
        assert other_db._conn is not None and self.db._conn is not None
        with other_db._lock:
            self.assertEqual(other_db._conn.execute("SELECT COUNT(*) FROM entities WHERE id=?", (keep_eid,)).fetchone()[0], 1)
        with self.db._lock:
            self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 0)

    def test_db_wipe_invalidates_runtime_caches_and_world_state(self) -> None:
        new_eid = self.db.add_entity("ReloadTarget", category="person")
        bus = EventBus(capacity=20)
        bus.publish(BaseEvent(event_type="alert"), sync=True)
        wg = WorldGraph(event_bus=bus)
        wg.register_camera(CameraNode(camera_id="cam_0", name="Cam 0"))
        wg.register_zone(ZoneNode(camera_id="cam_0", zone_id="z1", name="Lobby"))
        wg.upsert_entity(WorldEntity(world_entity_id="ent_1", name="ReloadTarget"))
        conf = ConfidenceEngine(db=self.db, event_bus=bus)
        conf.record_observation(entity_id=new_eid, visual_similarity=0.9, camera_id="cam_0")
        calls: list[str] = []
        stream = SimpleNamespace(
            db=self.db,
            _cached_replay_provider=SimpleNamespace(invalidate=lambda: calls.append("replay")),
            replay_provider=None,
            learned_class_matcher=SimpleNamespace(reload=lambda: calls.append("lcm")),
            event_bus=bus, confidence_engine=conf, world_graph=wg,
        )
        pool = SimpleNamespace(
            _lock=threading.RLock(), streams={"cam_0": stream}, primary_stream=stream,
            event_bus=bus, world_graph=wg, confidence_engine=conf,
            promotion_engine=SimpleNamespace(reload=lambda: calls.append("promo")),
            reload_all_galleries=lambda: calls.append("galleries"),
        )
        with stream_telemetry._UNREAD_CACHE_LOCK:
            stream_telemetry._UNREAD_CACHE[(id(self.db), str(self.db.db_path))] = (time.monotonic(), 9)

        res = wipe_custom_data(["db"], "WIPE", base_dir=self.tmp_path, db=self.db, camera_pool=pool)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(sorted(calls), ["galleries", "lcm", "promo", "replay"])
        self.assertEqual(bus.get_recent_events(limit=10), [])
        self.assertEqual(conf._states, {})
        snap = wg.snapshot()
        self.assertEqual((snap["counts"]["cameras"], snap["counts"]["zones"], snap["counts"]["entities"]), (1, 0, 0))
        self.assertEqual(snap["cameras"]["cam_0"]["zone_ids"], [])
        with stream_telemetry._UNREAD_CACHE_LOCK:
            self.assertEqual(stream_telemetry._UNREAD_CACHE, {})


if __name__ == "__main__":
    unittest.main()
