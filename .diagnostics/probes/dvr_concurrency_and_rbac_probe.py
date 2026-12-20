#!/usr/bin/env python3
"""Diagnostic Probe: dvr_concurrency_and_rbac_probe.

Verifies Session 5/6 runtime seams in an isolated TemporaryDirectory:
1. GET /entities/{id} strips raw np.ndarray embeddings and returns JSON-safe signature metadata.
2. StreamRecordingController keeps _lock free during start, RollingDvrWriter.dvr_manifest() avoids
   per-frame disk glob, and failed remux persists zero orphan live_capture video_runs rows.
3. Live recording metadata deduplicates sightings & alerts by inference_frame_seq.
4. Non-/api/ media/data RBAC, ADMIN-only debug/trace routes, WS toggle_heatmap RBAC,
   superuser logout it_view_stepdown cookie enforcement, /ws/multiview auth under
   require_login_for_view, and HTTP 409 Conflict for active-DVR /analyze and /transcode.
"""

import asyncio
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _check_entity_numpy_serialization(db: Any, failures: list[str]) -> None:
    """Verify GET /entities/{id} serializes numpy embeddings safely with HTTP 200."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard.dependencies import get_db
    from dashboard.routers.analytics import router as analytics_router

    ent_id = db.add_entity("ProbeSubject", category="person")
    db.add_signature(ent_id, np.ones((16,), dtype=np.float32))
    app = FastAPI()
    app.include_router(analytics_router)
    app.dependency_overrides[get_db] = lambda: db
    resp = TestClient(app).get(f"/entities/{ent_id}")
    if resp.status_code != 200:
        failures.append(f"GET /entities/{ent_id} returned {resp.status_code}: {resp.text[:160]}")
        return
    sigs = resp.json().get("signatures") or []
    if not sigs or "embedding" in sigs[0] or sigs[0].get("dim") != 16:
        failures.append(f"Unexpected signature serialization payload: {sigs}")


def _check_dvr_lock_and_remux(tmpdir: Path, db: Any, failures: list[str]) -> None:
    """Verify lock-free DVR start and zero orphan video_runs rows on failed remux."""
    from dashboard.services.stream_recording import StreamRecordingController

    ctrl = StreamRecordingController("cam_probe", output_dir=str(tmpdir), db_getter=lambda: db)
    lock_free = {"ok": False}

    def _fake_factory(*_args: Any, **_kwargs: Any) -> Any:
        def _probe() -> None:
            if ctrl._lock.acquire(blocking=False):
                ctrl._lock.release()
                lock_free["ok"] = True

        t = threading.Thread(target=_probe)
        t.start()
        t.join(timeout=2.0)
        writer = MagicMock()
        writer.is_open = True
        writer.needs_finalize = False
        writer.remux_succeeded = False
        writer.dvr_manifest.return_value = {"dvr_id": "dvr_probe", "segments": []}
        return writer, "dvr_probe"

    with patch("dashboard.services.stream_recording.create_recording_writer", side_effect=_fake_factory):
        ctrl.start(filename="missing_remux.mp4", fps=10.0, resolution=(64, 48))
        ctrl.stop()
    if not lock_free["ok"]:
        failures.append("StreamRecordingController._lock was held across writer spawn")
    if db.list_video_runs():
        failures.append(f"Failed remux persisted orphan video_runs rows: {db.list_video_runs()}")


def _check_dvr_manifest_no_glob(tmpdir: Path, failures: list[str]) -> None:
    """Verify RollingDvrWriter.dvr_manifest() uses cached state without per-frame disk sync."""
    from intelligent_tracker.video.dvr_ring import DvrRingConfig, RollingDvrWriter

    proc = MagicMock(poll=MagicMock(return_value=None), wait=MagicMock(return_value=0))
    proc.stdin = MagicMock(closed=False)
    proc.stderr = MagicMock(closed=False, read=MagicMock(return_value=b""))
    cfg = DvrRingConfig(
        dvr_id="dvr_probe_cache",
        dvr_dir=tmpdir / ".dvr" / "dvr_probe_cache",
        output_path=tmpdir / "probe_cache.mp4",
        fps=10.0,
        resolution=(64, 48),
        ffmpeg_bin="ffmpeg",
    )
    with patch("intelligent_tracker.video.dvr_ring.subprocess.Popen", return_value=proc):
        writer = RollingDvrWriter(cfg)
    try:
        writer.dvr_manifest()
        with patch.object(writer, "_enforce_cap_and_sync", side_effect=AssertionError("disk sync in dvr_manifest")):
            for _ in range(10):
                writer.dvr_manifest()
    except AssertionError as exc:
        failures.append(str(exc))
    finally:
        writer.release()


def _check_live_capture_dedup(failures: list[str]) -> None:
    """Verify repeated frames with same inference_frame_seq do not multiply sightings/alerts."""
    from dashboard.services.live_recording_metadata import capture_step_snapshot, create_live_stats

    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    stats = create_live_stats()
    recorded: list[dict] = []
    meta = {"fps": 10.0}
    step = SimpleNamespace(
        tracks={},
        identifications=[{"entity_id": 7, "entity_name": "Alice", "category": "person", "confidence": 0.9}],
        analytics={"alerts": [{"type": "zone_entry", "zone_id": "z1"}]},
        inference_frame_seq=42,
        timestamp=1000.0,
    )
    for _ in range(4):
        capture_step_snapshot(step, frame, meta, recorded, stats)
    step2 = SimpleNamespace(**{**step.__dict__, "inference_frame_seq": 43, "timestamp": 1000.5})
    capture_step_snapshot(step2, frame, meta, recorded, stats)
    if stats["total_sightings"] != 2:
        failures.append(f"Expected 2 deduplicated sightings, got {stats['total_sightings']}")
    if len(stats["alerts"]) != 2:
        failures.append(f"Expected 2 deduplicated alerts, got {len(stats['alerts'])}")


def _check_rbac_and_ws(tmpdir: Path, failures: list[str]) -> None:
    """Verify non-/api/ RBAC, ADMIN-only debug summary, and WS toggle_heatmap RBAC."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard.routers import streaming as streaming_mod
    from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
    from dashboard.services.auth_middleware import RbacAuthMiddleware
    from dashboard.services.auth_service import Role, sign_hub_token
    from dashboard.services.dvr_service import DvrService

    svc = AdminConfigService(settings_path=tmpdir / "probe_settings.yaml", dvr_service=DvrService())
    svc.update_settings({"auth": {"require_login_for_view": True}})
    set_admin_config_service(svc)
    try:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        app.add_api_route("/cameras", lambda: {"ok": True}, methods=["GET"])
        app.add_api_route("/api/system/debug/summary", lambda: {"ok": True}, methods=["GET"])
        app.include_router(streaming_mod.router)
        mgr = MagicMock(toggle_heatmap=MagicMock(return_value=True))
        client = TestClient(app)
        viewer_headers = {"X-Hub-Auth": sign_hub_token("view@probe", Role.VIEW, "probe-secret")}
        with (
            patch.dict(os.environ, {"IT_AUTH_MODE": "enforce", "TRACKER_SHARED_SECRET": "probe-secret"}),
            patch.object(streaming_mod, "get_active_stream_manager", return_value=mgr),
        ):
            if client.get("/cameras").status_code != 401:
                failures.append("Unauth GET /cameras was not blocked with 401")
            if client.get("/api/system/debug/summary", headers=viewer_headers).status_code != 403:
                failures.append("VIEW GET /api/system/debug/summary was not blocked with 403")
            with client.websocket_connect("/ws/cam_probe", headers=viewer_headers) as ws:
                ws.send_json({"action": "toggle_heatmap"})
                msg = ws.receive_json()
                if msg.get("type") != "error":
                    failures.append(f"VIEW WS toggle_heatmap did not return error: {msg}")
            if mgr.toggle_heatmap.called:
                failures.append("VIEW WS toggle_heatmap unexpectedly invoked manager.toggle_heatmap")
    finally:
        set_admin_config_service(None)


