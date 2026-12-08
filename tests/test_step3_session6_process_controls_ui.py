"""Step 3 Milestone 3 tests: Process Monitor Active Controls, DVR Finalize & RBAC UI (OBS-145)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from dashboard import dependencies as deps
from dashboard.app import create_app
from dashboard.services import admin_config_service as admin_cfg_mod
from dashboard.services import auth_service as auth_svc_mod
from dashboard.services.auth_service import AuthContext, Role, sign_hub_token
from dashboard.services.dvr_service import DvrService
from dashboard.services.process_monitor_service import ProcessMonitorService
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.lifecycle import StreamLifecycleManager

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_SECRET = "step3-m3-test-hub-secret"


def _hub_headers(role: Role, subject: str) -> dict[str, str]:
    return {"X-Hub-Auth": sign_hub_token(subject, role, HUB_SECRET)}


def _make_fake_writer(dvr_id: str, active: bool = True) -> MagicMock:
    writer = MagicMock()
    writer.dvr_dir = "."
    writer.started_at = time.time() - 5.0
    writer._proc = MagicMock(pid=51515)
    writer._proc.poll.return_value = None
    writer.dvr_manifest.return_value = {
        "dvr_id": dvr_id, "active": active, "using_fallback": False,
        "segment_count": 3, "ring_bytes": 1024 * 1024, "max_storage_mb": 64.0, "duration_s": 6.0,
    }
    return writer


def _make_fake_stream(cam_id: str, *, recording: bool = False, dvr_id: str | None = None, subs: int = 0) -> MagicMock:
    sm = MagicMock()
    sm.camera_id = cam_id
    sm.subscriber_count = subs
    sm.is_recording = recording
    sm.is_running = True
    sm._is_hibernating = False
    sm._subscriber_lock = MagicMock(__enter__=MagicMock(return_value=None), __exit__=MagicMock(return_value=None))
    sm._subscribers = set(range(subs))
    sm._ws_subscribers = set()
    sm._subscriber_registry = None
    sm.video_source = MagicMock()
    sm.get_recording_status.return_value = {"is_recording": recording, "dvr_id": dvr_id}
    return sm


_UI_DRIVER = """
const vm = require('vm');
const els = {};
const listeners = {};
let confirmOpen = false;
function makeEl(id) {
  const s = new Set();
  const l = {};
  return {
    id, textContent: '', innerHTML: '', hidden: false, style: {}, title: '', disabled: false, dataset: {},
    classList: {
      add(c) { s.add(c); }, remove(c) { s.delete(c); },
      toggle(c, f) { if (f) s.add(c); else s.delete(c); }, contains(c) { return s.has(c); },
    },
    addEventListener(ev, fn) { (l[ev] = l[ev] || []).push(fn); },
    dispatch(ev, payload) { (l[ev] || []).forEach((fn) => fn(payload || {})); },
  };
}
[
  'modal-process-monitor','btn-process-monitor','drawer-btn-processes','btn-close-process-monitor',
  'btn-close-process-monitor-footer','btn-refresh-process-monitor','process-monitor-badge',
  'pm-scope-pill','pm-jobs-scope-hint','pm-stat-active-jobs','pm-stat-stalled','pm-stat-dvr',
  'pm-stat-ai','pm-updated-at','pm-dvr-section','pm-live-ai-section','pm-stat-dvr-wrap',
  'pm-stat-ai-wrap','pm-ai-controls-bar','pm-btn-mode-focus','pm-btn-mode-realtime',
  'pm-btn-mode-pause','pm-btn-hibernate-all','pm-jobs-list','pm-dvr-list','pm-live-ai-list',
  'pm-host-metrics','pm-scheduler-mode-label','pm-error-banner',
].forEach((id) => { els[id] = makeEl(id); });

const fetchCalls = [];
let confirmChoice = false;
const confirmPrompts = [];
let pmUiRefreshed = 0;
let stopRecordShouldFail = false;

