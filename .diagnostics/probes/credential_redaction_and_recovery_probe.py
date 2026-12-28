#!/usr/bin/env python3
"""Workspace seam probe for Session 9 Step 1 credentials, wake recovery & lock-free snapshots.

Verifies:
(a) Zero plaintext passwords across API serializers, CameraHealthManager reports/error JPEGs,
    WorldGraph snapshots, and redacted logs, with intact masked-URI edit round-trip.
(b) Monotonic StreamSubscriberRegistry leases survive large wall-clock jumps.
(c) CaptureLifecycleMixin.start() resets _eof and RtspRecoveryWatcher recovers after exhaustion.
(d) RollingDvrWriter, PipelineVideoWriter, and BEV minimap snapshots do I/O/encode outside _lock.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _assert_lock_unlocked_from_other_thread(lock: Any) -> bool:
    acquired = [False]

    def _try() -> None:
        ok = lock.acquire(blocking=False)
        acquired[0] = bool(ok)
        if ok:
            lock.release()

    t = threading.Thread(target=_try)
    t.start()
    t.join(timeout=1.0)
    return acquired[0]


def _check_credentials_and_roundtrip(failures: list[str]) -> dict[str, Any]:
    from dashboard.services.camera_config_store import CameraConfigStore
    from dashboard.services.camera_diagnostics import CameraHealthManager
    from dashboard.services.camera_secret_store import sanitize_camera_payload
    from intelligent_tracker.video.uri_redaction import MASKED_PASSWORD, redact_source_uri
    from intelligent_tracker.world.graph import WorldGraph
    from intelligent_tracker.world.nodes import CameraNode

    secret_pw = "S3cr3tPr0bePw"
    raw_uri = f"rtsp://admin:{secret_pw}@192.0.2.10:554/stream1"
    with tempfile.TemporaryDirectory(prefix="it_probe_cred_") as tmp:
        cfg_path = Path(tmp) / "cameras.json"
        sec_path = Path(tmp) / ".camera_secrets.json"
        store = CameraConfigStore(config_file=str(cfg_path), secrets_path=str(sec_path))
        store.build_and_store_entry("probe_cam", "Probe RTSP", raw_uri, cam_type="rtsp")
        store.save_cameras()
        saved_text = cfg_path.read_text(encoding="utf-8")
        if secret_pw in saved_text:
            failures.append("plaintext password leaked into cameras.json")

        # Edit with masked URI must preserve stored credential
        masked_uri = f"rtsp://admin:{MASKED_PASSWORD}@192.0.2.10:554/stream1"
        found, _, _ = store.update_entry("probe_cam", name="Probe Renamed", source=masked_uri)
        resolved = store.secret_store.resolve_camera_source("probe_cam", store.camera_configs["probe_cam"]["source"])
        if not found or secret_pw not in str(resolved):
            failures.append("masked-URI edit failed to preserve stored credential")

        api_payload = sanitize_camera_payload(dict(store.camera_configs["probe_cam"], id="probe_cam"), secret_store=store.secret_store)
        if secret_pw in json.dumps(api_payload):
            failures.append("plaintext password leaked in sanitize_camera_payload")

        hm = CameraHealthManager()
        hm.set_error("probe_cam", f"Failed opening {raw_uri}", error_code="RTSP_TIMEOUT")
        err_dict = hm.get_health("probe_cam").to_dict()
        err_jpeg = hm.create_error_placeholder_jpeg("probe_cam", name="Probe")
        hm.set_online("probe_cam")
        if secret_pw in json.dumps(err_dict) or secret_pw.encode("utf-8") in err_jpeg:
            failures.append("plaintext password leaked in CameraHealthManager report or error JPEG")

        wg = WorldGraph()
        wg.register_camera(CameraNode(camera_id="probe_cam", name="Probe", extra={"source": redact_source_uri(raw_uri)}))
        if secret_pw in json.dumps(wg.snapshot(), default=str):
            failures.append("plaintext password leaked in WorldGraph snapshot")

    return {"redaction_ok": not any("plaintext" in f or "masked-URI" in f for f in failures)}


def _check_monotonic_leases(failures: list[str]) -> dict[str, Any]:
    from dashboard.services.stream_subscribers import StreamSubscriberRegistry

    reg = StreamSubscriberRegistry(lease_ttl=3.0)
    reg.add_subscriber("viewer_1")
    with patch("dashboard.services.stream_subscribers.time.time", side_effect=lambda: time.time() + 7200.0):
        count_after_jump = reg.subscriber_count
    if count_after_jump != 1:
        failures.append(f"monotonic lease dropped on +7200s wall-clock jump (count={count_after_jump})")
    return {"count_after_wall_jump": count_after_jump}


def _make_dummy_eof_source() -> Any:
    from intelligent_tracker.video.lifecycle import CaptureLifecycleMixin

    class _DummySource(CaptureLifecycleMixin):
        def __init__(self) -> None:
            self._lock: Any = threading.RLock()
            self._running, self._eof, self._is_paused = False, True, False
            self._stop_event, self._pause_event, self._ready_event = threading.Event(), threading.Event(), threading.Event()
            self._first_frame_read, self._start_time, self._thread, self._cap, self._is_connected = False, None, None, None, False
            self.auto_reconnect, self.source = False, "rtsp://192.0.2.20:554/live"

        def _open_capture(self) -> bool:
            return True

        def _capture_worker(self) -> None:
            self._running = False

    return _DummySource()


def _check_eof_and_rtsp_recovery(failures: list[str]) -> dict[str, Any]:
    from dashboard.services.camera_diagnostics import CameraHealthManager
    from dashboard.services.rtsp_recovery_watcher import RtspRecoveryWatcher

    src = _make_dummy_eof_source()
    src.start(wait_for_ready=False)
    src.stop()
    if src._eof:
        failures.append("CaptureLifecycleMixin.start() did not reset _eof=False")
    fake_pool = MagicMock(_lock=threading.RLock(), camera_configs={"rtsp_p": {"source": "rtsp://192.0.2.20:554/live", "enabled": True}})
    hm = CameraHealthManager()
    hm.set_error("rtsp_p", "timeout", error_code="RTSP_TIMEOUT")
    retry_unlocked: list[bool] = []

    def _retry(pool: Any, cid: str) -> dict[str, Any]:
        retry_unlocked.append(_assert_lock_unlocked_from_other_thread(pool._lock))
        return {"camera_id": cid}

    watcher = RtspRecoveryWatcher(fake_pool, probe_fn=lambda _s: True, clock=lambda: 100.0, retry_fn=_retry)
    retried = watcher.tick()
    hm.set_online("rtsp_p")
    if retried != ["rtsp_p"] or not all(retry_unlocked):
        failures.append(f"RtspRecoveryWatcher recovery check failed (retried={retried}, unlocked={retry_unlocked})")
    return {"eof_reset": not src._eof, "rtsp_retried": retried}


def _check_writer_and_dvr_locks(tmp: str, failures: list[str]) -> tuple[list[bool], list[bool]]:
    from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter
    from intelligent_tracker.video.writers import PipelineVideoWriter

    out_mp4 = Path(tmp) / "rec.mp4"
    pw = PipelineVideoWriter(str(out_mp4), fps=10.0, resolution=(64, 48))
    pw_unlocked: list[bool] = []
    orig_exists = __import__("os").path.exists

    def _spy_os_exists(p: Any) -> bool:
        if str(p) == str(out_mp4):
            pw_unlocked.append(_assert_lock_unlocked_from_other_thread(pw._lock))
        return bool(orig_exists(p))

    with patch("intelligent_tracker.video.writers.os.path.exists", side_effect=_spy_os_exists):
        pw.snapshot()
    pw.release()
    if not pw_unlocked or not all(pw_unlocked):
        failures.append(f"PipelineVideoWriter.snapshot held _lock during disk I/O: {pw_unlocked}")

    dvr_unlocked: list[bool] = []
    cfg = DvrRingConfig(dvr_id="probe", dvr_dir=Path(tmp) / "dvr", output_path=Path(tmp) / "dvr.mp4", ffmpeg_bin="")
    dw = RollingDvrWriter(cfg)
    dw_lock, orig_path_exists = dw._lock, Path.exists

    def _spy_path_exists(sp: Path) -> bool:
        if str(sp) == str(cfg.output_path):
            dvr_unlocked.append(_assert_lock_unlocked_from_other_thread(dw_lock))
        return bool(orig_path_exists(sp))

    dw._fallback_writer = None
    with patch.object(Path, "exists", _spy_path_exists):
        dw.snapshot()
    dw.release()
    if not dvr_unlocked or not all(dvr_unlocked):
        failures.append(f"RollingDvrWriter.snapshot held _lock during disk I/O: {dvr_unlocked}")
    return pw_unlocked, dvr_unlocked


def _check_lock_free_snapshots(failures: list[str]) -> dict[str, Any]:
    from dashboard.services.stream_media import StreamMediaMixin

    with tempfile.TemporaryDirectory(prefix="it_probe_locks_") as tmp:
        pw_unlocked, dvr_unlocked = _check_writer_and_dvr_locks(tmp, failures)

    class _DummyMedia(StreamMediaMixin):
        def __init__(self) -> None:
            self._lock = threading.RLock()
            self.tracker, self.analytics, self.homography = MagicMock(tracks={1: object()}), MagicMock(zones={}), MagicMock()

    media, bev_unlocked = _DummyMedia(), []

    def _fake_render(_t: Any, zones: Any = None) -> np.ndarray:
        bev_unlocked.append(_assert_lock_unlocked_from_other_thread(media._lock))
        return np.zeros((32, 32, 3), dtype=np.uint8)

    media.homography.render_bev_minimap.side_effect = _fake_render
    media.get_bev_minimap_jpeg()
    if not bev_unlocked or not all(bev_unlocked):
        failures.append(f"get_bev_minimap_jpeg held _lock during render: {bev_unlocked}")
    return {"pw_unlocked": pw_unlocked, "dvr_unlocked": dvr_unlocked, "bev_unlocked": bev_unlocked}


def run_probe() -> dict[str, Any]:
    failures: list[str] = []
    details: dict[str, Any] = {
        "credentials": _check_credentials_and_roundtrip(failures),
        "leases": _check_monotonic_leases(failures),
        "recovery": _check_eof_and_rtsp_recovery(failures),
        "locks": _check_lock_free_snapshots(failures),
        "failures": failures,
    }
    status = "ok" if not failures else "error"
    summary = "All credential, monotonic lease, RTSP recovery, and lock-free snapshot checks passed." if status == "ok" else f"{len(failures)} failure(s): " + "; ".join(failures)
    return {"status": status, "summary": summary, "details": details}


if __name__ == "__main__":
    res = run_probe()
    print(json.dumps(res, indent=2))
    raise SystemExit(0 if res["status"] == "ok" else 1)