def _check_superuser_stepdown(tmpdir: Path, failures: list[str]) -> None:
    """Verify superuser logout sets it_view_stepdown cookie and login clears it."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard.routers import auth as auth_router_mod
    from dashboard.services import auth_service as auth_svc_mod
    from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
    from dashboard.services.auth_middleware import RbacAuthMiddleware
    from dashboard.services.dvr_service import DvrService

    orig_svc = auth_svc_mod._default_auth_service
    auth_svc_mod._default_auth_service = auth_svc_mod.AuthService()
    admin_cfg = AdminConfigService(settings_path=tmpdir / "stepdown_settings.yaml", dvr_service=DvrService())
    set_admin_config_service(admin_cfg)
    try:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        app.include_router(auth_router_mod.router)
        env = {"IT_AUTH_MODE": "superuser", "TRACKER_ADMIN_PASSWORD": "probe-password"}
        with patch.dict(os.environ, env, clear=False):
            client = TestClient(app)
            if client.get("/api/auth/status").json().get("role") != "ADMIN":
                failures.append("Superuser initial /api/auth/status did not return ADMIN")
            out = client.post("/api/auth/logout")
            if out.status_code != 200 or auth_svc_mod.VIEW_STEPDOWN_COOKIE_NAME not in out.cookies:
                failures.append(f"Superuser logout did not set {auth_svc_mod.VIEW_STEPDOWN_COOKIE_NAME} cookie")
            st_view = client.get("/api/auth/status").json()
            if st_view.get("role") != "VIEW" or st_view.get("auth_method") != "view_stepdown":
                failures.append(f"Expected VIEW/view_stepdown after logout, got {st_view}")
            if client.post("/api/auth/resume-superuser", headers={"Sec-Fetch-Site": "cross-site"}).status_code != 403:
                failures.append("Cross-site POST /api/auth/resume-superuser was not rejected with 403")
            resumed = client.post("/api/auth/resume-superuser", headers={"Sec-Fetch-Site": "same-origin"})
            if resumed.status_code != 200 or client.get("/api/auth/status").json().get("role") != "ADMIN":
                failures.append("Same-origin POST /api/auth/resume-superuser did not restore ADMIN")
            client.post("/api/auth/logout")
            login = client.post("/api/auth/login", json={"password": "probe-password", "username": "probe"})
            if login.status_code != 200 or client.get("/api/auth/status").json().get("role") != "ADMIN":
                failures.append("Superuser login did not clear view step-down and restore ADMIN")
    finally:
        auth_svc_mod._default_auth_service = orig_svc
        set_admin_config_service(None)


def _check_multiview_ws_auth(tmpdir: Path, failures: list[str]) -> None:
    """Verify /ws/multiview rejects unauthenticated clients under require_login_for_view."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from dashboard.routers import multiview as multiview_router_mod
    from dashboard.services.admin_config_service import AdminConfigService, set_admin_config_service
    from dashboard.services.auth_middleware import RbacAuthMiddleware
    from dashboard.services.dvr_service import DvrService

    admin_cfg = AdminConfigService(settings_path=tmpdir / "mv_auth_settings.yaml", dvr_service=DvrService())
    admin_cfg.update_settings({"auth": {"require_login_for_view": True}})
    set_admin_config_service(admin_cfg)
    try:
        app = FastAPI()
        app.add_middleware(RbacAuthMiddleware)
        app.include_router(multiview_router_mod.router)
        with (
            patch.dict(os.environ, {"IT_AUTH_MODE": "enforce"}, clear=False),
            patch("dashboard.routers.multiview.authorize_websocket", return_value=(True, "ok")),
        ):
            blocked = False
            try:
                with TestClient(app).websocket_connect("/ws/multiview"):
                    pass
            except WebSocketDisconnect:
                blocked = True
            if not blocked:
                failures.append("Unauth /ws/multiview was not rejected under require_login_for_view")
    finally:
        set_admin_config_service(None)


