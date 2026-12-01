"""Step 2 Milestone 3 tests: truncation popover stability (OBS-094), dialog overflow (OBS-050),
shared ConfirmDialog destructive guards (OBS-091), and stateful record toggle (OBS-083).
"""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS_DIR = ROOT / "dashboard" / "static" / "js"
CSS_DIR = ROOT / "dashboard" / "static" / "css"
PARTIALS_DIR = ROOT / "dashboard" / "static" / "partials"
TEMPLATES_DIR = ROOT / "dashboard" / "templates"

_DOM_PRELUDE = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const jsDir = process.env.JS_DIR;

function makeClassList(el) {
  const s = new Set();
  return {
    add: (...c) => c.forEach((x) => s.add(x)),
    remove: (...c) => c.forEach((x) => s.delete(x)),
    contains: (x) => s.has(x),
    toggle: (x, f) => (f === undefined ? (s.has(x) ? (s.delete(x), false) : (s.add(x), true)) : (f ? s.add(x) : s.delete(x), Boolean(f))),
  };
}

function makeEl(tag, id = '') {
  const attrs = new Map();
  const listeners = new Map();
  const children = [];
  let _innerHTML = '';
  const el = {
    tagName: String(tag || 'div').toUpperCase(), id, textContent: '', title: '', value: '',
    disabled: false, hidden: false, style: {}, dataset: {}, scrollWidth: 0, clientWidth: 0,
    parentNode: null, _children: children, classList: makeClassList(), _focused: false,
    setAttribute(k, v) { attrs.set(k, String(v)); if (k === 'class') this.className = String(v); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
    dispatch(t, ev = {}) { ev.target = ev.target || el; ev.currentTarget = el; (listeners.get(t) || []).forEach((fn) => fn(ev)); },
    click() { el.dispatch('click', {}); },
    focus() { el._focused = true; doc.activeElement = el; },
    appendChild(child) { child.parentNode = el; children.push(child); return child; },
    removeChild(child) { const i = children.indexOf(child); if (i >= 0) children.splice(i, 1); child.parentNode = null; },
    querySelectorAll(sel) {
      const m = sel.match(/\[data-confirm-action="([^"]+)"\]/);
      if (m) return children.filter((c) => c.getAttribute('data-confirm-action') === m[1]);
      return [];
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return _innerHTML; },
    set(html) {
      _innerHTML = String(html || '');
      children.length = 0;
      const re = /<button[^>]*data-confirm-action="([^"]+)"[^>]*>([^<]*)<\/button>/g;
      let m;
      while ((m = re.exec(_innerHTML)) !== null) {
        const b = makeEl('button');
        b.setAttribute('data-confirm-action', m[1]);
        b.textContent = m[2];
        el.appendChild(b);
      }
    },
  });
  return el;
}

