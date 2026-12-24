#!/usr/bin/env python3
"""Step 2 Session 7 tests: loopback diagnostics decoupling, superuser resume, and RBAC UI guards."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.routers import auth as auth_router_mod
from dashboard.services import auth_service as auth_svc_mod
from dashboard.services import diagnostic_bridge
from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
from dashboard.services.auth_middleware import RbacAuthMiddleware, is_same_origin_request
from dashboard.services.dvr_service import DvrService

REPO_ROOT = Path(__file__).resolve().parents[1]
_HAS_OBS_ENGINE = diagnostic_bridge._obs is not None
_SKIP_NO_OBS = "system-diagnostics observation_routes engine not installed"
_NODE = shutil.which("node")


def _run_node(script: str) -> dict:
    """Execute a Node VM harness via stdin (avoids Windows WinError 206 command length limits)."""
    proc = subprocess.run(
        [_NODE or "node", "-"],
        input=script,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        cwd=str(REPO_ROOT),
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM test failed ({proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep2Session7DiagnosticsAndRbacBackend(unittest.TestCase):
    """Verify loopback /api/diagnostics/* gating in VIEW and POST /api/auth/resume-superuser."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)
        self._orig_auth_svc = auth_svc_mod._default_auth_service
        auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
        self.addCleanup(setattr, auth_svc_mod, "_default_auth_service", self._orig_auth_svc)
        self.admin_cfg = AdminConfigService(settings_path=self.tmpdir / "settings.yaml", dvr_service=DvrService())
        set_admin_config_service(self.admin_cfg)
        self.addCleanup(set_admin_config_service, None)

    def _make_app(self, *, mount_diag: bool = True) -> FastAPI:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        app.include_router(auth_router_mod.router)
        if mount_diag and diagnostic_bridge.observations_enabled():
            diagnostic_bridge.register_observation_routes(app, workspace_root=self.tmpdir)
        return app

    def test_diagnostics_flag_off_returns_404_on_post_in_view(self) -> None:
        env = {"IT_AUTH_MODE": "enforce", "FRONTIER_DEBUG_OBSERVATIONS": "0"}
        with patch.dict(os.environ, env, clear=False):
            client = TestClient(self._make_app(mount_diag=False), client=("127.0.0.1", 50000))
            resp = client.post(
                "/api/diagnostics/observation",
                json={"kind": "finding", "title": "flag off"},
                headers={"X-Diagnostics-Client": "hud", "Sec-Fetch-Site": "same-origin"},
            )
            self.assertEqual(resp.status_code, 404)

    @unittest.skipUnless(_HAS_OBS_ENGINE, _SKIP_NO_OBS)
    def test_diagnostics_loopback_view_stepdown_allowed_with_hud_and_same_origin(self) -> None:
        env = {"IT_AUTH_MODE": "superuser", "FRONTIER_DEBUG_OBSERVATIONS": "1"}
        with patch.dict(os.environ, env, clear=False):
            app = self._make_app()
            for host in ("127.0.0.1", "::1"):
                client = TestClient(app, client=(host, 50000))
                self.assertEqual(client.post("/api/auth/logout").status_code, 200)
                self.assertEqual(client.get("/api/auth/status").json()["auth_method"], "view_stepdown")
                resp = client.post(
                    "/api/diagnostics/observation?dry_run=1",
                    json={"kind": "bug", "title": "probe"},
                    headers={"X-Diagnostics-Client": "hud", "Sec-Fetch-Site": "same-origin"},
                )
                self.assertNotIn(resp.status_code, (401, 403), f"host={host} blocked: {resp.text}")
                resp_origin = client.post(
                    "/api/diagnostics/observation?dry_run=1",
                    json={"kind": "bug", "title": "origin"},
                    headers={"X-Diagnostics-Client": "hud", "Origin": "http://testserver"},
                )
                self.assertNotIn(resp_origin.status_code, (401, 403), f"origin host={host} blocked")

    @unittest.skipUnless(_HAS_OBS_ENGINE, _SKIP_NO_OBS)
    def test_diagnostics_rejects_missing_header_cross_site_and_non_loopback(self) -> None:
        env = {"IT_AUTH_MODE": "superuser", "FRONTIER_DEBUG_OBSERVATIONS": "1"}
        with patch.dict(os.environ, env, clear=False):
            app = self._make_app()
            client = TestClient(app, client=("127.0.0.1", 50000))
            client.post("/api/auth/logout")
            bad_headers = [
                {"Sec-Fetch-Site": "same-origin"},
                {"X-Diagnostics-Client": "hud", "Sec-Fetch-Site": "cross-site"},
                {"X-Diagnostics-Client": "hud", "Origin": "https://evil.example"},
                {"X-Diagnostics-Client": "hud"},
            ]
            for hdrs in bad_headers:
                resp = client.post("/api/diagnostics/observation", json={"kind": "bug"}, headers=hdrs)
                self.assertEqual(resp.status_code, 403, f"headers={hdrs} should be 403")
            remote = TestClient(app, client=("203.0.113.10", 50000))
            resp_remote = remote.post(
                "/api/diagnostics/observation",
                json={"kind": "bug"},
                headers={"X-Diagnostics-Client": "hud", "Sec-Fetch-Site": "same-origin"},
            )
            self.assertEqual(resp_remote.status_code, 403)
            for proxy_hdr in (
                {"X-Forwarded-For": "127.0.0.1"},
                {"Forwarded": "for=127.0.0.1"},
                {"X-Real-IP": "127.0.0.1"},
                {"X-Forwarded-Host": "evil.example"},
            ):
                hdrs = {"X-Diagnostics-Client": "hud", "Sec-Fetch-Site": "same-origin", **proxy_hdr}
                self.assertEqual(client.get("/api/diagnostics/health", headers=proxy_hdr).status_code, 403)
                self.assertEqual(client.post("/api/diagnostics/observation", json={"kind": "bug"}, headers=hdrs).status_code, 403)

    def test_resume_superuser_enforce_and_missing_stepdown_return_403(self) -> None:
        app = self._make_app(mount_diag=False)
        with patch.dict(os.environ, {"IT_AUTH_MODE": "enforce"}, clear=False):
            r = TestClient(app).post("/api/auth/resume-superuser", headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(r.status_code, 403)
        with patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False):
            r = TestClient(app).post("/api/auth/resume-superuser", headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(r.status_code, 403)

    def test_resume_superuser_origin_guards_and_recovery(self) -> None:
        app = self._make_app(mount_diag=False)
        with patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False):
            client = TestClient(app)
            self.assertEqual(client.post("/api/auth/logout").status_code, 200)
            self.assertEqual(client.get("/api/auth/status").json()["role"], "VIEW")
            for hdrs in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.example"}):
                self.assertEqual(client.post("/api/auth/resume-superuser", headers=hdrs).status_code, 403)
            ok = client.post("/api/auth/resume-superuser", headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["role"], "ADMIN")
            status = client.get("/api/auth/status").json()
            self.assertEqual(status["role"], "ADMIN")
            self.assertEqual(status["auth_method"], "superuser")

    def test_is_same_origin_rejects_origin_without_host(self) -> None:
        self.assertFalse(is_same_origin_request({"Origin": "http://testserver"}))
        self.assertFalse(is_same_origin_request({"Origin": "http://testserver", "Host": "   "}))
        self.assertFalse(is_same_origin_request({"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}))
        self.assertFalse(is_same_origin_request({"Origin": "http://evil.example", "Host": "testserver"}))
        self.assertTrue(is_same_origin_request({"Origin": "http://testserver", "Host": "testserver"}))
        self.assertTrue(is_same_origin_request({"Sec-Fetch-Site": "same-origin"}))


_JS_AUTH_LIFECYCLE = """
const vm = require('vm');
const calls = [], listeners = {}, wsInstances = [];
let statusResp = { role: 'VIEW', auth_mode: 'superuser', auth_method: 'view_stepdown', authenticated: false };
function makeWs(url) { const ws = { url, readyState: 1, close() {}, send() {} }; wsInstances.push(ws); return ws; }
const ctx = {
  console, setTimeout: (fn) => { fn(); return 1; }, clearTimeout() {},
  CustomEvent: function(t, o) { this.type = t; this.detail = o.detail; },
  location: { protocol: 'http:', host: '127.0.0.1:8000', origin: 'http://127.0.0.1:8000' },
  WebSocket: makeWs, dispatchEvent() {},
  addEventListener: (e, fn) => { (listeners[e] = listeners[e] || []).push(fn); },
  fetch: async (url, init) => {
    calls.push({ url, method: (init && init.method) || 'GET' });
    if (url === '/api/auth/resume-superuser') statusResp = { role: 'ADMIN', auth_mode: 'superuser', auth_method: 'superuser', authenticated: true };
    return { ok: true, status: 200, json: async () => statusResp };
  },
  document: {
    readyState: 'loading', hidden: false, cookie: '', body: { dataset: {} },
    getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__AUTH_JS__, ctx);
vm.runInContext(__TEL_JS__, ctx);
(async () => {
  await ctx.AuthSession.init();
  const baseCount = calls.filter(c => c.url === '/api/auth/status').length;
  for (const fn of (listeners.online || [])) await fn();
  const afterOnline = calls.filter(c => c.url === '/api/auth/status').length;
  ctx.TelemetryGateway.initWebSocket('cam_a', () => {}, () => {});
  wsInstances[0].onclose({ code: 1006 });
  wsInstances[1].onopen();
  await Promise.resolve();
  const afterWs = calls.filter(c => c.url === '/api/auth/status').length;
  const resumed = await ctx.AuthSession.resumeSuperuser();
  const postedResume = calls.some(c => c.url === '/api/auth/resume-superuser' && c.method === 'POST');
  console.log(JSON.stringify({ baseCount, afterOnline, afterWs, resumedRole: resumed.role, postedResume }));
})().catch(e => { console.error(e); process.exit(1); });
"""

_JS_ADMIN_MODAL = """
const vm = require('vm');
const els = {};
function mkEl(id) {
  const h = {};
  return (els[id] = { id, hidden: false, textContent: '', className: '', value: '', style: {}, dataset: {},
    addEventListener: (e, fn) => { h[e] = fn; }, click: async () => h.click && await h.click(),
    querySelectorAll: () => [], getAttribute: () => null });
}
['btn-admin-logout', 'btn-admin-resume-superuser', 'admin-modal-feedback', 'admin-stat-role',
 'admin-stat-subject', 'admin-stat-mode', 'admin-stat-method', 'modal-admin-config'].forEach(mkEl);
let status = { role: 'VIEW', role_label: 'VIEW', subject: 'anonymous', auth_mode: 'enforce', auth_method: 'anonymous', is_admin: false };
let resumed = 0; const listeners = {};
const ctx = {
  console, addEventListener: (e, fn) => { listeners[e] = fn; },
  fetch: async () => ({ ok: true, json: async () => ({ sessions: [] }) }),
  AuthSession: {
    getStatus: () => status, refresh: async () => status,
    logout: async () => { status = { ...status, role: 'VIEW', role_label: 'VIEW', is_admin: false, auth_mode: 'superuser', auth_method: 'view_stepdown' }; return true; },
    resumeSuperuser: async () => { resumed += 1; status = { ...status, role: 'ADMIN', role_label: 'SUPERUSER', is_admin: true, auth_mode: 'superuser', auth_method: 'superuser' }; return status; },
  },
  document: { readyState: 'complete', getElementById: (id) => els[id] || null, querySelectorAll: () => [], addEventListener() {} },
};
ctx.window = ctx; vm.createContext(ctx); vm.runInContext(__MODAL_JS__, ctx);
(async () => {
  listeners['auth-session-changed']({ detail: { auth_mode: 'enforce', auth_method: 'anonymous', role: 'VIEW', is_admin: false } });
  const hiddenEnforce = els['btn-admin-resume-superuser'].hidden;
  listeners['auth-session-changed']({ detail: { auth_mode: 'superuser', auth_method: 'superuser', role: 'ADMIN', is_admin: true } });
  const hiddenActive = els['btn-admin-resume-superuser'].hidden;
  await els['btn-admin-logout'].click();
  const visibleStepdown = !els['btn-admin-resume-superuser'].hidden;
  const logoutMsg = els['admin-modal-feedback'].textContent;
  await els['btn-admin-resume-superuser'].click();
  console.log(JSON.stringify({ hiddenEnforce, hiddenActive, visibleStepdown, logoutMsg, resumed, afterRole: els['admin-stat-role'].textContent }));
})().catch(e => { console.error(e); process.exit(1); });
"""

_JS_DRAG_AND_GUARDS = """
const vm = require('vm');
let admin = false;
const els = {
  'btn-video-add-camera': { id: 'btn-video-add-camera', disabled: true, title: 'locked', dataset: { rbacViewLocked: '1' } },
  'btn-video-analyze': { id: 'btn-video-analyze', disabled: false, title: '', dataset: {} },
};
const delBtn = { disabled: true, title: 'locked', dataset: { rbacViewLocked: '1' } };
const ctx = {
  console, setTimeout, clearTimeout,
  AuthSession: { isAdmin: () => admin },
  HudHubManager: { getHubs: () => ({ canvas_hub: { id: 'canvas_hub', x: 0.1, y: 0.1, visible: true } }), setHubs() {}, saveHubPosition() {} },
  Studio: { drawOverlay() {} },
  document: {
    readyState: 'loading', body: {}, addEventListener() {},
    getElementById: (id) => els[id] || null,
    querySelectorAll: (s) => s === '.video-file-card' ? [{ getAttribute: () => 'clip.mp4', querySelector: (q) => q === '.btn-del-video' ? delBtn : null, classList: { add() {}, remove() {} } }] : [],
  },
};
ctx.window = ctx; vm.createContext(ctx);
vm.runInContext(__DRAG_JS__, ctx); vm.runInContext(__GUARDS_JS__, ctx); vm.runInContext(__JOBS_JS__, ctx);
ctx.StudioHubDrag.syncScene({ width: 640, height: 480 }, { activeCamera: 'cam_1', overlayVisibility: { hud: true } }, 'idle');
const hitView = ctx.StudioHubDrag.hitTestHub({ x: 80, y: 60 }, { width: 640, height: 480 });
const downView = ctx.StudioHubDrag.onPointerDown({ x: 80, y: 60 }, { width: 640, height: 480 });
admin = true;
const hitAdmin = Boolean(ctx.StudioHubDrag.hitTestHub({ x: 80, y: 60 }, { width: 640, height: 480 }));
admin = false;
const fakeClient = { getAllActiveJobs: () => [], getActiveJob: () => null };
ctx.VideoJobUI.syncActiveJobUI(fakeClient, 'clip.mp4');
ctx.VideoJobUI.updateSidebarCards(fakeClient);
console.log(JSON.stringify({
  hitView, downView, hitAdmin,
  addDisabled: els['btn-video-add-camera'].disabled, delDisabled: delBtn.disabled,
  selectors: ctx.AuthViewGuards.getViewLockedSelectors(),
}));
"""


@unittest.skipUnless(_NODE, "node binary required for frontend VM tests")
class TestStep2Session7RbacFrontendVM(unittest.TestCase):
    """Verify AuthSession refresh/resume, AdminConfigModal, StudioHubDrag, and VideoJobUI guards."""

    def test_auth_session_lifecycle_and_resume_and_ws_reconnect(self) -> None:
        auth_js = (REPO_ROOT / "dashboard/static/js/auth_session.js").read_text(encoding="utf-8")
        tel_js = (REPO_ROOT / "dashboard/static/js/telemetry.js").read_text(encoding="utf-8")
        out = _run_node(_JS_AUTH_LIFECYCLE.replace("__AUTH_JS__", json.dumps(auth_js)).replace("__TEL_JS__", json.dumps(tel_js)))
        self.assertGreater(out["afterOnline"], out["baseCount"])
        self.assertGreater(out["afterWs"], out["afterOnline"])
        self.assertTrue(out["postedResume"])
        self.assertEqual(out["resumedRole"], "ADMIN")

    def test_admin_modal_logout_boolean_and_resume_visibility(self) -> None:
        modal_js = (REPO_ROOT / "dashboard/static/js/admin_config_modal.js").read_text(encoding="utf-8")
        out = _run_node(_JS_ADMIN_MODAL.replace("__MODAL_JS__", json.dumps(modal_js)))
        self.assertTrue(out["hiddenEnforce"])
        self.assertTrue(out["hiddenActive"])
        self.assertTrue(out["visibleStepdown"])
        self.assertIn("VIEW", out["logoutMsg"])
        self.assertEqual(out["resumed"], 1)
        self.assertEqual(out["afterRole"], "SUPERUSER")

    def test_studio_hub_drag_view_guard_and_new_locked_selectors(self) -> None:
        drag_js = (REPO_ROOT / "dashboard/static/js/studio_hub_drag.js").read_text(encoding="utf-8")
        guards_js = (REPO_ROOT / "dashboard/static/js/auth_view_guards.js").read_text(encoding="utf-8")
        jobs_js = (REPO_ROOT / "dashboard/static/js/video_jobs_ui.js").read_text(encoding="utf-8")
        script = (
            _JS_DRAG_AND_GUARDS
            .replace("__DRAG_JS__", json.dumps(drag_js))
            .replace("__GUARDS_JS__", json.dumps(guards_js))
            .replace("__JOBS_JS__", json.dumps(jobs_js))
        )
        out = _run_node(script)
        self.assertIsNone(out["hitView"])
        self.assertFalse(out["downView"])
        self.assertTrue(out["hitAdmin"])
        self.assertTrue(out["addDisabled"])
        self.assertTrue(out["delDisabled"])
        for sel in (
            ".overlay-feature-pill[data-hub-id]", "#btn-live-title-edit-camera",
            '#live-overlay-control-bar input[type="checkbox"]', "#btn-resume-processing-mode",
            "#btn-snapshot-save", "#btn-upload-video", "#btn-video-add-camera", "#btn-add-as-camera",
            ".btn-del-video", "#btn-delete-report-run", "#btn-clear-report-runs", "#btn-reeval-report-run",
        ):
            self.assertIn(sel, out["selectors"])
        self.assertNotIn("#btn-video-analyze", out["selectors"])


if __name__ == "__main__":
    unittest.main()
