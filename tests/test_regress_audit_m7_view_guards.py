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


if __name__ == "__main__":
    unittest.main()
