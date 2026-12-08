"""Step 4 Milestone 1 Tests: Alert Promotion Rules v7, Threshold Gating, Transcripts & Unified Export UI."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from dashboard.app import app
from dashboard.dependencies import get_db
from dashboard.services.alert_promotion_service import create_offline_fts_index
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.events import TripwireCrossEvent
from intelligent_tracker.events.promotion_engine import AlertPromotionEngine
from intelligent_tracker.transcript_exporter import format_events_transcript, format_journey_transcript

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "dashboard" / "static"

_VM_PREAMBLE = """
const fs = require('fs'), vm = require('vm'), byId = new Map(), downloads = [];
const makeEl = (id, props = {}) => {
  const listeners = {};
  const el = {
    id, value: '', textContent: '', innerHTML: '', checked: false, disabled: false,
    style: {}, dataset: {}, className: '', children: [],
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatchEvent(ev) { (listeners[ev.type || ev] || []).forEach((fn) => fn(ev)); },
    click() { (listeners.click || []).forEach((fn) => fn({ target: el })); },
    querySelector(sel) { return sel.startsWith('#') ? byId.get(sel.slice(1)) || null : null; },
    appendChild(c) { this.children.push(c); if (c?.id) byId.set(c.id, c); return c; },
    remove() {}, ...props,
  };
  byId.set(id, el); return el;
};
const sandbox = {
  console, URLSearchParams, setTimeout, clearTimeout, Date, Math, Number, String, Boolean, Array, Object, Set, JSON,
  document: {
    body: makeEl('__body__'), getElementById: (id) => byId.get(id) || null, querySelectorAll: () => [],
    createElement: (tag) => {
      const node = makeEl(`__dyn_${tag}_${byId.size}`);
      node.click = () => { if (node.href) downloads.push({ href: node.href, download: node.download }); };
      return node;
    },
  },
  window: {}, fetch: async () => ({ ok: true, json: async () => ({}) }),
};
sandbox.window = sandbox;
const ctx = vm.createContext(sandbox);
"""


def _run_node_vm(scripts: list[Path], body_js: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node binary not available")
    script_paths = json.dumps([str(p) for p in scripts])
    harness = (
        f"{_VM_PREAMBLE}\n"
        f"for (const p of {script_paths}) vm.runInContext(fs.readFileSync(p, 'utf8'), ctx);\n"
        f"(async () => {{ {body_js} }})().catch((err) => {{ console.error(err); process.exit(1); }});\n"
    )
    proc = subprocess.run([node], input=harness, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestAlertPromotionEngineV7(unittest.TestCase):
    """Verify v7 schema migration, entity-specific promotion rules, and alarm threshold gating."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TrackerDB(os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)

    def test_v7_migration_idempotent_and_entity_rule_crud(self) -> None:
        self.assertGreaterEqual(self.db.get_schema_version(), 7)
        self.db._conn.execute("PRAGMA user_version = 6;")
        self.db._conn.commit()
        self.db._init_schema()
        self.assertGreaterEqual(self.db.get_schema_version(), 7)

        rule = self.db.create_alert_rule(
            name="P1 Tripwire", event_type="tripwire_cross", entity_id="1",
            entity_name="P1", target_severity="critical", promote_to_alert=True,
        )
        self.assertEqual(rule["entity_name"], "P1")
        self.assertTrue(rule["promote_to_alert"])
        updated = self.db.update_alert_rule(rule["id"], promote_to_alert=False, target_severity="info")
        self.assertIsNotNone(updated)
        self.assertFalse(updated["promote_to_alert"])
        self.assertEqual(updated["target_severity"], "info")

    def test_entity_specific_tripwire_promotion_and_threshold_gating(self) -> None:
        self.db.create_alert_rule(
            name="P1 Tripwire Critical", event_type="tripwire_cross", entity_name="P1",
            target_severity="critical", promote_to_alert=True,
        )
        self.db.create_alert_rule(
            name="Default Tripwire Warning", event_type="tripwire_cross",
            target_severity="warning", promote_to_alert=True,
        )
        engine = AlertPromotionEngine(db=self.db)
        p1 = engine.evaluate({"event_type": "tripwire_cross", "entity_name": "P1", "severity": "info", "metadata": {}})
        p2 = engine.evaluate({"event_type": "tripwire_cross", "entity_name": "P2", "severity": "info", "metadata": {}})
        p10 = engine.evaluate({"event_type": "tripwire_cross", "entity_name": "P10", "severity": "info", "metadata": {}})
        self.assertEqual(p1["severity"], "critical")
        self.assertTrue(p1["is_alert"])
        self.assertEqual(p2["severity"], "warning")
        self.assertEqual(p10["severity"], "warning")

        for mode, expected_info, expected_warn in (
            ("info", True, True),
            ("warning", False, True),
            ("critical", False, False),
            ("rules_only", False, False),
        ):
            self.db.update_alert_policy(extra={"alarm_min_severity": mode})
            engine.reload()
            info_res = engine.evaluate({"event_type": "zone_entry", "severity": "info", "metadata": {}})
            warn_res = engine.evaluate({"event_type": "zone_entry", "severity": "warning", "metadata": {}})
            self.assertEqual(info_res["is_alert"], expected_info, f"mode={mode} info")
            self.assertEqual(warn_res["is_alert"], expected_warn, f"mode={mode} warn")

    def test_offline_fts_wires_promotion_engine_and_gates_unread_badge(self) -> None:
        self.db.update_alert_policy(extra={"alarm_min_severity": "rules_only"})
        self.db.create_alert_rule(
            name="P1 Line Cross", event_type="tripwire_cross", entity_name="P1",
            target_severity="critical", promote_to_alert=True,
        )
        fts = create_offline_fts_index(self.db)
        fts.handle_event(TripwireCrossEvent(camera_id="cam_1", tripwire_id="tw_1", track_id=1, entity_name="P1", direction="in"))
        fts.handle_event(TripwireCrossEvent(camera_id="cam_1", tripwire_id="tw_1", track_id=2, entity_name="P2", direction="in"))

        all_rows = self.db.search_timeline_events(limit=10)
        alert_rows = self.db.search_timeline_events(alerts_only=True, limit=10)
        self.assertEqual(len(all_rows), 2)
        self.assertEqual(len(alert_rows), 1)
        self.assertEqual(alert_rows[0]["entity_name"], "P1")
        self.assertEqual(alert_rows[0]["severity"], "critical")
        self.assertEqual(self.db.count_unread_timeline_events(alerts_only=True), 1)
        self.assertEqual(self.db.count_unread_timeline_events(alerts_only=False), 2)