const ctx = {
  window: null,
  document: {
    readyState: 'complete', cookie: '',
    getElementById: (id) => els[id] || null,
    querySelector: (sel) => (sel === '[data-confirm-dialog]' && confirmOpen ? { id: 'dlg' } : null),
    querySelectorAll: (sel) => {
      const out = [];
      ['pm-btn-mode-focus','pm-btn-mode-realtime','pm-btn-mode-pause','pm-btn-hibernate-all'].forEach((id) => {
        if (sel.includes('#' + id)) out.push(els[id]);
      });
      return out;
    },
    addEventListener() {},
  },
  AuthSession: { getCsrfToken: () => 'csrf-m3-tok', isAdmin: () => true },
  ProcessingModeUI: { refresh: async () => { pmUiRefreshed += 1; } },
  ConfirmDialog: {
    confirm: async (opts) => { confirmPrompts.push(opts); return confirmChoice; },
  },
  fetch: async (url, opts) => {
    fetchCalls.push({ url, opts: opts || {} });
    if (stopRecordShouldFail && url.endsWith('/record/stop')) {
      return { ok: false, status: 404, json: async () => ({ detail: 'Not recording' }) };
    }
    return { ok: true, status: 200, json: async () => ({ role: 'ADMIN', jobs: [], dvr_rings: [], live_ai: {}, summary: {} }) };
  },
  setInterval: () => 99,
  clearInterval: () => {},
  addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(GUARDS_SRC, ctx);
vm.runInContext(CTRL_SRC, ctx);
vm.runInContext(PM_SRC, ctx);

(async () => {
  fetchCalls.length = 0;
  // 1. Cancel dialog blocks every mutating request (0 network calls)
  confirmChoice = false;
  await ctx.ProcessMonitorControls.cancelJob('j1', {});
  await ctx.ProcessMonitorControls.stopDvr('d1', 'cam_1', false, {});
  await ctx.ProcessMonitorControls.finalizeOrphanDvr('d2', 'cam_2', true, {});
  await ctx.ProcessMonitorControls.setProcessingMode('paused', {});
  await ctx.ProcessMonitorControls.hibernateAllIdle({});
  await ctx.ProcessMonitorControls.evictCamera('cam_1', {});
  if (fetchCalls.length !== 0) throw new Error('Cancel must issue 0 network calls, got ' + fetchCalls.length);
  if (confirmPrompts.length !== 6) throw new Error('Expected 6 confirm prompts, got ' + confirmPrompts.length);

  // 2. Confirm dialog executes exact CSRF POSTs + fallback + ProcessingModeUI.refresh
  confirmChoice = true;
  await ctx.ProcessMonitorControls.setProcessingMode('full_realtime', {});
  if (pmUiRefreshed !== 1) throw new Error('ProcessingModeUI.refresh not called');
  stopRecordShouldFail = true;
  await ctx.ProcessMonitorControls.stopDvr('d_fallback', 'cam_1', false, {});
  await ctx.ProcessMonitorControls.hibernateAllIdle({});
  await ctx.ProcessMonitorControls.evictCamera('cam_1', {});
  const urls = fetchCalls.map((c) => c.url);
  if (!urls.includes('/api/system/processing-mode')) throw new Error('Missing mode POST');
  if (!urls.includes('/api/dvr/d_fallback/finalize')) throw new Error('Missing orphan finalize fallback');
  if (!urls.includes('/api/system/hibernate_all')) throw new Error('Missing hibernate_all POST');
  if (!urls.includes('/api/system/streams/cam_1/evict')) throw new Error('Missing evict POST');
  if (!fetchCalls.every((c) => c.opts.headers && c.opts.headers['X-CSRF-Token'] === 'csrf-m3-tok')) {
    throw new Error('Missing CSRF header on control POST');
  }

  // 3. Render snapshot: scheduler slots, orphan/active DVR buttons, Evict buttons, VIEW hide
  ctx.ProcessMonitor.renderSnapshot({
    role: 'ADMIN', jobs: [],
    dvr_rings: [
      { dvr_id: 'd_own', camera_id: 'cam_1', active: true, is_orphan: false, can_stop: true, health: 'healthy', ring_bytes: 0, max_storage_mb: 50 },
      { dvr_id: 'd_orp', camera_id: 'cam_2', active: true, is_orphan: true, can_stop: true, health: 'stalled', ring_bytes: 0, max_storage_mb: 50 },
    ],
    live_ai: {
      mode: 'full_realtime',
      scheduler: { load_shed_stage: 'NORMAL', active_inferences: 2, max_concurrent_inferences: 4, ewma_inference_ms: 18.4 },
      host: { pid: 1, cpu_percent: 12.3, memory_mb: 256, thread_count: 8 },
      cameras: [{ camera_id: 'cam_1', priority_tier: 'P0', fps: 10, target_fps: 15, inference_lag_ms: 12, subscriber_count: 1, is_running: true, is_hibernating: false, health: 'healthy' }],
    },
    summary: { active_jobs: 0, stalled_count: 1, active_dvr_rings: 2, active_ai_cameras: 1 },
  });
  if (!els['pm-scheduler-mode-label'].textContent.includes('Slots 2/4')) throw new Error('Missing scheduler slots');
  if (!els['pm-scheduler-mode-label'].textContent.includes('EWMA 18ms')) throw new Error('Missing scheduler EWMA');
  if (!els['pm-dvr-list'].innerHTML.includes('Finalize Orphan') || !els['pm-dvr-list'].innerHTML.includes('Stop Recording')) {
    throw new Error('Missing DVR stop/finalize buttons');
  }
  if (!els['pm-live-ai-list'].innerHTML.includes('data-evict-cam-id="cam_1"')) throw new Error('Missing Evict button');
  if (els['pm-ai-controls-bar'].hidden) throw new Error('ADMIN must show AI controls bar');

  // 4. Escape isolation when ConfirmDialog is open
  ctx.ProcessMonitor.open();
  confirmOpen = true;
  (listeners['keydown'] || []).forEach((fn) => fn({ key: 'Escape' }));
  if (!ctx.ProcessMonitor.isOpen()) throw new Error('Escape while ConfirmDialog open must not close modal');
  confirmOpen = false;
  (listeners['keydown'] || []).forEach((fn) => fn({ key: 'Escape' }));
  if (ctx.ProcessMonitor.isOpen()) throw new Error('Escape with no ConfirmDialog must close modal');

  // 5. VIEW role hides toolbar and AuthViewGuards locks selectors
  ctx.ProcessMonitor.renderSnapshot({ role: 'VIEW', jobs: [], dvr_rings: [], live_ai: {}, summary: {} });
  if (!els['pm-ai-controls-bar'].hidden) throw new Error('VIEW must hide AI controls bar');
  ctx.AuthViewGuards.applyViewGuards(false);
  if (!els['pm-btn-mode-pause'].disabled || !els['pm-btn-hibernate-all'].disabled) {
    throw new Error('VIEW must lock Process Monitor admin buttons');
  }
  const selectors = ctx.AuthViewGuards.getViewLockedSelectors();
  if (!selectors.includes('.pm-dvr-stop-action') || !selectors.includes('.pm-evict-cam-action')) {
    throw new Error('Missing dynamic Process Monitor selectors in AuthViewGuards');
  }
  console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestProcessControlsBackendAndRbac(unittest.TestCase):
    """Verify DVR finalize endpoint, process enrichment, hibernate recording guard, and RBAC."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TrackerDB(db_path=str(Path(self._tmp.name) / "test.db"))
        self.addCleanup(self.db.close)
        self.dvr_svc = DvrService()
        self._cfg_svc = admin_cfg_mod.AdminConfigService(
            settings_path=Path(self._tmp.name) / "app_settings.yaml", dvr_service=self.dvr_svc,
        )
        env = patch.dict(os.environ, {
            "IT_AUTH_MODE": "enforce", "TRACKER_SHARED_SECRET": HUB_SECRET, "IT_SESSION_SECRET": "m3-sess-sec",
        })
        env.start()
        self.addCleanup(env.stop)
        admin_cfg_mod.set_admin_config_service(self._cfg_svc)
        self.addCleanup(admin_cfg_mod.set_admin_config_service, None)
        orig_auth = auth_svc_mod._default_auth_service
        auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
        self.addCleanup(setattr, auth_svc_mod, "_default_auth_service", orig_auth)

        self.app = create_app()
        self.app.state.db = self.db
        self.app.state.dvr_service = self.dvr_svc
        self.pool = MagicMock(streams={})
        self.pool.get_stream = lambda cid: self.pool.streams.get(cid)
        self.lifecycle = StreamLifecycleManager(db=self.db, camera_pool=self.pool, autostart_sampler=False)
        self.app.dependency_overrides[deps.get_camera_pool] = lambda: self.pool
        self.app.dependency_overrides[deps.get_lifecycle_manager] = lambda: self.lifecycle
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)

    def test_dvr_finalize_owned_vs_orphan_404_and_view_403(self) -> None:
        w_owned = _make_fake_writer("dvr_owned")
        w_orphan = _make_fake_writer("dvr_orphan")
        self.dvr_svc.register_session("dvr_owned", "cam_1", "owned.mp4", w_owned)
        self.dvr_svc.register_session("dvr_orphan", "cam_2", "orphan.mp4", w_orphan)
        sm1 = _make_fake_stream("cam_1", recording=True, dvr_id="dvr_owned")
        self.pool.streams = {"cam_1": sm1}

        view_resp = self.client.post("/api/dvr/dvr_owned/finalize", headers=_hub_headers(Role.VIEW, "viewer"))
        self.assertEqual(view_resp.status_code, 403)

        admin_hdrs = _hub_headers(Role.ADMIN, "admin")
        r_own = self.client.post("/api/dvr/dvr_owned/finalize", headers=admin_hdrs)
        self.assertEqual(r_own.status_code, 200)
        self.assertFalse(r_own.json()["was_orphan"])
        sm1.stop_recording.assert_called_once()

        r_orp = self.client.post("/api/dvr/dvr_orphan/finalize", headers=admin_hdrs)
        self.assertEqual(r_orp.status_code, 200)
        self.assertTrue(r_orp.json()["was_orphan"])
        w_orphan.release.assert_called_once()

        r_missing = self.client.post("/api/dvr/does_not_exist/finalize", headers=admin_hdrs)
        self.assertEqual(r_missing.status_code, 404)

    def test_process_monitor_enriches_dvr_owner_and_orphan_flags(self) -> None:
        w_owned = _make_fake_writer("dvr_owned")
        w_orphan = _make_fake_writer("dvr_orphan")
        self.dvr_svc.register_session("dvr_owned", "cam_1", "owned.mp4", w_owned)
        self.dvr_svc.register_session("dvr_orphan", "cam_2", "orphan.mp4", w_orphan)
        self.pool.streams = {"cam_1": _make_fake_stream("cam_1", recording=True, dvr_id="dvr_owned")}

        snap = ProcessMonitorService().get_snapshot(
            AuthContext(
                role=Role.ADMIN, subject="admin", auth_method="hub",
                auth_mode="enforce", authenticated=True,
            ),
            dvr_svc=self.dvr_svc, pool=self.pool,
        )
        by_id = {r["dvr_id"]: r for r in snap["dvr_rings"]}
        self.assertTrue(by_id["dvr_owned"]["is_recording_owner"])
        self.assertFalse(by_id["dvr_owned"]["is_orphan"])
        self.assertTrue(by_id["dvr_owned"]["can_stop"])
        self.assertFalse(by_id["dvr_orphan"]["is_recording_owner"])
        self.assertTrue(by_id["dvr_orphan"]["is_orphan"])
        self.assertTrue(by_id["dvr_orphan"]["can_stop"])

    def test_hibernate_all_skips_active_recordings_and_evict_rbac(self) -> None:
        sm_rec = _make_fake_stream("cam_rec", recording=True, dvr_id="d1", subs=0)
        sm_idle = _make_fake_stream("cam_idle", recording=False, subs=0)
        sm_view = _make_fake_stream("cam_view", recording=False, subs=2)
        self.pool.streams = {"cam_rec": sm_rec, "cam_idle": sm_idle, "cam_view": sm_view}

        res = self.lifecycle.hibernate_all_idle()
        self.assertEqual(res["channels"], ["cam_idle"])
        self.assertEqual(res["skipped_recording"], ["cam_rec"])
        self.assertFalse(sm_rec._is_hibernating)
        self.assertTrue(sm_idle._is_hibernating)

        r_view = self.client.post("/api/system/streams/cam_view/evict", headers=_hub_headers(Role.VIEW, "v"))
        self.assertEqual(r_view.status_code, 403)
        r_admin = self.client.post("/api/system/streams/cam_view/evict", headers=_hub_headers(Role.ADMIN, "a"))
        self.assertEqual(r_admin.status_code, 200)
        self.assertTrue(r_admin.json()["success"])


class TestProcessMonitorControlsNodeVm(unittest.TestCase):
    """Verify ConfirmDialog gating, Escape isolation, ProcessingModeUI sync, and VIEW locking."""

    def test_process_monitor_controls_ui_vm(self) -> None:
        guards = (REPO_ROOT / "dashboard/static/js/auth_view_guards.js").read_text(encoding="utf-8")
        ctrl = (REPO_ROOT / "dashboard/static/js/process_monitor_controls.js").read_text(encoding="utf-8")
        pm = (REPO_ROOT / "dashboard/static/js/process_monitor.js").read_text(encoding="utf-8")
        script = (
            f"const GUARDS_SRC = {json.dumps(guards)};\n"
            f"const CTRL_SRC = {json.dumps(ctrl)};\n"
            f"const PM_SRC = {json.dumps(pm)};\n"
            + _UI_DRIVER
        )
        proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
