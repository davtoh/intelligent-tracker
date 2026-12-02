"""Step 5 Milestone 3: Frontend DVR MSE Player, Live Scrubber, RBAC & Admin Modal tests."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
from dashboard.services.auth_service import hash_password
from dashboard.services.dvr_service import DvrService

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "dashboard" / "static"

_VM_MSE_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const m3u8 = '#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.0,\nseg_000001.m4s\n#EXTINF:2.0,\nseg_000002.m4s\n#EXT-X-ENDLIST\n';
const appended = [];
class FakeMS {
  static isTypeSupported(m) { return m.includes('avc1'); }
  constructor() { this.cbs = {}; }
  addEventListener(ev, fn) { this.cbs[ev] = fn; if (ev === 'sourceopen') setTimeout(() => fn(), 0); }
  addSourceBuffer() {
    return {
      updating: false, mode: 'segments', cbs: {},
      addEventListener(ev, fn) { this.cbs[ev] = fn; },
      appendBuffer(buf) { appended.push(buf.byteLength); if (this.cbs.updateend) this.cbs.updateend(); },
    };
  }
}
const sandbox = {
  window: {}, MediaSource: FakeMS,
  URL: { createObjectURL: () => 'blob:dvr', revokeObjectURL: () => {} },
  setTimeout, clearTimeout,
  fetch: async (url) => ({
    ok: true, status: 200, text: async () => m3u8,
    arrayBuffer: async () => new ArrayBuffer(url.includes('init') ? 16 : 32),
  }),
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync('dashboard/static/js/dvr_mse_player.js', 'utf8'), sandbox);
const parsed = sandbox.DvrMsePlayer.parseM3u8(m3u8, '/api/dvr/d1/hls/index.m3u8');
const videoEl = { src: '', currentTime: 0, duration: 4, canPlayType: () => 'maybe', load: () => {} };
const player = sandbox.DvrMsePlayer.create(videoEl, { pollIntervalMs: 5000 });
const res = player.attach('/api/dvr/d1/hls/index.m3u8');
setTimeout(() => {
  const seekVal = player.seekTo(2.5), liveVal = player.jumpToLive();
  player.detach();
  sandbox.MediaSource = undefined;
  const fbPlayer = sandbox.DvrMsePlayer.create(videoEl);
  const fbRes = fbPlayer.attach('/api/dvr/d1/hls/index.m3u8');
  fbPlayer.detach();
  process.stdout.write(JSON.stringify({
    initUri: parsed.initUri, segCount: parsed.segments.length,
    mode: res.mode, appended, seekVal, liveVal, fbMode: fbRes.mode,
  }));
}, 30);
"""

_VM_SCRUBBER_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const makeEl = (id) => ({
  id, hidden: true, value: '100', textContent: '', className: '',
  classList: { toggle() {}, add() {}, remove() {} }, addEventListener() {}, pause() {}, play: async () => {},
});
const els = {};
['live-dvr-scrubber-bar', 'live-dvr-slider', 'live-dvr-time-label', 'live-dvr-mode-badge',
 'btn-live-dvr-jump-live', 'live-stream-img', 'live-dvr-video'].forEach((id) => { els[id] = makeEl(id); });
