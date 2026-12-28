"""Session 8 Milestone 2: Admin Wipe UI in-flight locking & per-scope result tests."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "dashboard" / "static"


def _read_static(rel: str) -> str:
    return (STATIC_DIR / rel).read_text(encoding="utf-8")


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
        raise AssertionError(f"Node VM failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout.strip())


_VM_HARNESS = r"""
const vm = require('vm');
function makeNode(tag) {
  return {
    tagName: String(tag || 'div').toUpperCase(),
    className: '', textContent: '', innerHTML: '', hidden: false, disabled: false,
    value: '', checked: false, dataset: {}, attrs: {}, style: {}, children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener() {},
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...items) { this.children = items; },
    querySelectorAll() { return []; },
  };
}
function collectText(node) {
  let out = node.textContent ? [node.textContent] : [];
  for (const ch of (node.children || [])) out = out.concat(collectText(ch));
  return out;
}
function findByClass(node, cls) {
  let hits = [];
  if (String(node.className || '').split(/\s+/).includes(cls)) hits.push(node);
  for (const ch of (node.children || [])) hits = hits.concat(findByClass(ch, cls));
  return hits;
}
function createEnv(fetchImpl) {
  let admin = true;
  const cbDvr = Object.assign(makeNode('input'), { value: 'dvr', checked: true });
  const cbDb = Object.assign(makeNode('input'), { value: 'db', checked: true });
  const btn = Object.assign(makeNode('button'), { id: 'btn-admin-execute-wipe', textContent: 'Execute Scoped Wipe', disabled: false });
  const token = Object.assign(makeNode('input'), { id: 'admin-wipe-confirm-token', value: 'WIPE' });
  const scopesBox = Object.assign(makeNode('div'), { id: 'admin-wipe-scopes', querySelectorAll: () => [cbDvr, cbDb] });
  const resBox = Object.assign(makeNode('div'), { id: 'admin-wipe-result', hidden: true });
  const fbBox = Object.assign(makeNode('div'), { id: 'admin-modal-feedback', hidden: false, textContent: 'stale banner' });
  const els = {
    'modal-admin-config': makeNode('div'),
    'btn-admin-execute-wipe': btn,
    'admin-wipe-confirm-token': token,
    'admin-wipe-scopes': scopesBox,
    'admin-wipe-result': resBox,
    'admin-modal-feedback': fbBox,
  };
  const listeners = {};
  const ctx = {
    console, setTimeout, clearTimeout, listeners, addEventListener: (ev, fn) => { listeners[ev] = fn; },
    AuthSession: { isAdmin: () => admin, refresh: async () => ({ is_admin: admin, role: admin ? 'ADMIN' : 'VIEW' }), getStatus: () => ({ is_admin: admin, role: admin ? 'ADMIN' : 'VIEW' }) },
    document: {
      readyState: 'complete', addEventListener() {}, createElement: makeNode,
      getElementById: (id) => els[id] || null, querySelectorAll: () => [],
    },
    fetch: fetchImpl,
    setAdmin(v) { admin = v; },
    els, cbDvr, cbDb,
  };
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(__WIPE_JS__, ctx);
  vm.runInContext(__MODAL_JS__, ctx);
  return ctx;
}
"""

_VM_INFLIGHT_AND_OK = _VM_HARNESS + r"""
(async () => {
  let resolveFetch;
  let fetchCalls = 0;
  const ctx = createEnv(() => {
    fetchCalls += 1;
    return new Promise((r) => { resolveFetch = r; });
  });
  const btn = ctx.els['btn-admin-execute-wipe'];
  const tok = ctx.els['admin-wipe-confirm-token'];
  const res = ctx.els['admin-wipe-result'];
  const fb = ctx.els['admin-modal-feedback'];

  const p1 = ctx.AdminConfigModal.executeWipe();
  const p2 = ctx.AdminConfigModal.executeWipe();
  const secondReturned = await p2;
  ctx.AdminConfigModal.updateWipeButtonState();
  const during = {
    fetchCalls, secondReturned,
    btnDisabled: btn.disabled, ariaBusy: btn.attrs['aria-busy'], btnText: btn.textContent,
    tokDisabled: tok.disabled, cbDvrDisabled: ctx.cbDvr.disabled, cbDbDisabled: ctx.cbDb.disabled,
    resHidden: res.hidden, resClass: res.className, resTexts: collectText(res),
    fbHidden: fb.hidden, fbText: fb.textContent,
  };

  resolveFetch({
    ok: true, status: 200,
    json: async () => ({
      status: 'ok', scopes: ['dvr', 'db'], removed: ['dvr', 'db'], errors: [],
      results: [
        { scope: 'dvr', status: 'ok', removed_count: 3, errors: [] },
        { scope: 'db', status: 'ok', removed_count: 14, errors: [] },
      ],
    }),
  });
  const data = await p1;
  const rows = findByClass(res, 'admin-wipe-scope-row').map((r) => collectText(r));
  console.log(JSON.stringify({
    during,
    after: {
      status: data && data.status,
      ariaBusy: btn.attrs['aria-busy'] || null,
      btnText: btn.textContent,
      btnDisabled: btn.disabled,
      tokDisabled: tok.disabled,
      tokVal: tok.value,
      cbDvrDisabled: ctx.cbDvr.disabled,
      cbDbDisabled: ctx.cbDb.disabled,
      resClass: res.className,
      rows,
      fbHidden: fb.hidden,
      fbText: fb.textContent,
    },
  }));
})().catch((e) => { console.error(e); process.exit(1); });
"""

_VM_PARTIAL_AND_ERRORS = _VM_HARNESS + r"""
(async () => {
  let nextResp;
  const ctx = createEnv(async () => {
    if (nextResp.reject) throw new Error(nextResp.reject);
    return nextResp;
  });
  const btn = ctx.els['btn-admin-execute-wipe'];
  const tok = ctx.els['admin-wipe-confirm-token'];
  const res = ctx.els['admin-wipe-result'];
  const fb = ctx.els['admin-modal-feedback'];

  nextResp = {
    ok: true, status: 200,
    json: async () => ({
      status: 'partial', scopes: ['dvr', 'db'], removed: ['db'],
      errors: ['C:\\tmp\\locked.mp4: WinError 32'],
      results: [
        { scope: 'dvr', status: 'partial', removed_count: 1, errors: ['C:\\tmp\\locked.mp4: WinError 32'] },
        { scope: 'db', status: 'ok', removed_count: 7, errors: [] },
      ],
    }),
  };
  await ctx.AdminWipeUI.executeWipe();
  const partial = {
    resClass: res.className,
    badges: findByClass(res, 'admin-wipe-badge').map((b) => b.textContent),
    errors: findByClass(res, 'admin-wipe-scope-error-item').map((e) => e.textContent),
    fbHidden: fb.hidden, fbText: fb.textContent,
  };

  tok.value = 'WIPE';
  nextResp = { ok: false, status: 409, json: async () => ({ detail: 'Active DVR session running' }) };
  const httpRet = await ctx.AdminWipeUI.executeWipe();
  const httpErr = {
    httpRet, resClass: res.className, texts: collectText(res),
    tokVal: tok.value, tokDisabled: tok.disabled, btnDisabled: btn.disabled,
    fbHidden: fb.hidden, fbText: fb.textContent,
  };

  nextResp = { reject: 'socket hang up' };
  const netRet = await ctx.AdminWipeUI.executeWipe();
  const netErr = {
    netRet, resClass: res.className, texts: collectText(res),
    tokDisabled: tok.disabled, btnDisabled: btn.disabled,
  };

  tok.value = 'WIPE';
  ctx.setAdmin(false);
  nextResp = { ok: true, status: 200, json: async () => ({ status: 'ok', scopes: ['db'], removed: ['db'], errors: [], results: [] }) };
  await ctx.AdminWipeUI.executeWipe();
  const rbacAfter = { btnDisabled: btn.disabled };

  console.log(JSON.stringify({ partial, httpErr, netErr, rbacAfter }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


_VM_GUARDS_AND_CLEAR = _VM_HARNESS + r"""
(async () => {
  let fetchCalls = 0;
  const ctx = createEnv(async () => { fetchCalls += 1; return { ok: true, status: 200, json: async () => ({}) }; });
  const res = ctx.els['admin-wipe-result'], tok = ctx.els['admin-wipe-confirm-token'];
  ctx.cbDvr.checked = false; ctx.cbDb.checked = false;
  const noScope = { ret: await ctx.AdminWipeUI.executeWipe(), fetchCalls, hidden: res.hidden, texts: collectText(res) };
  ctx.cbDvr.checked = true; tok.value = '';
  const noTok = { ret: await ctx.AdminWipeUI.executeWipe(), fetchCalls, hidden: res.hidden, texts: collectText(res) };
  ctx.AdminConfigModal.openModal();
  const afterOpen = { hidden: res.hidden, text: res.textContent, kids: res.children.length };
  ctx.AdminWipeUI.renderError('stale view err');
  ctx.setAdmin(false);
  ctx.listeners['auth-session-changed']({ detail: { is_admin: false } });
  const afterStepDown = { hidden: res.hidden, text: res.textContent, kids: res.children.length };
  console.log(JSON.stringify({ noScope, noTok, afterOpen, afterStepDown }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _inject_sources(template: str) -> str:
    return (
        template
        .replace("__WIPE_JS__", json.dumps(_read_static("js/admin_wipe_ui.js")))
        .replace("__MODAL_JS__", json.dumps(_read_static("js/admin_config_modal.js")))
    )


@unittest.skipUnless(shutil.which("node"), "Node.js required for wipe UI VM tests")
class TestSession8WipeUiContracts(unittest.TestCase):
    """Node VM tests for OBS-167 in-flight locking, single status panel & per-scope UX."""

    def test_inflight_lock_progress_and_single_status_panel(self) -> None:
        out = _run_node(_inject_sources(_VM_INFLIGHT_AND_OK))
        d = out["during"]
        self.assertEqual(d["fetchCalls"], 1)
        self.assertIsNone(d["secondReturned"])
        self.assertTrue(d["btnDisabled"])
        self.assertEqual(d["ariaBusy"], "true")
        self.assertIn("Wiping 2", d["btnText"])
        self.assertTrue(d["tokDisabled"])
        self.assertTrue(d["cbDvrDisabled"])
        self.assertTrue(d["cbDbDisabled"])
        self.assertFalse(d["resHidden"])
        self.assertIn("is-running", d["resClass"])
        self.assertIn("RUNNING", d["resTexts"])
        self.assertTrue(d["fbHidden"])
        self.assertEqual(d["fbText"], "")
        a = out["after"]
        self.assertEqual(a["status"], "ok")
        self.assertIsNone(a["ariaBusy"])
        self.assertEqual(a["btnText"], "Execute Scoped Wipe")
        self.assertTrue(a["btnDisabled"])
        self.assertFalse(a["tokDisabled"])
        self.assertEqual(a["tokVal"], "")
        self.assertFalse(a["cbDvrDisabled"])
        self.assertFalse(a["cbDbDisabled"])
        self.assertEqual(a["resClass"], "admin-wipe-result is-ok")
        self.assertEqual(len(a["rows"]), 2)
        self.assertIn("DVR Ring Buffers", a["rows"][0])
        self.assertIn("3 removed", a["rows"][0])
        self.assertIn("SQLite Database", a["rows"][1])
        self.assertIn("14 removed", a["rows"][1])
        self.assertTrue(a["fbHidden"])
        self.assertEqual(a["fbText"], "")

    def test_partial_http_error_network_error_and_rbac_restore(self) -> None:
        out = _run_node(_inject_sources(_VM_PARTIAL_AND_ERRORS))
        p = out["partial"]
        self.assertEqual(p["resClass"], "admin-wipe-result is-partial")
        self.assertIn("PARTIAL", p["badges"])
        self.assertIn("OK", p["badges"])
        self.assertIn("C:\\tmp\\locked.mp4: WinError 32", p["errors"])
        self.assertTrue(p["fbHidden"])
        h = out["httpErr"]
        self.assertIsNone(h["httpRet"])
        self.assertEqual(h["resClass"], "admin-wipe-result is-error")
        self.assertIn("Active DVR session running", h["texts"])
        self.assertEqual(h["tokVal"], "WIPE")
        self.assertFalse(h["tokDisabled"])
        self.assertFalse(h["btnDisabled"])
        self.assertTrue(h["fbHidden"])
        n = out["netErr"]
        self.assertIsNone(n["netRet"])
        self.assertEqual(n["resClass"], "admin-wipe-result is-error")
        self.assertIn("socket hang up", n["texts"])
        self.assertFalse(n["tokDisabled"])
        self.assertTrue(out["rbacAfter"]["btnDisabled"])

    def test_programmatic_guards_and_stale_result_clear(self) -> None:
        out = _run_node(_inject_sources(_VM_GUARDS_AND_CLEAR))
        for key, needle in (("noScope", "at least one wipe scope"), ("noTok", "WIPE")):
            self.assertIsNone(out[key]["ret"])
            self.assertEqual(out[key]["fetchCalls"], 0)
            self.assertFalse(out[key]["hidden"])
            self.assertTrue(any(needle in t for t in out[key]["texts"]))
        for key in ("afterOpen", "afterStepDown"):
            self.assertTrue(out[key]["hidden"])
            self.assertEqual(out[key]["text"], "")
            self.assertEqual(out[key]["kids"], 0)


class TestSession8WipeUiAssetsAndBudgets(unittest.TestCase):
    """Asset wiring, line budgets, and CSS invariants for Milestone 2."""

    def test_line_budgets_and_css_guards(self) -> None:
        caps = {
            STATIC_DIR / "js" / "admin_wipe_ui.js": 349,
            STATIC_DIR / "js" / "admin_config_modal.js": 349,
            STATIC_DIR / "css" / "admin_wipe.css": 180,
            STATIC_DIR / "css" / "admin_modal.css": 180,
            STATIC_DIR / "partials" / "modals" / "admin_modals.html": 239,
            STATIC_DIR / "index.html": 179,
        }
        for path, limit in caps.items():
            lines = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(lines, limit, f"{path.name}: {lines}L > {limit}L")
        wipe_css = _read_static("css/admin_wipe.css")
        self.assertNotIn("!important", wipe_css)
        self.assertIn(".admin-wipe-result[hidden]", wipe_css)

    def test_index_wires_wipe_assets_and_status_region(self) -> None:
        from dashboard.app import app

        client = TestClient(app)
        html = client.get("/").text
        self.assertIn("/static/css/admin_wipe.css", html)
        self.assertIn("/static/js/admin_wipe_ui.js", html)
        self.assertIn('id="admin-wipe-result" class="admin-wipe-result" role="status"', html)
        self.assertLess(html.index("admin_wipe_ui.js"), html.index("admin_config_modal.js"))
        self.assertEqual(client.get("/static/css/admin_wipe.css").status_code, 200)
        self.assertEqual(client.get("/static/js/admin_wipe_ui.js").status_code, 200)


if __name__ == "__main__":
    unittest.main()
