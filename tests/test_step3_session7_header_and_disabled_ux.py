#!/usr/bin/env python3
"""Step 3 Session 7 tests: fluid 1025-1600px header compaction and disabled button UX."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
CSS_DIR = REPO_ROOT / "dashboard" / "static" / "css"
JS_DIR = REPO_ROOT / "dashboard" / "static" / "js"
_NODE = shutil.which("node")

_TOUCHED_CSS = (
    "components.css",
    "vms_grid.css",
    "review.css",
    "scrubber.css",
    "camera_ai_config.css",
    "layout.css",
    "responsive.css",
    "responsive_patterns.css",
)

_BUTTON_HOVER_FILES = {
    "components.css": (".btn-primary", ".btn-secondary", ".btn-outline", ".btn-link"),
    "vms_grid.css": (".header-action-btn", ".header-action-btn.btn-primary"),
    "review.css": (".btn-confirm", ".btn-reassign", ".btn-enroll-new", ".btn-dismiss"),
    "scrubber.css": (".video-action-menu .btn-xs",),
    "camera_ai_config.css": (".btn-tag-preset", ".btn-quick-source"),
    "layout.css": (".hamburger-btn", ".nav-tab"),
}

_JS_VIDEO_JOBS = r"""
const vm = require('vm');
const makeEl = (id) => ({
  id, disabled: false, textContent: '', title: '', innerHTML: '',
  dataset: {}, style: { display: '' },
  classList: { add() {}, remove() {}, contains() { return false; } },
  querySelector() { return null; }, querySelectorAll() { return []; },
  setAttribute() {}, getAttribute() { return ''; }, appendChild() {},
});
const els = {
  'btn-video-analyze': makeEl('btn-video-analyze'),
  'btn-video-add-camera': makeEl('btn-video-add-camera'),
  'scrubber-active-job-banner': makeEl('scrubber-active-job-banner'),
  'scrubber-header-job-badge': makeEl('scrubber-header-job-badge'),
};
const state = { rec: false, job: null };
const sandbox = {
  console, setTimeout, clearTimeout,
  document: { getElementById: (id) => els[id] || null, querySelectorAll: () => [], querySelector: () => null },
  AuthSession: { isAdmin: () => true },
  VideoLibraryFilters: { resolveFileMetadata: () => ({ is_recording: state.rec }) },
  VideoLibrary: { getVideoMeta: () => ({ is_recording: state.rec }) },
  DvrLibraryBridge: { isActiveRecordingFile: () => state.rec },
  VideoBatch: { syncContainerVisibility() {} },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(__JOBS_JS__, sandbox);
const client = { getAllActiveJobs: () => (state.job ? [state.job] : []), getActiveJob: () => state.job };
const btn = els['btn-video-analyze'];
sandbox.VideoJobUI.syncActiveJobUI(client, '');
const emptyDisabled = btn.disabled;
state.rec = true; state.job = null;
sandbox.VideoJobUI.syncActiveJobUI(client, 'live_rec.mp4');
const recNoJobDisabled = btn.disabled;
state.job = { filename: 'live_rec.mp4', job_type: 'analytics', progress: 25 };
sandbox.VideoJobUI.syncActiveJobUI(client, 'live_rec.mp4');
const recWithJobDisabled = btn.disabled;
state.rec = false; state.job = null; btn.dataset.rbacViewLocked = '1';
sandbox.VideoJobUI.syncActiveJobUI(client, 'clip.mp4');
const rbacDisabled = btn.disabled;
delete btn.dataset.rbacViewLocked;
sandbox.VideoJobUI.syncActiveJobUI(client, 'clip.mp4');
const normalEnabled = !btn.disabled;
console.log(JSON.stringify({ emptyDisabled, recNoJobDisabled, recWithJobDisabled, rbacDisabled, normalEnabled }));
"""

_JS_BRIDGE_GUARD = r"""
const vm = require('vm');
const state = { isAdmin: true, activeRec: false };
const btnAdd = { disabled: true, dataset: {} };
const sandbox = {
  console, setTimeout, clearTimeout,
  document: {
    getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {},
  },
  CSS: { escape: (s) => s },
  AuthSession: { isAdmin: () => state.isAdmin },
  DvrLibraryBridge: { isActiveRecordingFile: () => state.activeRec },
  VideoJobClient: { setCurrentViewedFilename() {}, getActiveJob: () => null },
  VideoBatch: { setCurrentBatchFilename() {}, restoreReportForFile() {} },
  ScrubberOverlay: { loadDetections() {} },
  VideoLibrary: { setActiveVideoCard() {}, showCodecNotice() {} },
  fetch: () => Promise.resolve({ ok: true, json: async () => ({}) }),
  addEventListener() {},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(__BRIDGE_JS__, sandbox);
const check = (opts) => {
  btnAdd.disabled = true;
  sandbox.ScrubberLibraryBridge.syncLoadedVideoUI('clip.mp4', true, 'h264', opts || {}, { btnAddAsCamera: btnAdd });
  return btnAdd.disabled;
};
state.isAdmin = false; const viewLocked = check();
state.isAdmin = true; btnAdd.dataset.rbacViewLocked = '1'; const attrLocked = check();
delete btnAdd.dataset.rbacViewLocked;
const optRecLocked = check({ isRecording: true });
state.activeRec = true; const dvrRecLocked = check();
state.activeRec = false; const adminNormalEnabled = !check();
console.log(JSON.stringify({ viewLocked, attrLocked, optRecLocked, dvrRecLocked, adminNormalEnabled }));
"""


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        [_NODE, "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestStep3Session7HeaderAndDisabledCss(unittest.TestCase):
    """Static CSS contract checks for OBS-135 and OBS-165."""

    def test_zero_important_and_line_budgets(self) -> None:
        for name in _TOUCHED_CSS:
            css = (CSS_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn("!important", _strip_comments(css), f"!important found in {name}")
            self.assertLessEqual(len(css.splitlines()), 350, f"{name} exceeds 350L budget")
        self.assertEqual(len((JS_DIR / "scrubber_library_bridge.js").read_text(encoding="utf-8").splitlines()), 347)

    def test_universal_disabled_and_hover_guards(self) -> None:
        comp = (CSS_DIR / "components.css").read_text(encoding="utf-8")
        for tok in (".btn:disabled", ".btn-link:disabled", "button:disabled", "cursor: not-allowed;", "opacity: 0.52;", "pointer-events: auto;"):
            self.assertIn(tok, comp)
        for name, selectors in _BUTTON_HOVER_FILES.items():
            css = _strip_comments((CSS_DIR / name).read_text(encoding="utf-8"))
            for sel in selectors:
                self.assertIn(f"{sel}:not(:disabled):hover", css, f"Missing :not(:disabled):hover for {sel} in {name}")
                self.assertIsNone(re.search(rf"{re.escape(sel)}:hover\b", css), f"Unguarded {sel}:hover in {name}")

    def test_header_compaction_and_enroll_contrast_rules(self) -> None:
        resp = (CSS_DIR / "responsive.css").read_text(encoding="utf-8")
        rpat = (CSS_DIR / "responsive_patterns.css").read_text(encoding="utf-8")
        vms = (CSS_DIR / "vms_grid.css").read_text(encoding="utf-8")
        self.assertIn("@media (max-width: 1600px)", resp)
        self.assertIn("@media (max-width: 1360px)", resp)
        self.assertIn("@media (max-width: 1200px)", resp)
        self.assertIn("@media (max-width: 1600px)", rpat)
        self.assertIn("@media (min-width: 1025px) and (max-width: 1080px)", rpat)
        self.assertIn(".header-action-btn.btn-primary", vms)
        self.assertIn("color: #ffffff;", vms)


@unittest.skipUnless(_NODE, "node binary required for frontend VM tests")
class TestStep3Session7DisabledJsGuards(unittest.TestCase):
    """Node VM tests for video_jobs_ui.js and scrubber_library_bridge.js disabled guards."""

    def test_video_jobs_ui_sync_active_job_guards(self) -> None:
        jobs_js = (JS_DIR / "video_jobs_ui.js").read_text(encoding="utf-8")
        out = _run_node(_JS_VIDEO_JOBS.replace("__JOBS_JS__", json.dumps(jobs_js)))
        self.assertTrue(out["emptyDisabled"])
        self.assertTrue(out["recNoJobDisabled"])
        self.assertTrue(out["recWithJobDisabled"])
        self.assertTrue(out["rbacDisabled"])
        self.assertTrue(out["normalEnabled"])

    def test_scrubber_library_bridge_add_camera_guard(self) -> None:
        bridge_js = (JS_DIR / "scrubber_library_bridge.js").read_text(encoding="utf-8")
        out = _run_node(_JS_BRIDGE_GUARD.replace("__BRIDGE_JS__", json.dumps(bridge_js)))
        self.assertTrue(out["viewLocked"])
        self.assertTrue(out["attrLocked"])
        self.assertTrue(out["optRecLocked"])
        self.assertTrue(out["dvrRecLocked"])
        self.assertTrue(out["adminNormalEnabled"])


if __name__ == "__main__":
    unittest.main()