const byId = new Map();
const docListeners = new Map();
const body = makeEl('body', 'body');
const doc = {
  readyState: 'complete', hidden: false, body, activeElement: null,
  createElement: (t) => makeEl(t),
  getElementById: (id) => byId.get(id) || null,
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener: (t, fn) => { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
  removeEventListener: (t, fn) => { const arr = docListeners.get(t) || []; const i = arr.indexOf(fn); if (i >= 0) arr.splice(i, 1); },
  dispatchKey(key) { (docListeners.get('keydown') || []).slice().forEach((fn) => fn({ key, preventDefault() {} })); },
};
"""


def _run_node(files: list[str], body: str) -> dict:
    script = "\n".join([
        _DOM_PRELUDE,
        "const fetchCalls = [];",
        "const sandbox = { console, Math, Number, String, Array, Object, Map, Set, JSON, Promise, URLSearchParams, encodeURIComponent, document: doc, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {}, fetch: async (u, o = {}) => { fetchCalls.push({ url: u, method: o.method || 'GET' }); return { ok: true, json: async () => ({ deleted: 1, cleared_count: 2, unread_count: 0 }) }; } };",
        "sandbox.window = sandbox;",
        "sandbox.addEventListener = () => {}; sandbox.dispatchEvent = () => {};",
        "vm.createContext(sandbox);",
        "JSON.parse(process.env.JS_FILES).forEach((f) => vm.runInContext(fs.readFileSync(path.join(jsDir, f), 'utf8'), sandbox, { filename: f }));",
        "(async () => {", body, "})().catch((e) => { console.error(e); process.exit(1); });",
    ])
    env = dict(os.environ, JS_DIR=str(JS_DIR), JS_FILES=json.dumps(files))
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, env=env, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class TestStep2UiPolishAndGuards(unittest.TestCase):
    """Verify OBS-094, OBS-050, OBS-091, and OBS-083 contracts."""

    def test_obs094_connection_status_visual_overflow_and_tick_stability(self):
        """OBS-094: Visual overflow triggers truncation and identical ticks skip DOM mutations."""
        body = """
        let applyCalls = 0, clearCalls = 0;
        sandbox.TextTruncationManager = {
          apply(el, opts) { applyCalls++; el.setAttribute('data-full-text', opts.fullText); el.classList.add('truncate-trigger'); el.textContent = opts.fullText.slice(0, 12) + '...'; },
          clear(el) { clearCalls++; el.removeAttribute('data-full-text'); },
        };
        const pill = makeEl('div', 'connection-status-pill');
        const txt = makeEl('span', 'connection-status-text');
        txt.scrollWidth = 180; txt.clientWidth = 100;
        byId.set('connection-status-pill', pill);
        byId.set('connection-status-text', txt);
        sandbox.TelemetryGateway.updateConnectionStatus({ status: 'online', camera_id: 'cam_short' });
        const afterFirst = applyCalls;
        sandbox.TelemetryGateway.updateConnectionStatus({ status: 'online', camera_id: 'cam_short' });
        sandbox.AppUIHelpers.updateWsStatus(true, 'cam_short', pill, txt);
        const afterStableTicks = applyCalls;
        txt.scrollWidth = 80; txt.clientWidth = 120;
        sandbox.TelemetryGateway.updateConnectionStatus({ status: 'online', camera_id: 'cam_2' });
        console.log(JSON.stringify({ afterFirst, afterStableTicks, clearCalls, finalText: txt.textContent, hasTrigger: txt.classList.contains('truncate-trigger') }));
        """
        out = _run_node(["app_ui_helpers.js", "telemetry.js"], body)
        self.assertEqual(out["afterFirst"], 1)
        self.assertEqual(out["afterStableTicks"], 1)
        self.assertGreaterEqual(out["clearCalls"], 1)
        self.assertEqual(out["finalText"], "Connected (cam_2)")
        self.assertFalse(out["hasTrigger"])

    def test_obs094_app_js_no_duplicate_connection_status_call(self):
        """OBS-094: app.js calls updateKpiDisplays once without duplicate updateConnectionStatus."""
        app_js = (ROOT / "dashboard" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("updateConnectionStatus?.(data, activeCameraId)", app_js)
        self.assertIn("updateKpiDisplays(data, state.tracks.length, totalCrossed, activeCameraId)", app_js)

    def test_obs050_conflict_modal_and_modals_css_wrap_long_filenames(self):
        """OBS-050: Long unbroken filenames wrap inside conflict modal and background pill."""
        body = """
        const longName = '2026_12_01_very_long_unbroken_security_camera_recording_filename_without_spaces.mp4';
        sandbox.VideoJobUI.showConflictModal({ cancelJob: async () => {} }, { job_id: 'j1', job_type: 'batch', filename: longName, progress: 42 }, 'New Task');
        const conflictHtml = body._children[0].innerHTML;
        sandbox.VideoJobUI.updateBackgroundPill({
          currentViewedFilename: 'other.mp4',
          getAllActiveJobs: () => [{ job_id: 'j1', job_type: 'batch', filename: longName, progress: 50 }],
        });
        const pill = body._children.find((c) => c.id === 'background-video-job-pill');
        console.log(JSON.stringify({
          hasWrap: conflictHtml.includes('overflow-wrap: anywhere') && conflictHtml.includes('word-break: break-word'),
          pillMaxWidth: pill.style.maxWidth,
          pillEllipsis: pill.innerHTML.includes('text-overflow: ellipsis'),
        }));
        """
        out = _run_node(["video_jobs_ui.js"], body)
        self.assertTrue(out["hasWrap"])
        self.assertIn("440px", out["pillMaxWidth"])
        self.assertTrue(out["pillEllipsis"])
        css = (CSS_DIR / "modals.css").read_text(encoding="utf-8")
        self.assertIn(".modal-header > div", css)
        self.assertIn("#batch-modal-filename-sub", css)
        self.assertIn("#feed-modal-filename-sub", css)
        self.assertEqual(len(re.findall(r"!important\b", css, re.IGNORECASE)), 0)

    def test_obs091_confirm_dialog_escape_backdrop_focus_and_confirm(self):
        """OBS-091: ConfirmDialog handles danger focus, Escape/backdrop cancel, and confirm."""
        body = """
        const trigger = makeEl('button', 'trigger');
        trigger.focus();
        const pEsc = sandbox.ConfirmDialog.confirm({ title: 'Delete?', message: 'Sure?', danger: true });
        const dlg1 = body._children[0];
        const cancelBtns = dlg1.querySelectorAll('[data-confirm-action="cancel"]');
        const dangerFocusedCancel = doc.activeElement === cancelBtns[cancelBtns.length - 1];
        doc.dispatchKey('Escape');
        const resEsc = await pEsc;
        const focusRestored = doc.activeElement === trigger;
        const pBackdrop = sandbox.ConfirmDialog.confirm({ title: 'Clear?', message: 'All?' });
        const dlg2 = body._children[0];
        dlg2.dispatch('click', { target: dlg2 });
        const resBackdrop = await pBackdrop;
        const pOk = sandbox.ConfirmDialog.confirm({ title: 'Delete?', message: 'Yes?', danger: true });
        const dlg3 = body._children[0];
        dlg3.querySelector('[data-confirm-action="confirm"]').click();
        const resOk = await pOk;
        console.log(JSON.stringify({ dangerFocusedCancel, resEsc, focusRestored, resBackdrop, resOk, remainingModals: body._children.length }));
        """
        out = _run_node(["confirm_dialog.js"], body)
        self.assertTrue(out["dangerFocusedCancel"])
        self.assertFalse(out["resEsc"])
        self.assertTrue(out["focusRestored"])
        self.assertFalse(out["resBackdrop"])
        self.assertTrue(out["resOk"])
        self.assertEqual(out["remainingModals"], 0)
        scripts_html = (PARTIALS_DIR / "scripts_traceability.html").read_text(encoding="utf-8")
        self.assertIn('/static/js/confirm_dialog.js', scripts_html)

    def test_obs091_destructive_actions_respect_confirm_dialog(self):
        """OBS-091: Report runs, alerts, rules, categories, and classes gate DELETE on ConfirmDialog."""
        body = """
        let allow = false;
        let prompts = 0;
        sandbox.ConfirmDialog = { confirm: async () => { prompts++; return allow; } };
        await sandbox.VideoBatchReports.deleteReportRun('clip.mp4', 'run_1');
        await sandbox.VideoBatchReports.clearAllReportRuns('clip.mp4');
        await sandbox.AlertsAdmin.deleteEvent(42);
        await sandbox.AlertsAdmin.clearMatchingEvents({ severity: 'info' });
        await sandbox.AlertRules.deleteRule(7);
        await sandbox.CategoryBadgeManager.deleteCategory('vip');
        await sandbox.ClassesBadgesManager.deleteOverride('cam_1', 'car');
        await sandbox.ClassesBadgesManager.deleteLearnedClass('cls_1');
        const blockedCalls = fetchCalls.length;
        allow = true;
        sandbox.AlertsView.state.selectedIds.add(10);
        sandbox.AlertsView.state.selectedIds.add(11);
        const promptsBeforeBulk = prompts;
        await sandbox.AlertsView.bulkDeleteSelected();
        const bulkPrompts = prompts - promptsBeforeBulk;
        await sandbox.VideoBatchReports.deleteReportRun('clip.mp4', 'run_1');
        console.log(JSON.stringify({ prompts, blockedCalls, bulkPrompts, totalFetchCalls: fetchCalls.length }));
        """
        out = _run_node([
            "video_batch_reports.js", "alerts_admin.js", "alerts_view.js",
            "alert_rules.js", "category_badge_manager.js", "classes_badges_manager.js",
        ], body)
        self.assertEqual(out["blockedCalls"], 0)
        self.assertEqual(out["bulkPrompts"], 1)
        self.assertGreaterEqual(out["totalFetchCalls"], 3)

    def test_obs083_stateful_record_toggle_button(self):
        """OBS-083: Single #btn-record-start toggles between Record MP4 and Stop Recording."""
        body = """
        ['camera-recording-bar', 'rec-status-pill', 'rec-status-text', 'rec-camera-badge', 'rec-elapsed-val', 'rec-frames-val', 'rec-bytes-val', 'rec-filename-val', 'btn-record-start', 'btn-record-open-studio', 'active-camera-select'].forEach((id) => {
          const el = makeEl(id.startsWith('btn-') ? 'button' : 'div', id);
          if (id === 'active-camera-select') { el.value = 'cam_01'; el.options = [{ value: 'cam_01' }]; }
          byId.set(id, el);
        });
        let recording = false;
        sandbox.fetch = async (url, opts = {}) => {
          fetchCalls.push({ url, method: opts.method || 'GET' });
          if (url.endsWith('/record/start')) recording = true;
          if (url.endsWith('/record/stop')) recording = false;
          return { ok: true, json: async () => ({ camera_id: 'cam_01', is_recording: recording, status: recording ? 'recording' : 'stopped', filename: 'rec.mp4', frames_written: 10, elapsed_s: 1.0, size_bytes: 1024 }) };
        };
        const btn = byId.get('btn-record-start');
        sandbox.CameraRecording.init();
        sandbox.CameraRecording.applyStatusToDom({ camera_id: 'cam_01', is_recording: false, status: 'idle' });
        const idleSnap = { text: btn.textContent, pressed: btn.getAttribute('aria-pressed'), cls: btn.className };
        btn.click();
        await new Promise((r) => setTimeout(r, 10));
        const activeSnap = { text: btn.textContent, pressed: btn.getAttribute('aria-pressed'), cls: btn.className };
        btn.click();
        await new Promise((r) => setTimeout(r, 10));
        const stoppedSnap = { text: btn.textContent, pressed: btn.getAttribute('aria-pressed'), cls: btn.className };
        sandbox.CameraRecording.stopPolling();
        console.log(JSON.stringify({ idleSnap, activeSnap, stoppedSnap, urls: fetchCalls.map((c) => c.url) }));
        """
        out = _run_node(["camera_recording.js"], body)
        self.assertEqual(out["idleSnap"]["text"], "⏺ Record MP4")
        self.assertEqual(out["idleSnap"]["pressed"], "false")
        self.assertEqual(out["activeSnap"]["text"], "⏹ Stop Recording")
        self.assertEqual(out["activeSnap"]["pressed"], "true")
        self.assertIn("btn-danger", out["activeSnap"]["cls"])
        self.assertEqual(out["stoppedSnap"]["text"], "⏺ Record MP4")
        self.assertIn("/api/cameras/cam_01/record/start", out["urls"])
        self.assertIn("/api/cameras/cam_01/record/stop", out["urls"])
        partial = (TEMPLATES_DIR / "partials" / "camera_recording_bar.html").read_text(encoding="utf-8")
        self.assertNotIn('id="btn-record-stop"', partial)


if __name__ == "__main__":
    unittest.main()