class TestAlertsAPIAndTranscriptExport(unittest.TestCase):
    """Verify alert rules/policy API, alerts_only filtering, and SRT/VTT transcript export."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TrackerDB(os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self.db.close)
        self._prev_override = app.dependency_overrides.get(get_db)
        self._prev_pool = getattr(app.state, "camera_pool", None)
        app.dependency_overrides[get_db] = lambda: self.db
        self.engine = AlertPromotionEngine(db=self.db)
        app.state.camera_pool = SimpleNamespace(promotion_engine=self.engine, world_graph=None, streams={})
        self.addCleanup(self._restore_app)
        self.client = TestClient(app)

    def _restore_app(self) -> None:
        if self._prev_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = self._prev_override
        app.state.camera_pool = self._prev_pool

    def test_api_policy_threshold_rules_and_srt_vtt_export(self) -> None:
        pol_res = self.client.put("/api/alerts/policy", json={"alarm_min_severity": "critical"})
        self.assertEqual(pol_res.status_code, 200)
        self.assertEqual(pol_res.json()["policy"]["alarm_min_severity"], "critical")
        self.assertEqual(self.engine.get_alarm_min_severity(), "critical")

        rule_res = self.client.post("/api/alerts/rules", json={
            "name": "P1 Crossing", "event_type": "tripwire_cross", "entity_name": "P1",
            "target_severity": "critical", "promote_to_alert": True,
        })
        self.assertEqual(rule_res.status_code, 201)
        self.assertEqual(rule_res.json()["rule"]["entity_name"], "P1")

        self.db.index_timeline_event(
            "P1 crossed line", event_type="tripwire_cross", entity_name="P1",
            camera_id="cam_1", zone_id="LineA", timestamp=1700000010.0,
            metadata={"severity": "critical"}, video_filename="clip.mp4", media_offset_sec=12.5, is_alert=True,
        )
        self.db.index_timeline_event(
            "Passive info event", event_type="zone_entry", entity_name="P2",
            camera_id="cam_1", zone_id="Lobby", timestamp=1700000020.0,
            metadata={"severity": "info"}, is_alert=False,
        )

        ev_res = self.client.get("/events", params={"paginated": "true", "alerts_only": "true"})
        self.assertEqual(ev_res.status_code, 200)
        self.assertEqual(ev_res.json()["total"], 1)
        self.assertEqual(ev_res.json()["unread_alert_count"], 1)

        srt_res = self.client.get("/api/events/export", params={"format": "srt", "alerts_only": "true"})
        self.assertEqual(srt_res.status_code, 200)
        self.assertIn("00:00:12,500 --> 00:00:15,500", srt_res.text)
        self.assertIn("[CRITICAL] tripwire_cross - P1", srt_res.text)

        vtt_res = self.client.get("/api/events/export", params={"format": "vtt", "alerts_only": "true"})
        self.assertEqual(vtt_res.status_code, 200)
        self.assertTrue(vtt_res.text.startswith("WEBVTT"))
        self.assertIn("00:00:12.500 --> 00:00:15.500", vtt_res.text)

    def test_transcript_exporter_events_and_journey(self) -> None:
        srt = format_events_transcript(
            [{"event_type": "zone_dwell", "entity_name": "P1", "severity": "warning", "timestamp": 100.0, "summary": "Dwelled", "metadata": {"dwell_time": 4.0}}],
            fmt="srt",
        )
        self.assertIn("00:00:00,000 --> 00:00:04,000", srt)
        vtt = format_journey_transcript(
            {"entity_name": "P1", "hops": [{"camera_id": "cam_1", "zone_id": "Vault", "first_seen": 10.0, "dwell_sec": 5.0, "sighting_count": 2}]},
            fmt="vtt",
            clip_windows=[(0.0, 6.0)],
        )
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertIn("00:00:00.000 --> 00:00:06.000", vtt)
        self.assertIn("Hop 1: P1 @ cam_1 (Vault)", vtt)


_MODAL_VM_BODY = """
['modal-alert-config','btn-alerts-config','btn-alert-config-close','btn-alert-policy-save-all',
 'alert-policy-alarm-threshold','alert-policy-dwell-override','alert-policy-sensitivity',
 'alert-rule-entity-options','alert-rules-list','alert-rules-count','alert-policy-status',
 'alert-rule-name','alert-rule-event-type','alert-rule-zone','alert-rule-entity-name',
 'alert-rule-min-dwell','alert-rule-severity','alert-rule-promote-alert','alert-rule-tags',
 'btn-alert-rule-add','btn-alerts-save-policy','alerts-filter-min-severity',
 'alerts-filter-alerts-only','btn-alerts-export','alerts-table-body','total-alerts-count',
 'alerts-prev-btn','alerts-next-btn','alerts-page-info'].forEach((id) => makeEl(id));
