"""Step 4 Milestone 2 tests: Scoped Process Monitor, RBAC Job Ownership & Modal (OBS-100)."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from dashboard import dependencies as deps
from dashboard.app import create_app
from dashboard.routers import video_jobs as video_jobs_router_mod
from dashboard.services import admin_config_service as admin_cfg_mod
from dashboard.services import auth_service as auth_svc_mod
from dashboard.services.auth_service import AuthContext, Role, sign_hub_token
from dashboard.services.dvr_service import DvrService
from dashboard.services.process_monitor_service import ProcessMonitorService
from dashboard.services.video_jobs_service import VideoJobManager, get_video_job_manager, reset_video_job_manager
from dashboard.services.video_transcoder import VideoTranscodeService
from intelligent_tracker.database import TrackerDB

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_SECRET = "step4-test-hub-secret-key"

_PM_JS_DRIVER = """
const vm = require('vm');
const els = {};
function makeEl(id) {
  const s = new Set();
  return {
    id, textContent: '', innerHTML: '', hidden: false, style: {}, title: '',
    classList: { toggle(c, f) { if (f) s.add(c); else s.delete(c); }, contains(c) { return s.has(c); } },
    addEventListener() {},
  };
}
[
  'modal-process-monitor','btn-process-monitor','drawer-btn-processes','btn-close-process-monitor',
  'btn-close-process-monitor-footer','btn-refresh-process-monitor','process-monitor-badge',
  'pm-scope-pill','pm-jobs-scope-hint','pm-stat-active-jobs','pm-stat-stalled','pm-stat-dvr',
  'pm-stat-ai','pm-updated-at','pm-dvr-section','pm-live-ai-section','pm-stat-dvr-wrap',
  'pm-stat-ai-wrap','pm-jobs-list','pm-dvr-list','pm-live-ai-list','pm-host-metrics',
  'pm-scheduler-mode-label','pm-error-banner'
].forEach((id) => { els[id] = makeEl(id); });