def _check_active_dvr_409_conflict(failures: list[str]) -> None:
    """Verify HTTP 409 Conflict for active-DVR /analyze and /transcode before os.path.exists."""
    from dashboard.routers import video_jobs as video_jobs_router

    rec = {"camera_id": "cam_probe", "recording_id": "r1", "filename": "live_active.mp4"}
    with (
        patch("dashboard.services.video_job_route_helpers.find_active_recording_for_file", return_value=rec),
        patch("dashboard.routers.video_jobs.os.path.exists", return_value=False),
    ):
        resp_a = asyncio.run(video_jobs_router.analyze_video("live_active.mp4", pool=None, sm=None))
        resp_t = asyncio.run(video_jobs_router.transcode_video("live_active.mp4", force=False, pool=None, sm=None))
    if resp_a.status_code != 409:
        failures.append(f"Active-DVR /analyze expected 409, got {resp_a.status_code}")
    if resp_t.status_code != 409:
        failures.append(f"Active-DVR /transcode expected 409, got {resp_t.status_code}")


def run_probe() -> dict[str, Any]:
    """Run all Session 5/6 DVR concurrency & RBAC seam checks."""
    from intelligent_tracker.database import TrackerDB

    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        db = TrackerDB(str(tmpdir / "probe.db"))
        try:
            _check_entity_numpy_serialization(db, failures)
            _check_dvr_lock_and_remux(tmpdir, db, failures)
            _check_dvr_manifest_no_glob(tmpdir, failures)
            _check_live_capture_dedup(failures)
            _check_rbac_and_ws(tmpdir, failures)
            _check_superuser_stepdown(tmpdir, failures)
            _check_multiview_ws_auth(tmpdir, failures)
            _check_active_dvr_409_conflict(failures)
        finally:
            db.close()

    status = "error" if failures else "ok"
    summary = (
        f"DVR concurrency & RBAC probe: {len(failures)} failure(s)"
        if failures
        else "DVR concurrency & RBAC probe passed (NumPy serializer, lock/glob/remux, sighting dedup, RBAC/WS, step-down, /ws/multiview, active-DVR 409)."
    )
    return {"status": status, "summary": summary, "details": {"failures": failures}}


if __name__ == "__main__":
    result = run_probe()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)