sandbox.fetch = async (url, opts = {}) => {
  if (url === '/entities') return { ok: true, json: async () => [{ id: 1, name: 'P1' }] };
  if (url === '/api/alerts/policy' && opts.method === 'PUT') return { ok: true, json: async () => ({ policy: { alarm_min_severity: 'critical', alert_sensitivity: 1.5, extra: { alarm_min_severity: 'critical' } } }) };
  if (url === '/api/alerts/policy') return { ok: true, json: async () => ({ policy: { alarm_min_severity: 'warning', alert_sensitivity: 1.0, extra: {} } }) };
  if (url === '/api/alerts/rules') return { ok: true, json: async () => ({ rules: [] }) };
  return { ok: true, json: async () => ({ items: [{ id: 1, event_type: 'zone_entry', severity: 'info', is_alert: false, is_read: false, timestamp: 1700000000 }], total: 1, unread_alert_count: 0, has_more: false }) };
};
await sandbox.AlertConfigModal.open();
byId.get('alert-policy-alarm-threshold').value = 'critical';
await sandbox.AlertConfigModal.savePolicy();
sandbox.AlertsAdmin.openExportDialog({ camera_id: 'cam_1', alerts_only: true });
const exportModalOpen = byId.get('modal-export-dialog').style.display === 'flex';
sandbox.ExportDialog.selectFormat('srt');
await sandbox.AlertsView.loadAlerts();
console.log(JSON.stringify({
  modalDisplay: byId.get('modal-alert-config').style.display,
  entityOpts: byId.get('alert-rule-entity-options').innerHTML,
  exportModalOpen, downloads, tableHtml: byId.get('alerts-table-body').innerHTML,
}));
"""


class TestAlertsModalAndExportDialogVM(unittest.TestCase):
    """Node VM tests for AlertConfigModal, ExportDialog, and ALERT/LOG badge rendering."""

    def test_alert_config_modal_and_export_dialog_flows(self) -> None:
        res = _run_node_vm([
            STATIC_DIR / "js" / "export_dialog.js",
            STATIC_DIR / "js" / "alert_rules.js",
            STATIC_DIR / "js" / "alert_config_modal.js",
            STATIC_DIR / "js" / "alerts_admin.js",
            STATIC_DIR / "js" / "alerts_view.js",
        ], _MODAL_VM_BODY)
        self.assertEqual(res["modalDisplay"], "flex")
        self.assertIn("P1", res["entityOpts"])
        self.assertTrue(res["exportModalOpen"])
        self.assertEqual(len(res["downloads"]), 1)
        self.assertIn("format=srt", res["downloads"][0]["href"])
        self.assertIn("alerts_only=true", res["downloads"][0]["href"])
        self.assertIn("LOG", res["tableHtml"])


if __name__ == "__main__":
    unittest.main()
