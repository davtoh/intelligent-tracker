"""Regression tests for Session 7 Regress-Audit Milestone 7 (RA-07 VIEW-mode unlock leaks)."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"
_NODE = shutil.which("node")


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-"],
        input=script,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip())


def _read_js(name: str) -> str:
    return (JS_DIR / name).read_text(encoding="utf-8")


_VM_SELECTORS_AND_CLASSES = r"""
const vm = require('vm');
const rulesList = { innerHTML: '' };
const rulesCount = { textContent: '' };
const ctx = {
  console, setTimeout, clearTimeout,
  AuthSession: { isAdmin: () => false },
  document: {
    readyState: 'loading', body: null, addEventListener() {},
    getElementById: (id) => ({ 'alert-rules-list': rulesList, 'alert-rules-count': rulesCount }[id] || null),
    querySelectorAll: () => [],
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__GUARDS__, ctx);
vm.runInContext(__RULES__, ctx);
vm.runInContext(__ALERTS_ADMIN__, ctx);
ctx.AlertRules.state.rules = [{ id: 7, name: 'Vault Rule', target_severity: 'critical', enabled: true }];
ctx.AlertRules.renderRules();
const actionHtml = ctx.AlertsAdmin.buildActionButtonsHtml({ id: 42, is_read: false });
const sourceHtml = ctx.AlertsAdmin.buildSourceLinkHtml({ id: 42, camera_id: 'cam_1', zone_id: 'vault' });
console.log(JSON.stringify({
  selectors: ctx.AuthViewGuards.getViewLockedSelectors(),
  rulesHtml: rulesList.innerHTML,
  actionHtml,
  sourceHtml,
}));
"""

_VM_WIPE_GUARD = r"""
const vm = require('vm');
let admin = false;
const listeners = {};
const scopeCb = { checked: true, value: 'dvr' };
const wipeBtn = { id: 'btn-admin-execute-wipe', disabled: true, dataset: { rbacViewLocked: '1' }, title: 'locked', addEventListener() {} };
const tokenEl = { id: 'admin-wipe-confirm-token', value: 'WIPE', addEventListener() {} };
const els = {
  'btn-admin-execute-wipe': wipeBtn,
  'admin-wipe-confirm-token': tokenEl,
  'admin-wipe-scopes': { querySelectorAll: () => [scopeCb], addEventListener() {} },
};
const ctx = {
  console, setTimeout, clearTimeout,
  addEventListener: (e, fn) => { listeners[e] = listeners[e] || []; listeners[e].push(fn); },
  AuthSession: { isAdmin: () => admin, getStatus: () => ({ is_admin: admin, role: admin ? 'ADMIN' : 'VIEW' }) },
  document: {
    readyState: 'complete', body: null, addEventListener() {},
    getElementById: (id) => els[id] || null,
    querySelectorAll: (sel) => (sel.includes('#btn-admin-execute-wipe') ? [wipeBtn] : []),
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__GUARDS__, ctx);
vm.runInContext(__MODAL__, ctx);
ctx.AdminConfigModal.updateWipeButtonState();
const lockedByViewAndAttr = wipeBtn.disabled;
delete wipeBtn.dataset.rbacViewLocked;
ctx.AdminConfigModal.updateWipeButtonState();
const lockedByRoleOnly = wipeBtn.disabled;
admin = true;
wipeBtn.dataset.rbacViewLocked = '1';
ctx.AdminConfigModal.updateWipeButtonState();
const lockedByAttrOnly = wipeBtn.disabled;
delete wipeBtn.dataset.rbacViewLocked;
ctx.AdminConfigModal.updateWipeButtonState();
const unlockedAdminWithWipe = wipeBtn.disabled;
tokenEl.value = '';
wipeBtn.dataset.rbacViewLocked = '1';
wipeBtn.disabled = true;
for (const fn of (listeners['auth-session-changed'] || [])) fn({ detail: { is_admin: true, role: 'ADMIN' } });
const lockedAfterLoginNoToken = wipeBtn.disabled;
console.log(JSON.stringify({
  lockedByViewAndAttr, lockedByRoleOnly, lockedByAttrOnly, unlockedAdminWithWipe, lockedAfterLoginNoToken,
}));
"""

_VM_DIAG_RETRY_GUARD = r"""
const vm = require('vm');
let admin = false;
const retryBtn = { id: 'btn-banner-retry', disabled: false, dataset: {}, title: '', textContent: 'Retry' };
const lockedBtn = { id: 'btn-banner-retry', disabled: true, dataset: { rbacViewLocked: '1' }, title: 'locked', textContent: 'Retry' };
let applyCalls = 0;
const banner = { id: 'active-camera-error-banner', style: { display: 'none' }, innerHTML: '', querySelector: () => ({ addEventListener() {} }) };
const ctx = {
  console, setInterval: () => 0,
  AuthSession: { isAdmin: () => admin },
  AuthViewGuards: { applyViewGuards: (isAdmin) => { if (!isAdmin) applyCalls += 1; } },
  showToast() {},
  fetch: async () => ({ ok: false, json: async () => ({ detail: 'offline' }) }),
  document: {
    addEventListener() {}, createElement: () => banner,
    getElementById: (id) => ({ 'video-wrapper': { appendChild() {} }, 'active-camera-error-banner': banner }[id] || null),
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__DIAG__, ctx);
(async () => {
  ctx.CameraDiagnosticsUI.updateLiveBanner({ camera_id: 'cam_1', status: 'error', error_code: 'OFFLINE', last_error: 'no frame' });
  await ctx.CameraDiagnosticsUI.retryCameraConnection('cam_1', retryBtn);
  const viewRoleDisabled = retryBtn.disabled;
  admin = true;
  await ctx.CameraDiagnosticsUI.retryCameraConnection('cam_1', lockedBtn);
  const attrLockedDisabled = lockedBtn.disabled;
  delete lockedBtn.dataset.rbacViewLocked;
  await ctx.CameraDiagnosticsUI.retryCameraConnection('cam_1', lockedBtn);
  const adminUnlockedDisabled = lockedBtn.disabled;
  console.log(JSON.stringify({ applyCalls, viewRoleDisabled, attrLockedDisabled, adminUnlockedDisabled }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


_VM_REVIEW_BULK_GUARD = r"""
const vm = require('vm');
let admin = false;
const bulkBtn = { id: 'btn-review-bulk-dismiss', disabled: true, dataset: {}, style: {} };
const els = { 'btn-review-bulk-dismiss': bulkBtn };
const ctx = {
  console,
  AuthSession: { isAdmin: () => admin },
  document: { getElementById: (id) => els[id] || null },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__REVIEW_CTRL__, ctx);
ctx.ReviewQueueControls.updatePagination({ status: 'pending', total: 12, count: 12, offset: 0, limit: 50 });
const lockedByRoleOnly = bulkBtn.disabled;
admin = true;
bulkBtn.dataset.rbacViewLocked = '1';
ctx.ReviewQueueControls.updatePagination({ status: 'pending', total: 12, count: 12, offset: 0, limit: 50 });
const lockedByAttrOnly = bulkBtn.disabled;
delete bulkBtn.dataset.rbacViewLocked;
ctx.ReviewQueueControls.updatePagination({ status: 'pending', total: 12, count: 12, offset: 0, limit: 50 });
const unlockedAdminPending = bulkBtn.disabled;
ctx.ReviewQueueControls.updatePagination({ status: 'pending', total: 0, count: 0, offset: 0, limit: 50 });
const disabledAdminEmpty = bulkBtn.disabled;
console.log(JSON.stringify({
  lockedByRoleOnly, lockedByAttrOnly, unlockedAdminPending, disabledAdminEmpty,
}));
"""


_VM_M12_POSE_AND_DISCOVERY = r"""
const vm = require('vm');
let admin = false;
const mkBtn = (id, text = '') => ({ id, textContent: text, disabled: false, dataset: {}, _fn: null, addEventListener(e, fn) { if (e === 'click') this._fn = fn; } });
const poseBtn = mkBtn('btn-save-world-pose', 'Save');
const testBtn = mkBtn('btn-test-connection', 'Test');
const scanBtn = mkBtn('btn-scan-devices', 'Scan');
const relBtn = mkBtn('btn-release-cameras', 'Release');
const listEl = { innerHTML: '', querySelectorAll: () => [] };
const srcEl = { value: '0', dataset: {} };
const els = { 'btn-save-world-pose': poseBtn, 'btn-test-connection': testBtn, 'btn-scan-devices': scanBtn, 'btn-release-cameras': relBtn, 'discovered-devices-list': listEl, 'cam-source-input': srcEl };
const ctx = {
  console, setTimeout: () => 0, clearTimeout() {}, showToast() {},
  AuthSession: { isAdmin: () => admin },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  document: { getElementById: (id) => els[id] || null, querySelectorAll: () => [] },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(__WM__, ctx);
vm.runInContext(__DISC__, ctx);
(async () => {
  ctx.WorldTacticalMinimapView.bindPoseEditor(() => 'cam_1');
  await poseBtn._fn(); await ctx.CameraDiscovery.testConnection(); await ctx.CameraDiscovery.scanDevices(); await ctx.CameraDiscovery.releaseCameras();
  const viewLocked = [poseBtn.disabled, testBtn.disabled, scanBtn.disabled, relBtn.disabled];
  admin = true;
  [poseBtn, testBtn, scanBtn, relBtn].forEach((b) => { b.dataset.rbacViewLocked = '1'; });
  await poseBtn._fn(); await ctx.CameraDiscovery.testConnection(); await ctx.CameraDiscovery.scanDevices(); await ctx.CameraDiscovery.releaseCameras();
  const attrLocked = [poseBtn.disabled, testBtn.disabled, scanBtn.disabled, relBtn.disabled];
  [poseBtn, testBtn, scanBtn, relBtn].forEach((b) => { delete b.dataset.rbacViewLocked; });
  await poseBtn._fn(); await ctx.CameraDiscovery.testConnection(); await ctx.CameraDiscovery.scanDevices(); await ctx.CameraDiscovery.releaseCameras();
  const adminUnlocked = [poseBtn.disabled, testBtn.disabled, scanBtn.disabled, relBtn.disabled];
  console.log(JSON.stringify({ viewLocked, attrLocked, adminUnlocked }));
})().catch((e) => { console.error(e); process.exit(1); });
"""

_VM_M12_ENROLL_AND_VIDEO = r"""
const vm = require('vm');
let admin = false;
const winListeners = {};
const form = { _fn: null, reset() {}, addEventListener(e, fn) { if (e === 'submit') this._fn = fn; } };
const submitBtn = { id: 'btn-submit-enrollment', disabled: false, dataset: {}, textContent: 'Enroll' };
const mkVBtn = (cls, locked) => ({ disabled: false, textContent: 'x', dataset: locked ? { rbacViewLocked: '1' } : {}, classList: { contains: (c) => c === cls } });
const convLocked = mkVBtn('btn-transcode-video', true), convOpen = mkVBtn('btn-transcode-video', false);
const swLocked = mkVBtn('btn-switch-h264', true), swOpen = mkVBtn('btn-switch-h264', false);
const canvas = { width: 100, height: 100, style: {}, _ev: {}, addEventListener(e, fn) { this._ev[e] = fn; }, getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }), getContext: () => ({ drawImage() {}, clearRect() {}, strokeRect() {}, fillRect() {} }) };
const els = {
  'modal-universal-enrollment': { style: {}, addEventListener() {} }, 'universal-enrollment-form': form, 'enroll-bbox-canvas': canvas,
  'btn-submit-enrollment': submitBtn, 'enroll-name-input': { value: 'Alice' }, 'enroll-category-select': { value: 'person' },
  'enroll-camera-select': { value: 'cam_1', addEventListener() {} }, 'enroll-locked-anchor-cb': { checked: true },
  'enroll-crop-preview-box': { style: {} }, 'enroll-crop-preview-img': { src: '' }, 'enroll-crop-meta': { textContent: '' },
};
let enrollCalls = 0;
const ctx = {
  console, setTimeout, clearTimeout, showToast() {}, CustomEvent: function (t, o) { this.type = t; this.detail = o?.detail; },
  CSS: { escape: (s) => s }, AuthSession: { isAdmin: () => admin },
  addEventListener: (e, fn) => { winListeners[e] = winListeners[e] || []; winListeners[e].push(fn); },
  Image: function () { this.naturalWidth = 100; this.naturalHeight = 100; setTimeout(() => this.onload?.(), 0); },
  fetch: async (url) => { if (url === '/api/enroll') enrollCalls += 1; return { ok: true, json: async () => (url.includes('check-collision') ? { has_collision: false } : { entity_id: 1 }) }; },
  document: {
    addEventListener() {}, getElementById: (id) => els[id] || null,
    createElement: () => ({ width: 0, height: 0, getContext: () => ({ drawImage() {} }), toDataURL: () => 'data:image/jpeg;base64,AA==' }),
    querySelectorAll: (sel) => (sel.includes('btn-transcode-video') ? [convLocked, convOpen] : (sel.includes('btn-switch-h264') ? [swLocked, swOpen] : [])),
  },
};
ctx.window = ctx; ctx.globalThis = ctx; vm.createContext(ctx); vm.runInContext(__ENROLL__, ctx); vm.runInContext(__VLIB__, ctx);
(async () => {
  ctx.UniversalEnrollment.init();
  const submitWithBox = async () => { ctx.UniversalEnrollment.loadFreezeImage('data:image/jpeg;base64,AA==', canvas, null); await new Promise((r) => setTimeout(r, 15)); canvas._ev.mousedown({ clientX: 5, clientY: 5 }); canvas._ev.mouseup({ clientX: 60, clientY: 60 }); await form._fn({ preventDefault() {} }); };
  await submitWithBox(); const enrollView = submitBtn.disabled;
  for (const fn of (winListeners['video-job-event'] || [])) fn({ detail: { type: 'job-finished', data: { job_type: 'transcode', filename: 'a.mp4', status: 'failed', error: 'boom' } } });
  const vidView = { convLocked: convLocked.disabled, convOpen: convOpen.disabled, swLocked: swLocked.disabled, swOpen: swOpen.disabled };
  admin = true; submitBtn.dataset.rbacViewLocked = '1'; await submitWithBox(); const enrollAttr = submitBtn.disabled;
  delete submitBtn.dataset.rbacViewLocked; await submitWithBox();
  console.log(JSON.stringify({ enrollCalls, enrollView, enrollAttr, enrollAdmin: submitBtn.disabled, vidView }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(_NODE, "node binary required for frontend VM tests")
class TestRegressAuditM7ViewGuards(unittest.TestCase):
    """Verify RA-07 VIEW-mode selector coverage and JS unlock-leak guards."""

    def test_view_locked_selectors_include_retry_and_mutating_alert_controls(self) -> None:
        script = (
            _VM_SELECTORS_AND_CLASSES
            .replace("__GUARDS__", json.dumps(_read_js("auth_view_guards.js")))
            .replace("__RULES__", json.dumps(_read_js("alert_rules.js")))
            .replace("__ALERTS_ADMIN__", json.dumps(_read_js("alerts_admin.js")))
        )
        out = _run_node(script)
        sels = set(out["selectors"])
        for required in (
            "#btn-banner-retry", "#btn-alerts-ack-selected", "#btn-alerts-delete-selected",
            "#btn-alerts-mark-all-read", "#btn-alerts-bulk-clear", "#btn-alert-policy-save-all",
            "#btn-alerts-save-policy", "#btn-alert-rule-add", ".btn-alert-ack",
            ".btn-alert-delete", ".btn-alert-rule-toggle", ".btn-alert-rule-delete",
        ):
            self.assertIn(required, sels)
        for readonly in ("#btn-alerts-config", "#btn-alerts-export", "#btn-alert-config-close", ".btn-alert-live", ".btn-alert-studio"):
            self.assertNotIn(readonly, sels)
        self.assertIn("btn-alert-rule-toggle", out["rulesHtml"])
        self.assertIn("btn-alert-rule-delete", out["rulesHtml"])
        self.assertIn("btn-alert-ack", out["actionHtml"])
        self.assertIn("btn-alert-delete", out["actionHtml"])
        self.assertIn("btn-alert-live", out["sourceHtml"])

    def test_admin_wipe_button_preserves_view_lock_and_token_gate(self) -> None:
        script = (
            _VM_WIPE_GUARD
            .replace("__GUARDS__", json.dumps(_read_js("auth_view_guards.js")))
            .replace("__MODAL__", json.dumps(_read_js("admin_config_modal.js")))
        )
        out = _run_node(script)
        self.assertTrue(out["lockedByViewAndAttr"])
        self.assertTrue(out["lockedByRoleOnly"])
        self.assertTrue(out["lockedByAttrOnly"])
        self.assertFalse(out["unlockedAdminWithWipe"])
        self.assertTrue(out["lockedAfterLoginNoToken"])

    def test_retry_camera_connection_finally_preserves_view_lock(self) -> None:
        script = _VM_DIAG_RETRY_GUARD.replace("__DIAG__", json.dumps(_read_js("camera_diagnostics_ui.js")))
        out = _run_node(script)
        self.assertEqual(out["applyCalls"], 1)
        self.assertTrue(out["viewRoleDisabled"])
        self.assertTrue(out["attrLockedDisabled"])
        self.assertFalse(out["adminUnlockedDisabled"])

    def test_review_bulk_dismiss_update_pagination_preserves_view_lock(self) -> None:
        script = _VM_REVIEW_BULK_GUARD.replace(
            "__REVIEW_CTRL__", json.dumps(_read_js("review_queue_controls.js"))
        )
        out = _run_node(script)
        self.assertTrue(out["lockedByRoleOnly"])
        self.assertTrue(out["lockedByAttrOnly"])
        self.assertFalse(out["unlockedAdminPending"])
        self.assertTrue(out["disabledAdminEmpty"])

    def test_m12_world_pose_and_camera_discovery_preserve_view_lock(self) -> None:
        script = (
            _VM_M12_POSE_AND_DISCOVERY
            .replace("__WM__", json.dumps(_read_js("world_minimap.js")))
            .replace("__DISC__", json.dumps(_read_js("camera_discovery.js")))
        )
        out = _run_node(script)
        self.assertEqual(out["viewLocked"], [True, True, True, True])
        self.assertEqual(out["attrLocked"], [True, True, True, True])
        self.assertEqual(out["adminUnlocked"], [False, False, False, False])

    def test_m12_enrollment_and_video_library_preserve_view_lock(self) -> None:
        script = (
            _VM_M12_ENROLL_AND_VIDEO
            .replace("__ENROLL__", json.dumps(_read_js("universal_enrollment.js")))
            .replace("__VLIB__", json.dumps(_read_js("video_library.js")))
        )
        out = _run_node(script)
        self.assertEqual(out["enrollCalls"], 3)
        self.assertTrue(out["enrollView"])
        self.assertTrue(out["enrollAttr"])
        self.assertFalse(out["enrollAdmin"])
        self.assertTrue(out["vidView"]["convLocked"])
        self.assertFalse(out["vidView"]["convOpen"])
        self.assertTrue(out["vidView"]["swLocked"])
        self.assertFalse(out["vidView"]["swOpen"])


if __name__ == "__main__":
    unittest.main()
