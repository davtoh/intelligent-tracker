"""Milestone 3 contract probe checks for video_metadata and OBS-110 isolation."""

from pathlib import Path
from typing import Any


def check_video_metadata_and_studio_isolation(
    tmp: Path, failures: list[str], checks: dict[str, Any],
) -> None:
    """Verify video_metadata persistence, /api/video-scenarios/*, and OBS-110 400 guard."""
    from fastapi.testclient import TestClient
    from dashboard import dependencies as deps
    from dashboard.app import create_app
    from intelligent_tracker.database import TrackerDB

    db = TrackerDB(db_path=str(tmp / "video_meta_probe.db"))
    orig_db = deps._db
    deps._db = db
    try:
        app = create_app()
        app.state.db = db
        app.dependency_overrides[deps.get_db] = lambda: db
        client = TestClient(app)
        put_res = client.put("/api/video-scenarios/probe_clip.mp4", json={"zones": [{"name": "ProbeZone", "points": [[0, 0], [80, 0], [80, 80]], "active": True}], "hubs": {"custom_p": {"id": "custom_p", "kind": "custom", "label": "ProbeTag", "display_type": "tag", "x": 0.2, "y": 0.2}}})
        get_h264 = client.get("/api/video-scenarios/probe_clip_h264.mp4")
        hub_put = client.put("/api/videos/probe_clip.mp4/metadata/hubs", json={"hubs": {"canvas_hub": {"id": "canvas_hub", "kind": "canvas_hub", "x": 0.35, "y": 0.25}}})
        cam_reject = client.post("/api/scenarios/zones", json={"camera_id": "probe_clip.mp4", "name": "BlockedZone", "polygon": [[0, 0], [10, 0], [10, 10]]})
        ok = put_res.status_code == 200 and get_h264.status_code == 200 and len(get_h264.json().get("zones") or []) == 1 and "ProbeTag" in (get_h264.json().get("hud_tags") or []) and hub_put.status_code == 200 and cam_reject.status_code == 400
        checks["video_metadata_and_obs110_isolation"] = {"ok": ok, "put_status": put_res.status_code, "h264_get_status": get_h264.status_code, "hub_put_status": hub_put.status_code, "obs110_reject_status": cam_reject.status_code}
        if not ok:
            failures.append(f"video_metadata/OBS-110 contract failed: {checks['video_metadata_and_obs110_isolation']}")
    finally:
        deps._db = orig_db
        db.close()
