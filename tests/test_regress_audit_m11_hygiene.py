"""Regression tests for Session 7 regress-audit Milestone 11 (RA-11 hygiene)."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock

import numpy as np

from dashboard.services.multiview.thumbnail_cache import ThumbnailCache, maybe_update_manager_thumbnail

REPO_ROOT = Path(__file__).resolve().parent.parent
JS = REPO_ROOT / "dashboard" / "static" / "js"


def _run_node(js_body: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node executable not available")
    proc = subprocess.run([node, "-"], input=js_body, capture_output=True, text=True, encoding="utf-8", check=False, timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f"Node VM failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestRegressAuditM11Hygiene(unittest.TestCase):
    """Covers RA-11: scroll capture + keyed rAF, monotonic thumbnail gating, RBAC report button guards."""

    def test_live_render_scheduler_scroll_capture_and_keyed_callbacks(self) -> None:
        src = (JS / "live_render_scheduler.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          let rafQueue = [], rafId = 0, scrollOpts = null;
          const calls = [];
          global.window = global;
          global.requestAnimationFrame = (fn) => {{ rafQueue.push(fn); return ++rafId; }};
          global.cancelAnimationFrame = () => {{ rafQueue = []; }};
          global.addEventListener = (t, _fn, opts) => {{ if (t === 'scroll') scrollOpts = opts; }};
          global.ResizeObserver = class {{ observe() {{}} }};
          {src}
          const el = {{ getBoundingClientRect: () => ({{ left: 0, top: 0, width: 100, height: 50 }}) }};
          global.LiveRenderScheduler.getRect(el);
          global.LiveRenderScheduler.schedule(() => calls.push('default-1'));
          global.LiveRenderScheduler.schedule(() => calls.push('default-2'));
          global.LiveRenderScheduler.schedule(() => calls.push('a-1'), 'a');
          global.LiveRenderScheduler.schedule(() => calls.push('a-2'), 'a');
          global.LiveRenderScheduler.schedule(() => calls.push('b'), 'b');
          const scheduledRafs = rafQueue.length;
          const pending = rafQueue.slice(); rafQueue = [];
          pending.forEach((fn) => fn());
          global.LiveRenderScheduler.schedule(() => calls.push('cancelled'), 'c');
          global.LiveRenderScheduler.cancel();
          const cancelledRafs = rafQueue.length;
          console.log(JSON.stringify({{ scrollOpts, scheduledRafs, calls, cancelledRafs }}));
        """)
        self.assertEqual(out["scrollOpts"], {"passive": True, "capture": True})
        self.assertEqual(out["scheduledRafs"], 1)
        self.assertEqual(out["calls"], ["default-2", "a-2", "b"])
        self.assertEqual(out["cancelledRafs"], 0)

    def test_thumbnail_cache_always_uses_monotonic_rate_gate(self) -> None:
        cache = ThumbnailCache("cam_ra11")
        cache.acquire_lease("s1", 320, 2.0)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        self.assertEqual(cache.update_frame(frame, seq=1, timestamp_s=10.0), [320])
        self.assertNotEqual(cache._last_encode_ts[320], 10.0)
        slot = cache.get_latest(320)
        self.assertIsNotNone(slot)
        assert slot is not None
        self.assertEqual(slot.ts_ms, 10_000)
        self.assertEqual(cache.update_frame(frame, seq=2, timestamp_s=99.0), [])

        mgr = MagicMock(thumbnail_cache=ThumbnailCache("cam_ra11_mgr"))
        mgr.thumbnail_cache.acquire_lease("s1", 320, 2.0)
        self.assertTrue(maybe_update_manager_thumbnail(mgr, frame, 1, 10.0))
        self.assertNotEqual(mgr.thumbnail_cache._last_encode_ts[320], 10.0)
        self.assertFalse(maybe_update_manager_thumbnail(mgr, frame, 2, 99.0))

    def test_video_batch_reports_preserves_rbac_view_lock_on_failure(self) -> None:
        src = (JS / "video_batch_reports.js").read_text(encoding="utf-8")
        out = _run_node(f"""
          (async () => {{
            const makeBtn = (locked) => ({{ disabled: locked, dataset: locked ? {{ rbacViewLocked: '1' }} : {{}} }});
            const buttons = {{
              '#btn-reeval-report-run': makeBtn(false),
              '#btn-delete-report-run': makeBtn(true),
              '#btn-clear-report-runs': makeBtn(false),
            }};
            const container = {{ querySelector: (sel) => buttons[sel] || null }};
            let isAdmin = false;
            global.window = global;
            global.AuthSession = {{ isAdmin: () => isAdmin }};
            global.showToast = () => {{}};
            global.document = {{ getElementById: (id) => id === 'video-batch-report-container' ? container : null }};
            global.fetch = async () => ({{ ok: false, statusText: 'Forbidden', json: async () => ({{ detail: 'Forbidden' }}) }});
            {src}
            await global.VideoBatchReports.deleteReportRun('clip.mp4', 'r1');
            const viewStates = Object.values(buttons).map((b) => b.disabled);
            isAdmin = true;
            await global.VideoBatchReports.reevaluateReportRun('clip.mp4', 'r1');
            const adminStates = Object.values(buttons).map((b) => b.disabled);
            console.log(JSON.stringify({{ viewStates, adminStates }}));
          }})();
        """)
        self.assertEqual(out["viewStates"], [True, True, True])
        self.assertEqual(out["adminStates"], [False, True, False])


if __name__ == "__main__":
    unittest.main()
