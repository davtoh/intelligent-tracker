"""Node VM and static contract tests for Session 9 Step 1 Milestone 2 frontend UI."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "dashboard" / "static"
JS_DIR = STATIC_DIR / "js"
HAS_NODE = shutil.which("node") is not None

_HARNESS_PREFIX = r"""
const fs = require('fs');
const vm = require('vm');
function makeEl(id, extra = {}) {
  const attrs = {}, listeners = {};
  return Object.assign({
    id, value: '', textContent: '', innerHTML: '', placeholder: '', title: '', type: 'text',
    disabled: false, hidden: false, style: { display: '' }, dataset: {}, options: [], children: [],
    classList: { _s: new Set(), add(...k) { k.forEach(x => this._s.add(x)); }, remove(...k) { k.forEach(x => this._s.delete(x)); }, toggle(k, f) { const on = f === undefined ? !this._s.has(k) : Boolean(f); if (on) this._s.add(k); else this._s.delete(k); return on; }, contains(k) { return this._s.has(k); } },
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k] ?? null; }, removeAttribute(k) { delete attrs[k]; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach(fn => fn({ currentTarget: this, target: this, preventDefault() {}, stopImmediatePropagation() {} })); },
    dispatchEvent(ev) { (listeners[ev.type] || []).forEach(fn => fn(ev)); },
    querySelector() { return null; }, querySelectorAll() { return []; }, appendChild(c) { this.children.push(c); },
    listeners, attrs,
  }, extra);
}
function makeEnv(els, fetchImpl = async () => ({ ok: true, json: async () => ({}) })) {
  const winListeners = {}, dispatched = [];
  const doc = {
    readyState: 'complete', hidden: false,
    getElementById: (id) => els[id] || null,
    querySelector: () => null, querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
    addEventListener() {},
  };
  class CustomEvent { constructor(type, opts = {}) { this.type = type; this.detail = opts.detail; } }
  const win = {
    document: doc, location: { hash: '' }, console, CustomEvent,
    addEventListener(ev, fn) { (winListeners[ev] = winListeners[ev] || []).push(fn); },
    dispatchEvent(ev) { dispatched.push(ev); (winListeners[ev.type] || []).forEach(fn => fn(ev)); },
    showToast() {}, confirm: () => true, alert() {}, setInterval: () => 0, setTimeout, clearTimeout,
    _dispatched: dispatched,
  };
  const ctx = vm.createContext({ window: win, document: doc, fetch: fetchImpl, console, CustomEvent, Event: class { constructor(t) { this.type = t; } }, URLSearchParams, encodeURIComponent, decodeURIComponent, setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {} });
  return { win, doc, ctx };
}
"""


def _run_node(js_files: list[Path], body: str) -> dict:
    load_stmts = "\n".join(
        f"vm.runInContext(fs.readFileSync({json.dumps(str(p))}, 'utf8'), ctx);"
        for p in js_files
    )
    script = f"{_HARNESS_PREFIX}\n(async () => {{\n{load_stmts}\n{body}\n}})().catch(e => {{ console.error(e); process.exit(1); }});\n"
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@unittest.skipUnless(HAS_NODE, "Node.js required for frontend VM tests")
class TestStep1Session9CredentialsAndSyncUI(unittest.TestCase):
    """Verify masked URI previews, password eye toggle, redaction, and cross-tab sync."""

    def test_mask_and_preview_uri_helpers(self) -> None:
        body = """
        const { win, ctx } = makeEnv({});
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        const h = win.CameraFormHelpers;
        console.log(JSON.stringify({
          plain: h.maskSourceUri('rtsp://admin:s3cr3t@10.0.0.5:554/Streaming/Channels/101'),
          special: h.maskSourceUri('rtsp://admin:p@ss:word@10.0.0.5:554/stream1'),
          envTok: h.maskSourceUri('rtsp://admin:${CAM_PASS}@10.0.0.5/stream1'),
          usb: h.maskSourceUri('0'),
          scrub: h.scrubTextCredentials('Open failed: rtsp://op:topSecret@10.0.0.8/live and https://u:pw@host/x'),
          preview: h.buildMaskedPreviewUri({ preset: 'hikvision', ip: '192.168.1.9', user: 'admin', pass: 'MyRealPw', channel: '1', stream: 'sub' }),
          ezviz: h.buildMaskedPreviewUri({ preset: 'ezviz', ip: '192.168.1.9', pass: 'ABCDEF', channel: '1', stream: 'main' }),
        }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js")))
        res = _run_node([], body)
        self.assertEqual(res["plain"], "rtsp://admin:****@10.0.0.5:554/Streaming/Channels/101")
        self.assertEqual(res["special"], "rtsp://admin:****@10.0.0.5:554/stream1")
        self.assertEqual(res["envTok"], "rtsp://admin:${CAM_PASS}@10.0.0.5/stream1")
        self.assertEqual(res["usb"], "0")
        self.assertNotIn("topSecret", res["scrub"])
        self.assertNotIn(":pw@", res["scrub"])
        self.assertEqual(res["preview"], "rtsp://admin:****@192.168.1.9/Streaming/Channels/102")
        self.assertEqual(res["ezviz"], "rtsp://admin:****@192.168.1.9/h264/ch1/main")

    def test_password_toggle_reset_and_rbac_safety(self) -> None:
        body = """
        const passEl = makeEl('cam-pass-input', { type: 'password', value: 'typed123' });
        const btnEl = makeEl('btn-toggle-cam-pass');
        const hintEl = makeEl('cam-source-pass-hint', { textContent: 'stored', hidden: false });
        const { win, ctx } = makeEnv({ 'cam-pass-input': passEl, 'btn-toggle-cam-pass': btnEl, 'cam-source-pass-hint': hintEl });
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        win.CameraFormHelpers.bindPasswordToggle(passEl, btnEl);
        btnEl.click();
        const shown = [passEl.type, btnEl.attrs['aria-pressed'], btnEl.attrs['aria-label']];
        btnEl.click();
        const hiddenAgain = [passEl.type, btnEl.attrs['aria-pressed']];
        win.AuthSession = { isAdmin: () => false };
        btnEl.click();
        const rbacBlocked = passEl.type;
        win.AuthSession = { isAdmin: () => true };
        btnEl.click();
        win.CameraFormHelpers.resetCameraFormState({ inputCamPass: passEl });
        console.log(JSON.stringify({ shown, hiddenAgain, rbacBlocked, resetType: passEl.type, resetVal: passEl.value, hintHidden: hintEl.hidden }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js")))
        res = _run_node([], body)
        self.assertEqual(res["shown"], ["text", "true", "Hide password"])
        self.assertEqual(res["hiddenAgain"], ["password", "false"])
        self.assertEqual(res["rbacBlocked"], "password")
        self.assertEqual((res["resetType"], res["resetVal"], res["hintHidden"]), ("password", "", True))

    def test_discovery_masked_preview_and_separate_test_credentials(self) -> None:
        body = """
        const els = {
          'cam-preset-select': makeEl('cam-preset-select', { value: 'hikvision' }),
          'cam-ip-input': makeEl('cam-ip-input', { value: '192.168.1.50' }),
          'cam-port-input': makeEl('cam-port-input', { value: '554' }),
          'cam-user-input': makeEl('cam-user-input', { value: 'admin' }),
          'cam-pass-input': makeEl('cam-pass-input', { value: 'SuperSecret!9' }),
          'cam-channel-input': makeEl('cam-channel-input', { value: '1' }),
          'cam-stream-select': makeEl('cam-stream-select', { value: 'main' }),
          'cam-source-input': makeEl('cam-source-input'),
          'btn-test-connection': makeEl('btn-test-connection'),
          'test-preview-meta': makeEl('test-preview-meta'),
          'test-preview-img': makeEl('test-preview-img'),
        };
        const sent = [];
        const fetchImpl = async (_u, opts) => { sent.push(JSON.parse(opts.body)); return { ok: true, json: async () => ({ success: false, error: 'Auth fail rtsp://admin:SuperSecret!9@192.168.1.50/s' }) }; };
        const { win, ctx } = makeEnv(els, fetchImpl);
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(DISC, 'utf8'), ctx);
        win.CameraDiscovery.updatePresetUrl();
        const preview = els['cam-source-input'].value;
        await win.CameraDiscovery.testConnection();
        els['cam-source-input'].value = '0';
        await win.CameraDiscovery.testConnection('USB Cam');
        console.log(JSON.stringify({ preview, sent: sent[0], usbSent: sent[1], meta: els['test-preview-meta'].innerHTML }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js"))).replace("DISC", json.dumps(str(JS_DIR / "camera_discovery.js")))
        res = _run_node([], body)
        self.assertEqual(res["preview"], "rtsp://admin:****@192.168.1.50/Streaming/Channels/101")
        self.assertNotIn("SuperSecret!9", res["preview"])
        self.assertEqual(res["sent"]["password"], "SuperSecret!9")
        self.assertEqual(res["sent"]["ip"], "192.168.1.50")
        self.assertNotIn("password", res["usbSent"])
        self.assertNotIn("ip", res["usbSent"])
        self.assertNotIn("SuperSecret!9", res["meta"])

    def test_discovery_passes_camera_id_and_preserves_manual_source(self) -> None:
        body = """
        const els = {
          'cam-id-input': makeEl('cam-id-input', { value: 'cam_edit', disabled: true }),
          'cam-preset-select': makeEl('cam-preset-select', { value: 'hikvision' }),
          'cam-ip-input': makeEl('cam-ip-input', { value: '192.168.1.50' }),
          'cam-port-input': makeEl('cam-port-input', { value: '554' }),
          'cam-user-input': makeEl('cam-user-input', { value: 'admin' }),
          'cam-pass-input': makeEl('cam-pass-input', { value: '', dataset: { hasPassword: '1' } }),
          'cam-channel-input': makeEl('cam-channel-input', { value: '1' }),
          'cam-stream-select': makeEl('cam-stream-select', { value: 'main' }),
          'cam-source-input': makeEl('cam-source-input', { value: 'rtsp://admin:****@192.168.1.50/Streaming/Channels/101' }),
          'btn-test-connection': makeEl('btn-test-connection'),
          'test-preview-meta': makeEl('test-preview-meta'),
          'test-preview-img': makeEl('test-preview-img'),
        };
        const sent = [];
        const fetchImpl = async (_u, opts) => { sent.push(JSON.parse(opts.body)); return { ok: true, json: async () => ({ success: false, error: 'err' }) }; };
        const { win, ctx } = makeEnv(els, fetchImpl);
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(DISC, 'utf8'), ctx);
        await win.CameraDiscovery.testConnection();
        els['cam-id-input'].disabled = false;
        els['cam-pass-input'].dataset.hasPassword = '';
        els['cam-pass-input'].value = 'TypedPw1';
        els['cam-source-input'].value = 'rtsp://other:manual@10.0.0.99/custom';
        await win.CameraDiscovery.testConnection();
        console.log(JSON.stringify({ existing: sent[0], manual: sent[1] }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js"))).replace("DISC", json.dumps(str(JS_DIR / "camera_discovery.js")))
        res = _run_node([], body)
        self.assertEqual(res["existing"]["camera_id"], "cam_edit")
        self.assertNotIn("password", res["existing"])
        self.assertEqual(res["manual"]["source"], "rtsp://other:manual@10.0.0.99/custom")
        self.assertNotIn("preset", res["manual"])
        self.assertNotIn("ip", res["manual"])
        self.assertNotIn("password", res["manual"])

    def test_camera_manager_redaction_save_and_event(self) -> None:
        body = """
        const els = {
          'modal-camera-manager': makeEl('modal-camera-manager'), 'camera-config-form': makeEl('camera-config-form'),
          'active-cameras-table-body': makeEl('active-cameras-table-body'), 'active-camera-select': makeEl('active-camera-select'),
          'cam-id-input': makeEl('cam-id-input'), 'cam-name-input': makeEl('cam-name-input'),
          'cam-source-input': makeEl('cam-source-input'), 'cam-type-select': makeEl('cam-type-select', { value: 'rtsp' }),
          'cam-user-input': makeEl('cam-user-input'), 'cam-pass-input': makeEl('cam-pass-input', { type: 'password' }),
          'btn-toggle-cam-pass': makeEl('btn-toggle-cam-pass'), 'cam-source-pass-hint': makeEl('cam-source-pass-hint', { hidden: true }),
          'btn-save-camera': makeEl('btn-save-camera'),
        };
        const sent = [], cams = [{ id: 'cam_r', name: 'Gate', source: 'rtsp://admin:LeakMe@10.0.0.2/s', type: 'rtsp', status: 'online', fps: 15, enabled: true, has_password: true, source_username: 'admin' }];
        const fetchImpl = async (u, opts) => {
          if (opts?.body) sent.push(JSON.parse(opts.body));
          if (u.includes('/presets')) return { ok: true, json: async () => [] };
          if (u === '/api/cameras' && !opts) return { ok: true, json: async () => cams };
          return { ok: true, json: async () => ({ status: 'success' }) };
        };
        const { win, ctx } = makeEnv(els, fetchImpl);
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(MGR, 'utf8'), ctx);
        await new Promise(r => setTimeout(r, 15));
        const emitted = win._dispatched.filter(e => e.type === 'cameras-updated').length;
        const tableHtml = els['active-cameras-table-body'].innerHTML;
        await win.CameraManager.editCamera('cam_r');
        const editSnap = { src: els['cam-source-input'].value, pass: els['cam-pass-input'].value, hintHidden: els['cam-source-pass-hint'].hidden, user: els['cam-user-input'].value };
        await els['camera-config-form'].listeners.submit[0]({ preventDefault() {} });
        await win.CameraManager.editCamera('cam_r');
        els['cam-pass-input'].value = 'NewPw99';
        await els['camera-config-form'].listeners.submit[0]({ preventDefault() {} });
        console.log(JSON.stringify({ emitted, tableHtml, editSnap, keepPwHasKey: 'password' in sent[0], newPw: sent[1].password }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js"))).replace("MGR", json.dumps(str(STATIC_DIR / "camera_manager.js")))
        res = _run_node([], body)
        self.assertGreaterEqual(res["emitted"], 1)
        self.assertNotIn("LeakMe", res["tableHtml"])
        self.assertEqual(res["editSnap"], {"src": "rtsp://admin:****@10.0.0.2/s", "pass": "", "hintHidden": False, "user": "admin"})
        self.assertFalse(res["keepPwHasKey"])
        self.assertEqual(res["newPw"], "NewPw99")

    def test_camera_diagnostics_redacts_banner_toast_and_modal(self) -> None:
        body = """
        const banner = makeEl('active-camera-error-banner');
        const els = {
          'video-wrapper': makeEl('video-wrapper'), 'active-camera-error-banner': banner,
          'modal-camera-diagnostics': makeEl('modal-camera-diagnostics'), 'diag-modal-title': makeEl('diag-modal-title'),
          'diag-stat-status': makeEl('diag-stat-status'), 'diag-stat-code': makeEl('diag-stat-code'),
          'diag-stat-source': makeEl('diag-stat-source'), 'diag-stat-device': makeEl('diag-stat-device'),
          'diag-stat-failures': makeEl('diag-stat-failures'), 'diag-advice-body': makeEl('diag-advice-body'),
          'diag-traceback-box': makeEl('diag-traceback-box'),
        };
        const toasts = [];
        const payload = { camera_id: 'c1', status: 'error', error_code: 'CONN', source: 'rtsp://u:S3cr3t@10.0.0.9/s', last_error: 'bad rtsp://u:S3cr3t@10.0.0.9/s', traceback: 'tb rtsp://u:S3cr3t@10.0.0.9/s', health: { last_error: 'retry rtsp://u:S3cr3t@10.0.0.9/s' } };
        const fetchImpl = async () => ({ ok: true, json: async () => payload });
        const { win, ctx } = makeEnv(els, fetchImpl);
        win.showToast = (m) => toasts.push(m);
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(DIAG, 'utf8'), ctx);
        win.CameraDiagnosticsUI.updateLiveBanner(payload);
        await win.CameraDiagnosticsUI.openDiagnosticModal('c1');
        await win.CameraDiagnosticsUI.retryCameraConnection('c1', makeEl('btn'));
        console.log(JSON.stringify({ banner: banner.innerHTML, src: els['diag-stat-source'].textContent, tb: els['diag-traceback-box'].textContent, toast: toasts.join('|') }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js"))).replace("DIAG", json.dumps(str(JS_DIR / "camera_diagnostics_ui.js")))
        res = _run_node([], body)
        for key in ("banner", "src", "tb", "toast"):
            self.assertNotIn("S3cr3t", res[key])
            self.assertIn("****", res[key])

    def test_cross_tab_camera_dropdown_sync(self) -> None:
        body = """
        const studioSel = makeEl('studio-camera-select', { value: 'c2' });
        const alertsSel = makeEl('alerts-filter-camera', { value: 'c1' });
        const cbPanel = makeEl('gallery-category-crud-panel', { style: { display: 'none' } });
        const cbSel = makeEl('cb-coco-camera', { value: 'c1' });
        const els = { 'studio-camera-select': studioSel, 'alerts-filter-camera': alertsSel, 'gallery-category-crud-panel': cbPanel, 'cb-coco-camera': cbSel };
        let facetCalls = 0;
        const fetchImpl = async (u) => {
          if (u === '/api/events/facets') { facetCalls++; return { ok: true, json: async () => ({ cameras: ['c1', 'c3'], event_types: [], zones: [] }) }; }
          return { ok: true, json: async () => [] };
        };
        const { win, ctx } = makeEnv(els, fetchImpl);
        vm.runInContext(fs.readFileSync(STUDIO_M, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(ALERTS_A, 'utf8'), ctx);
        vm.runInContext(fs.readFileSync(CB_M, 'utf8'), ctx);
        win.dispatchEvent(new win.CustomEvent('cameras-updated', { detail: { cameras: [{ id: 'c1', name: 'One' }, { id: 'c3', name: 'Three' }] } }));
        await new Promise(r => setTimeout(r, 10));
        const closedCbHtml = cbSel.innerHTML;
        cbPanel.style.display = 'block';
        win.dispatchEvent(new win.CustomEvent('cameras-updated', { detail: { cameras: [{ id: 'c3', name: 'Three' }] } }));
        await new Promise(r => setTimeout(r, 10));
        let studioReloads = 0;
        win.Studio = { loadStudioChannels: () => { studioReloads++; } };
        win.dispatchEvent(new win.CustomEvent('tab-changed', { detail: { activeTab: 'tab-studio' } }));
        console.log(JSON.stringify({ studioVal: studioSel.value, alertsHtml: alertsSel.innerHTML, facetCalls, closedCbHtml, openCbHtml: cbSel.innerHTML, openCbVal: cbSel.value, studioReloads }));
        """.replace("STUDIO_M", json.dumps(str(JS_DIR / "studio_media.js"))).replace("ALERTS_A", json.dumps(str(JS_DIR / "alerts_admin.js"))).replace("CB_M", json.dumps(str(JS_DIR / "classes_badges_manager.js")))
        res = _run_node([], body)
        self.assertEqual(res["studioVal"], "c3")
        self.assertEqual(res["facetCalls"], 2)
        self.assertIn("c3", res["alertsHtml"])
        self.assertEqual(res["closedCbHtml"], "")
        self.assertIn("Three", res["openCbHtml"])
        self.assertEqual(res["openCbVal"], "c3")
        self.assertEqual(res["studioReloads"], 1)

    def test_static_modal_css_and_budgets(self) -> None:
        modal = (STATIC_DIR / "partials" / "modals" / "camera_modals.html").read_text(encoding="utf-8")
        css = (STATIC_DIR / "css" / "camera_ai_config.css").read_text(encoding="utf-8")
        self.assertLess(len(modal.splitlines()), 240)
        self.assertIn('id="btn-toggle-cam-pass"', modal)
        self.assertIn('id="cam-source-pass-hint"', modal)
        self.assertIn('autocomplete="new-password"', modal)
        self.assertIn(".password-input-wrap", css)
        self.assertIn(".btn-toggle-password:not(:disabled):hover", css)
        self.assertNotIn("!important", css)

    def test_consecutive_edit_resets_user_ip_and_port(self) -> None:
        body = """
        const els = {
          'modal-camera-manager': makeEl('modal-camera-manager'), 'camera-config-form': makeEl('camera-config-form'),
          'cam-id-input': makeEl('cam-id-input'), 'cam-name-input': makeEl('cam-name-input'),
          'cam-source-input': makeEl('cam-source-input'), 'cam-type-select': makeEl('cam-type-select', { value: 'rtsp' }),
          'cam-user-input': makeEl('cam-user-input'), 'cam-ip-input': makeEl('cam-ip-input', { value: '10.0.0.5' }),
          'cam-port-input': makeEl('cam-port-input', { value: '8554' }), 'cam-pass-input': makeEl('cam-pass-input', { type: 'password' }),
        };
        const cams = [
          { id: 'c1', name: 'A', source: 'rtsp://admin:pw@10.0.0.5/s', type: 'rtsp', status: 'online', fps: 15, enabled: true, source_username: 'admin' },
          { id: 'c2', name: 'B', source: '0', type: 'usb', status: 'online', fps: 15, enabled: true },
        ];
        const fetchImpl = async (u) => ({ ok: true, json: async () => (u === '/api/cameras' ? cams : []) });
        const { win, ctx } = makeEnv(els, fetchImpl);
        vm.runInContext(fs.readFileSync(HELPERS, 'utf8'), ctx); vm.runInContext(fs.readFileSync(MGR, 'utf8'), ctx);
        await new Promise(r => setTimeout(r, 15));
        await win.CameraManager.editCamera('c1');
        const s1 = { u: els['cam-user-input'].value, ip: els['cam-ip-input'].value, p: els['cam-port-input'].value };
        els['cam-ip-input'].value = '192.168.1.99'; els['cam-port-input'].value = '5554';
        await win.CameraManager.editCamera('c2');
        console.log(JSON.stringify({ s1, s2: { u: els['cam-user-input'].value, ip: els['cam-ip-input'].value, p: els['cam-port-input'].value } }));
        """.replace("HELPERS", json.dumps(str(JS_DIR / "camera_form_helpers.js"))).replace("MGR", json.dumps(str(STATIC_DIR / "camera_manager.js")))
        res = _run_node([], body)
        self.assertEqual(res["s1"], {"u": "admin", "ip": "", "p": "554"})
        self.assertEqual(res["s2"], {"u": "", "ip": "", "p": "554"})

    def test_studio_media_resyncs_and_clears_live_img_on_camera_update(self) -> None:
        body = """
        const tab = makeEl('tab-studio'), sel = makeEl('studio-camera-select', { value: 'c2' });
        tab.classList.add('active');
        const img = makeEl('studio-live-img', { src: '/stream/c2?annotated=false', dataset: { activeStreamSrc: '/stream/c2' } });
        img.removeAttribute = function (k) { delete this.attrs[k]; if (k === 'src') this.src = ''; };
        const { win, ctx } = makeEnv({ 'tab-studio': tab, 'studio-camera-select': sel, 'studio-live-img': img });
        vm.runInContext(fs.readFileSync(STUDIO_M, 'utf8'), ctx);
        win.dispatchEvent(new win.CustomEvent('cameras-updated', { detail: { cameras: [{ id: 'c3', name: 'Three' }] } }));
        const switched = { val: sel.value, base: img.dataset.activeStreamSrc, src: img.src };
        win.dispatchEvent(new win.CustomEvent('cameras-updated', { detail: { cameras: [] } }));
        const cleared = { val: sel.value, base: img.dataset.activeStreamSrc || '', src: img.src };
        tab.classList.remove('active'); sel.value = 'c3'; img.src = '/stream/c3?annotated=false'; img.dataset.activeStreamSrc = '/stream/c3';
        win.dispatchEvent(new win.CustomEvent('cameras-updated', { detail: { cameras: [{ id: 'c4', name: 'Four' }] } }));
        const hiddenSw = { val: sel.value, base: img.dataset.activeStreamSrc, src: img.src };
        tab.classList.add('active'); let st = { activeCamera: 'c4', isVideo: false };
        win.Studio = { getState: () => ({ ...st }), loadStudioChannels: async () => { st = { activeCamera: 'c5', isVideo: false }; } };
        await win.StudioMedia.syncStudioCameras();
        const chSw = { base: img.dataset.activeStreamSrc, src: img.src };
        win.Studio.loadStudioChannels = async () => { st = { activeCamera: null, isVideo: false }; };
        await win.StudioMedia.syncStudioCameras();
        console.log(JSON.stringify({ switched, cleared, hiddenSw, chSw, chClr: { base: img.dataset.activeStreamSrc || '', src: img.src } }));
        """.replace("STUDIO_M", json.dumps(str(JS_DIR / "studio_media.js")))
        res = _run_node([], body)
        self.assertEqual((res["switched"]["val"], res["switched"]["base"]), ("c3", "/stream/c3"))
        self.assertTrue(res["switched"]["src"].startswith("/stream/c3?annotated=false&t="))
        self.assertEqual(res["cleared"], {"val": "", "base": "", "src": ""})
        self.assertEqual(res["hiddenSw"], {"val": "c4", "base": "/stream/c4", "src": ""})
        self.assertTrue(res["chSw"]["src"].startswith("/stream/c5?annotated=false&t="))
        self.assertEqual(res["chClr"], {"base": "", "src": ""})


if __name__ == "__main__":
    unittest.main()