const fetchCalls = [];
let intervals = 0, cleared = 0;
const ctx = {
  window: null,
  document: { readyState: 'complete', cookie: '', getElementById: (id) => els[id] || null, addEventListener() {} },
  AuthSession: { getCsrfToken: () => 'csrf-tok-123' },
  fetch: async (url, opts) => {
    fetchCalls.push({ url, opts: opts || {} });
    return { ok: true, status: 200, json: async () => ({ role: 'VIEW', jobs: [], dvr_rings: [], live_ai: {}, summary: {} }) };
  },
  setInterval: () => { intervals += 1; return 42; },
  clearInterval: (id) => { if (id === 42) cleared += 1; },
  addEventListener() {},
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(SRC, ctx);
(async () => {
  ctx.ProcessMonitor.renderSnapshot({
    role: 'VIEW',
    jobs: [{ job_id: 'j1', job_type: 'transcode', filename: 'a.mp4', status: 'running', progress: 40, stage: 'enc', created_by: 'alice', pid: 101, stall_seconds: 45, health: 'stalled', can_cancel: true }],
    dvr_rings: [], live_ai: { cameras: [], scheduler: null, host: null },
    summary: { active_jobs: 1, stalled_jobs: 1, active_dvr_rings: 0, active_ai_cameras: 0, stalled_count: 1 },
  });
  if (!els['pm-dvr-section'].hidden || !els['pm-live-ai-section'].hidden) throw new Error('VIEW must hide admin sections');
  if (!els['pm-jobs-list'].innerHTML.includes('PID 101') || !els['pm-jobs-list'].innerHTML.includes('data-cancel-job-id="j1"')) throw new Error('Missing PID or cancel button');
  if (!els['process-monitor-badge'].classList.contains('has-stall')) throw new Error('Badge must reflect stall');

  ctx.ProcessMonitor.renderSnapshot({
    role: 'ADMIN', jobs: [],
    dvr_rings: [{ dvr_id: 'd1', camera_id: 'c1', active: true, pid: 202, segment_count: 3, ring_bytes: 1048576, max_storage_mb: 50, health: 'healthy' }],
    live_ai: { mode: 'focus_only', scheduler: { load_shed_stage: 'NORMAL' }, host: { pid: 99, cpu_percent: 5, memory_mb: 120, thread_count: 4 }, cameras: [{ camera_id: 'c1', priority_tier: 'P0', fps: 15, target_fps: 15, inference_lag_ms: 12, subscriber_count: 1, health: 'healthy' }] },
    summary: { active_jobs: 0, stalled_jobs: 0, active_dvr_rings: 1, active_ai_cameras: 1, stalled_count: 0 },
  });
  if (els['pm-dvr-section'].hidden || els['pm-live-ai-section'].hidden) throw new Error('ADMIN must show DVR & Live AI sections');
  if (!els['pm-dvr-list'].innerHTML.includes('PID 202')) throw new Error('Missing DVR PID');

  ctx.ProcessMonitor.open();
  if (intervals < 1 || !ctx.ProcessMonitor.isOpen()) throw new Error('open() must start polling');
  ctx.ProcessMonitor.close();
  if (cleared < 1 || ctx.ProcessMonitor.isOpen()) throw new Error('close() must stop polling');

  const ok = await ctx.ProcessMonitor.cancelJob('j1');
  if (!ok) throw new Error('cancelJob failed');
  const cancelCall = fetchCalls.find((c) => c.url === '/api/processes/jobs/j1/cancel');
  if (!cancelCall || cancelCall.opts.method !== 'POST' || cancelCall.opts.headers['X-CSRF-Token'] !== 'csrf-tok-123') {
    throw new Error('Missing POST or CSRF header on cancelJob');
  }
  console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _hub_headers(role: Role, subject: str) -> dict[str, str]:
    return {"X-Hub-Auth": sign_hub_token(subject, role, HUB_SECRET)}


def _make_fake_dvr_service() -> DvrService:
    svc = DvrService()
    fake_proc = MagicMock(pid=42424)
    fake_proc.poll.return_value = None
    fake_writer = MagicMock(_proc=fake_proc)
    manifest = {
        "dvr_id": "dvr_cam1", "camera_id": "cam_1", "filename": "cam1.mp4",
        "active": True, "using_fallback": False, "segment_count": 4,
        "ring_bytes": 2 * 1024 * 1024, "max_storage_mb": 100.0, "duration_s": 8.0,
        "started_at": time.time() - 10.0,
    }
    svc._sessions["dvr_cam1"] = {"writer": fake_writer, "active": True, "dvr_dir": "."}
    setattr(svc, "list_sessions", MagicMock(return_value=[manifest]))
    return svc


def _wait_runner(_job: Any, ev: threading.Event, _cb: Any) -> dict[str, Any]:
    ev.wait(2.0)
    return {"ok": True}


class TestProcessMonitorAndJobRbac(unittest.TestCase):
    """Verify RBAC job ownership, CSRF enforcement, zero DVR/AI leakage, and stall detection."""

    def _init_auth_env(self) -> None:
        self._cfg_svc = admin_cfg_mod.AdminConfigService(
            settings_path=Path(self._tmp.name) / "app_settings.yaml", dvr_service=DvrService(),
        )
        env = patch.dict(os.environ, {
            "IT_AUTH_MODE": "enforce", "TRACKER_SHARED_SECRET": HUB_SECRET, "IT_SESSION_SECRET": "step4-session-secret",
        })
        env.start()
        self.addCleanup(env.stop)
        admin_cfg_mod.set_admin_config_service(self._cfg_svc)
        self.addCleanup(admin_cfg_mod.set_admin_config_service, None)
        orig_auth = auth_svc_mod._default_auth_service
        auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
        self.addCleanup(setattr, auth_svc_mod, "_default_auth_service", orig_auth)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._videos_dir = os.path.join(self._tmp.name, "videos")
        os.makedirs(self._videos_dir, exist_ok=True)
        for name in ("clip_a.mp4", "clip_b.mp4"):
            Path(self._videos_dir, name).write_bytes(b"\x00\x00\x00\x18ftypmp42")
        self._db = TrackerDB(db_path=os.path.join(self._tmp.name, "tracker.db"))
        self.addCleanup(self._db.close)
        self._init_auth_env()

        orig_vdir = video_jobs_router_mod.VIDEOS_DIR
        video_jobs_router_mod.VIDEOS_DIR = self._videos_dir
        self.addCleanup(setattr, video_jobs_router_mod, "VIDEOS_DIR", orig_vdir)
        reset_video_job_manager()
        self.addCleanup(reset_video_job_manager)

        self._app = create_app()
        self._app.state.db = self._db
        self._app.state.dvr_service = _make_fake_dvr_service()
        orig_db = deps._db
        deps._db = self._db
        self.addCleanup(setattr, deps, "_db", orig_db)

        fake_pool = MagicMock(streams={}, _lock=threading.Lock())
        fake_lm = MagicMock()
        fake_lm.get_diagnostics.return_value = {
            "pid": 1234, "cpu_percent": 12.5, "memory_mb": 256.0, "thread_count": 8,
            "total_streams": 1, "active_streams": 1, "hibernating_streams": 0, "streams": [],
        }
        self._app.dependency_overrides[deps.get_camera_pool] = lambda: fake_pool
        self._app.dependency_overrides[deps.get_stream_manager] = lambda: None
        self._app.dependency_overrides[deps.get_lifecycle_manager] = lambda: fake_lm
        self.addCleanup(self._app.dependency_overrides.clear)
        self.client = TestClient(self._app)

    def _spawn_blocking_job(self, filename: str, headers: dict[str, str]) -> tuple[str, threading.Event]:
        gate = threading.Event()
        self.addCleanup(gate.set)

        def _fake_transcode(**kwargs: Any) -> bool:
            if callable(kwargs.get("on_process_start")):
                kwargs["on_process_start"](55123)
            if callable(kwargs.get("progress_callback")):
                kwargs["progress_callback"]({"percent": 25.0, "stage": "transcoding"})
            stop_ev = kwargs.get("stop_event")
            while not gate.is_set() and not (stop_ev and stop_ev.is_set()):
                time.sleep(0.02)
            Path(kwargs["output_path"]).write_bytes(b"ok")
            return True

        with patch.object(VideoTranscodeService, "transcode_to_h264_async", side_effect=_fake_transcode):
            resp = self.client.post(f"/api/videos/{filename}/transcode", headers=headers)
            self.assertEqual(resp.status_code, 202, resp.text)
            job_id = resp.json()["job_id"]
            for _ in range(40):
                job = get_video_job_manager().get_job(job_id)
                if job and job.pid == 55123:
                    break
                time.sleep(0.02)
            return job_id, gate

    def test_view_user_isolation_and_admin_full_visibility(self) -> None:
        alice, bob, admin = _hub_headers(Role.VIEW, "alice"), _hub_headers(Role.VIEW, "bob"), _hub_headers(Role.ADMIN, "root_admin")
        alice_job_id, _ = self._spawn_blocking_job("clip_a.mp4", alice)
        bob_job_id, _ = self._spawn_blocking_job("clip_b.mp4", bob)

        d_alice = self.client.get("/api/processes", headers=alice).json()
        self.assertEqual([j["job_id"] for j in d_alice["jobs"]], [alice_job_id])
        self.assertEqual(d_alice["jobs"][0]["created_by"], "alice")
        self.assertEqual(d_alice["jobs"][0]["pid"], 55123)
        self.assertIsNotNone(d_alice["jobs"][0]["last_progress_at"])
        self.assertEqual(d_alice["dvr_rings"], [])
        self.assertEqual(d_alice["live_ai"]["cameras"], [])
        self.assertIsNone(d_alice["live_ai"]["scheduler"])
        self.assertIsNone(d_alice["live_ai"]["host"])

        self.assertEqual(self.client.get(f"/api/videos/jobs/{alice_job_id}", headers=bob).status_code, 403)
        self.assertEqual(self.client.post(f"/api/videos/jobs/{alice_job_id}/cancel", headers=bob).status_code, 403)
        self.assertEqual(self.client.post(f"/api/processes/jobs/{alice_job_id}/cancel", headers=bob).status_code, 403)
        self.assertEqual(self.client.post("/api/videos/clip_a.mp4/transcode?force=true", headers=alice).status_code, 403)

        d_admin = self.client.get("/api/processes", headers=admin).json()
        self.assertEqual({j["job_id"] for j in d_admin["jobs"]}, {alice_job_id, bob_job_id})
        self.assertEqual(d_admin["dvr_rings"][0]["pid"], 42424)
        self.assertEqual(d_admin["live_ai"]["host"]["pid"], 1234)
        self.assertEqual(self.client.post(f"/api/processes/jobs/{alice_job_id}/cancel", headers=alice).status_code, 200)
        self.assertEqual(self.client.post(f"/api/processes/jobs/{bob_job_id}/cancel", headers=admin).status_code, 200)

    def test_require_login_for_view_and_session_csrf_enforcement(self) -> None:
        self._cfg_svc.update_settings({"auth": {"require_login_for_view": True}})
        self.assertEqual(self.client.post("/api/videos/clip_a.mp4/transcode").status_code, 401)

        auth_svc = auth_svc_mod.get_auth_service()
        sess_cookie = auth_svc.create_session_token("viewer_sess", role=Role.VIEW)
        csrf_tok = "csrf-session-token-xyz"
        job = get_video_job_manager().submit_job("transcode", "clip_a.mp4", _wait_runner, created_by="viewer_sess")
        self.client.cookies.set(auth_svc_mod.SESSION_COOKIE_NAME, sess_cookie)
        self.client.cookies.set(auth_svc_mod.CSRF_COOKIE_NAME, csrf_tok)

        self.assertEqual(self.client.post(f"/api/processes/jobs/{job.job_id}/cancel").status_code, 403)
        ok = self.client.post(
            f"/api/processes/jobs/{job.job_id}/cancel",
            headers={auth_svc_mod.CSRF_HEADER_NAME: csrf_tok},
        )
        self.assertEqual(ok.status_code, 200)

    def test_stall_detection_and_transcoder_pid_hook(self) -> None:
        mgr = VideoJobManager(max_concurrent=1)
        self.addCleanup(mgr.shutdown)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def _runner(j: Any, _ev: threading.Event, cb: Any) -> dict[str, Any]:
            mgr.set_job_pid(j.job_id, 77889)
            cb({"percent": 10.0, "stage": "encoding"})
            started.set()
            release.wait(2.0)
            return {}

        job = mgr.submit_job("transcode", "clip_a.mp4", _runner, created_by="alice")
        self.assertTrue(started.wait(2.0))
        with mgr._lock:
            job.last_progress_at = time.time() - 95.0

        svc = ProcessMonitorService(job_stall_threshold_s=30.0)
        ctx = AuthContext(role=Role.VIEW, subject="alice", auth_method="hub_token", auth_mode="enforce", authenticated=True)
        snap = svc.get_snapshot(ctx, job_mgr=mgr)
        self.assertEqual(snap["jobs"][0]["pid"], 77889)
        self.assertEqual(snap["jobs"][0]["health"], "stalled")
        self.assertGreaterEqual(snap["jobs"][0]["stall_seconds"], 90.0)
        self.assertEqual(snap["summary"]["stalled_jobs"], 1)

        seen_pids: list[int] = []
        fake_proc = MagicMock(pid=99112, stdout=io.StringIO(""), stderr=io.StringIO(""), returncode=0)
        fake_proc.poll.return_value = 0
        src, dst = os.path.join(self._videos_dir, "clip_a.mp4"), os.path.join(self._videos_dir, "clip_a_h264.mp4")
        with patch("dashboard.services.video_transcoder.subprocess.Popen", return_value=fake_proc), \
             patch.object(VideoTranscodeService, "probe_video", return_value={"duration": 1.0}), \
             patch("dashboard.services.video_transcoder._promote_staging_file"):
            VideoTranscodeService.transcode_to_h264_async(src, dst, on_process_start=seen_pids.append)
        self.assertEqual(seen_pids, [99112])


class TestProcessMonitorFrontendContract(unittest.TestCase):
    """Node VM contract tests for process_monitor.js and index.html line budget."""

    def test_index_html_budget_and_process_monitor_ids(self) -> None:
        lines = (REPO_ROOT / "dashboard" / "static" / "index.html").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 179, f"index.html has {len(lines)} lines (cap <= 179)")
        content = "\n".join(lines)
        for token in ('id="btn-process-monitor"', 'id="process-monitor-badge"', 'id="drawer-btn-processes"'):
            self.assertIn(token, content)

    def test_process_monitor_js_role_scoping_polling_and_csrf_cancel(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available")
        js_src = (REPO_ROOT / "dashboard" / "static" / "js" / "process_monitor.js").read_text(encoding="utf-8")
        driver = _PM_JS_DRIVER.replace("SRC", json.dumps(js_src))
        res = subprocess.run([node, "-e", driver], capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("OK", res.stdout)