const fetches = [], attachedUrls = [];
const sandbox = {
  window: {},
  document: { readyState: 'complete', getElementById: (id) => els[id] || null, addEventListener() {} },
  setTimeout: (fn) => { fn(); return 1; }, clearTimeout: () => {},
  fetch: async (url, init) => {
    fetches.push({ url, body: JSON.parse(init.body) });
    return { ok: true, json: async () => ({ offset_sec: 15, duration_s: 60 }) };
  },
  DvrMsePlayer: {
    create: () => {
      let att = false, u = '';
      return {
        attach(url) { att = true; u = url; attachedUrls.push(url); return { ok: true, mode: 'mse' }; },
        detach() { att = false; }, seekTo() {}, getState: () => ({ attached: att, playlistUrl: u }),
      };
    },
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync('dashboard/static/js/live_dvr_scrubber.js', 'utf8'), sandbox);
sandbox.LiveDvrScrubber.onTelemetry({ camera_id: 'cam_vid', is_seekable: true, media_duration_s: 60, media_offset_sec: 5 });
sandbox.LiveDvrScrubber.handleSliderInput(25);
const seekMode = sandbox.LiveDvrScrubber.getState().mode;
sandbox.LiveDvrScrubber.onTelemetry({
  camera_id: 'cam_live', is_seekable: false,
  dvr: { active: true, dvr_id: 'd9', playlist_url: '/api/dvr/d9/hls/index.m3u8', window_start_sec: 0, window_end_sec: 20 },
});
sandbox.LiveDvrScrubber.handleSliderInput(50);
const pastHiddenImg = els['live-stream-img'].hidden, pastHiddenVid = els['live-dvr-video'].hidden;
sandbox.LiveDvrScrubber.jumpToLive();
const liveHiddenImg = els['live-stream-img'].hidden, liveHiddenVid = els['live-dvr-video'].hidden;
setTimeout(() => {
  process.stdout.write(JSON.stringify({
    seekMode, fetches, attachedUrls, pastHiddenImg, pastHiddenVid, liveHiddenImg, liveHiddenVid,
  }));
}, 10);
"""

_VM_BRIDGE_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
let attached = null;
const sandbox = {
  window: {}, document: { readyState: 'complete', addEventListener() {} },
  VideoLibrary: { renderVideoFileCard: (f) => `<div class="video-file-card"><div class="video-file-meta">${f.filename}</div></div>` },
  DvrMsePlayer: {
    create: () => ({
      attach(url) { attached = url; return { ok: true, mode: 'mse' }; },
      detach() { attached = null; }, getState: () => ({ attached: Boolean(attached), playlistUrl: attached || '' }),
    }),
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync('dashboard/static/js/dvr_library_bridge.js', 'utf8'), sandbox);
const cardHtml = sandbox.VideoLibrary.renderVideoFileCard({ filename: 'cam1.mp4', is_recording: true, dvr_id: 'd1' });
const dvrHandled = sandbox.DvrLibraryBridge.loadSource({}, '/api/dvr/d1/hls/index.m3u8', 'cam1.mp4', { isRecording: true });
const mp4Handled = sandbox.DvrLibraryBridge.loadSource({}, '/videos/clip.mp4', 'clip.mp4', {});
process.stdout.write(JSON.stringify({ hasBadge: cardHtml.includes('● REC / DVR'), dvrHandled, mp4Handled, attached }));
"""

_VM_AUTH_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const badge = { textContent: '', className: '' };
const enrollBtn = { disabled: false, title: 'Enroll', dataset: {}, classList: { add() {}, remove() {} } };
const captured = [];
const sandbox = {
  window: {}, location: { origin: 'http://test.local' },
  CustomEvent: class CustomEvent { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
  dispatchEvent() {},
  document: {
    readyState: 'loading', cookie: 'it_csrf=tok123', body: { dataset: {} }, addEventListener() {},
    getElementById: (id) => (id === 'admin-role-badge' ? badge : null),
    querySelector: (sel) => (sel === '#btn-open-enrollment' ? enrollBtn : null),
  },
  fetch: async (url, init) => {
    captured.push({ url, init: init || {} });
    if (url === '/api/auth/status') return { ok: true, json: async () => ({ role: 'VIEW', auth_mode: 'enforce', authenticated: false }) };
    return { ok: true, json: async () => ({ status: 'ok' }) };
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync('dashboard/static/js/auth_session.js', 'utf8'), sandbox);
(async () => {
  await sandbox.AuthSession.init();
  await sandbox.fetch('/api/cameras/c1/seek', { method: 'POST', body: '{}' });
  process.stdout.write(JSON.stringify({
    viewDisabled: enrollBtn.disabled, viewBadge: badge.textContent,
    csrfSent: captured[captured.length - 1].init.headers['X-CSRF-Token'],
  }));
})();
"""

_VM_MODAL_SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const els = {};
const mk = (id, extra = {}) => (els[id] = { id, value: '', checked: false, disabled: false, hidden: true, textContent: '', style: {}, addEventListener() {}, querySelectorAll: () => [], ...extra });
const scopeCb = { checked: false, value: 'dvr' };
mk('modal-admin-config'); mk('admin-wipe-scopes', { querySelectorAll: () => [scopeCb] });
mk('admin-wipe-confirm-token'); mk('btn-admin-execute-wipe', { disabled: true });
mk('admin-modal-feedback'); mk('admin-wipe-result');
mk('admin-profile-select', { value: 'retail' }); mk('admin-dvr-enabled', { checked: true });
mk('admin-dvr-max-mb', { value: '1024' }); mk('admin-dvr-segment-sec', { value: '2' }); mk('admin-dvr-cleanup-days', { value: '14' });
const calls = [];
const sandbox = {
  window: {}, document: { readyState: 'complete', addEventListener() {}, getElementById: (id) => els[id] || null, querySelectorAll: () => [] },
  fetch: async (url, init) => {
    calls.push({ url, method: (init && init.method) || 'GET', body: init && init.body ? JSON.parse(init.body) : null });
    return { ok: true, json: async () => ({ status: 'ok', removed: ['dvr'], propagated_dvr_sessions: 1 }) };
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync('dashboard/static/js/admin_config_modal.js', 'utf8'), sandbox);
sandbox.AdminConfigModal.updateWipeButtonState();
const disabledBefore = els['btn-admin-execute-wipe'].disabled;
scopeCb.checked = true; els['admin-wipe-confirm-token'].value = 'WIPE';
sandbox.AdminConfigModal.updateWipeButtonState();
const disabledAfter = els['btn-admin-execute-wipe'].disabled;
(async () => {
  await sandbox.AdminConfigModal.saveConfig();
  await sandbox.AdminConfigModal.executeWipe();
  process.stdout.write(JSON.stringify({ disabledBefore, disabledAfter, calls }));
})();
"""


def _run_node(script: str) -> dict:
    proc = subprocess.run(["node", "-e", script], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout.strip())


class TestStep5LineBudgetsAndSurface(unittest.TestCase):
    """Verify strict HTML/JS/CSS line budgets across all Step 5 M3 modules."""

    def test_line_budgets_all_touched_modules(self) -> None:
        caps = {
            STATIC_DIR / "index.html": 179,
            STATIC_DIR / "partials" / "tabs" / "live.html": 219,
            STATIC_DIR / "partials" / "modals" / "admin_modals.html": 239,
            STATIC_DIR / "video_scrubber.js": 339,
            STATIC_DIR / "js" / "video_library.js": 471,
            STATIC_DIR / "js" / "dvr_mse_player.js": 349,
            STATIC_DIR / "js" / "live_dvr_scrubber.js": 349,
            STATIC_DIR / "js" / "dvr_library_bridge.js": 349,
            STATIC_DIR / "js" / "auth_session.js": 349,
            STATIC_DIR / "js" / "admin_config_modal.js": 349,
            STATIC_DIR / "css" / "live_dvr.css": 180,
            STATIC_DIR / "css" / "admin_modal.css": 180,
        }
        for path, limit in caps.items():
            self.assertTrue(path.exists(), f"Missing {path}")
            lines = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(lines, limit, f"{path.name}: {lines}L exceeds {limit}L")


@unittest.skipUnless(shutil.which("node"), "Node.js is required for JS VM verification")
class TestStep5FrontendVmContracts(unittest.TestCase):
    """Node VM contract tests for DVR MSE player, Live scrubber, Library bridge, Auth & Admin Modal."""

    def test_dvr_mse_player_parses_m3u8_appends_and_falls_back(self) -> None:
        out = _run_node(_VM_MSE_SCRIPT)
        self.assertEqual(out["initUri"], "/api/dvr/d1/hls/init.mp4")
        self.assertEqual(out["segCount"], 2)
        self.assertEqual(out["mode"], "mse")
        self.assertEqual(out["appended"], [16, 32, 32])
        self.assertEqual(out["seekVal"], 2.5)
        self.assertAlmostEqual(out["liveVal"], 3.5, places=1)
        self.assertEqual(out["fbMode"], "native_hls")

    def test_live_dvr_scrubber_video_seek_and_dvr_timeshift(self) -> None:
        out = _run_node(_VM_SCRUBBER_SCRIPT)
        self.assertEqual(out["seekMode"], "video_seek")
        self.assertEqual(out["fetches"][0]["url"], "/api/cameras/cam_vid/seek")
        self.assertEqual(out["fetches"][0]["body"]["offset_sec"], 15)
        self.assertEqual(out["attachedUrls"], ["/api/dvr/d9/hls/index.m3u8"])
        self.assertTrue(out["pastHiddenImg"])
        self.assertFalse(out["pastHiddenVid"])
        self.assertFalse(out["liveHiddenImg"])
        self.assertTrue(out["liveHiddenVid"])

    def test_dvr_library_bridge_cards_and_scrubber_delegation(self) -> None:
        out = _run_node(_VM_BRIDGE_SCRIPT)
        self.assertTrue(out["hasBadge"])
        self.assertTrue(out["dvrHandled"])
        self.assertFalse(out["mp4Handled"])
        self.assertIsNone(out["attached"])

    def test_auth_session_csrf_injection_and_view_role_affordances(self) -> None:
        out = _run_node(_VM_AUTH_SCRIPT)
        self.assertTrue(out["viewDisabled"])
        self.assertEqual(out["viewBadge"], "VIEW")
        self.assertEqual(out["csrfSent"], "tok123")

    def test_admin_config_modal_wipe_guard_and_save(self) -> None:
        out = _run_node(_VM_MODAL_SCRIPT)
        self.assertTrue(out["disabledBefore"])
        self.assertFalse(out["disabledAfter"])
        self.assertEqual(out["calls"][0]["url"], "/api/admin/config")
        self.assertEqual(out["calls"][0]["body"]["dvr"]["max_storage_mb"], 1024)
        self.assertEqual(out["calls"][1]["url"], "/api/admin/wipe")
        self.assertEqual(out["calls"][1]["body"]["scopes"], ["dvr"])


class TestStep5EndToEndIntegration(unittest.TestCase):
    """End-to-end FastAPI integration tests for Step 5 UI rendering, assets, DVR & RBAC."""

    def test_index_renders_dvr_admin_ui_and_assets_200(self) -> None:
        from dashboard.app import app

        client = TestClient(app)
        html = client.get("/").text
        for marker in ("modal-admin-config", "btn-admin-config", "drawer-btn-admin", "live-dvr-video", "live-dvr-scrubber-bar", "dvr_mse_player.js", "auth_session.js"):
            self.assertIn(marker, html)
        for asset in (
            "/static/js/dvr_mse_player.js", "/static/js/live_dvr_scrubber.js", "/static/js/dvr_library_bridge.js",
            "/static/js/auth_session.js", "/static/js/admin_config_modal.js", "/static/css/live_dvr.css", "/static/css/admin_modal.css",
        ):
            self.assertEqual(client.get(asset).status_code, 200, asset)

    def test_rbac_login_and_admin_dvr_config_round_trip(self) -> None:
        from dashboard.app import app

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_svc = AdminConfigService(settings_path=Path(tmp.name) / "app_settings.yaml", dvr_service=DvrService())
        set_admin_config_service(cfg_svc)
        self.addCleanup(set_admin_config_service, None)
        env = {
            "IT_AUTH_MODE": "enforce",
            "TRACKER_ADMIN_PASSWORD_HASH": hash_password("test-admin-secret", iterations=15_000),
            "TRACKER_SESSION_SECRET": "step5-e2e-session-secret",
        }
        with patch.dict(os.environ, env, clear=False):
            client = TestClient(app)
            self.assertEqual(client.get("/api/auth/status").json()["role"], "VIEW")
            login = client.post("/api/auth/login", json={"password": "test-admin-secret"})
            self.assertEqual(login.status_code, 200)
            csrf = login.json()["csrf_token"]
            put_resp = client.put("/api/admin/config", json={"dvr": {"max_storage_mb": 256}}, headers={"X-CSRF-Token": csrf})
            self.assertEqual(put_resp.status_code, 200)
            self.assertEqual(put_resp.json()["dvr"]["max_storage_mb"], 256.0)


if __name__ == "__main__":
    unittest.main()
