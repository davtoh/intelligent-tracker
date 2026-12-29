#!/usr/bin/env python3
"""Workspace seam probe for Session 9 Step 2: discovery matching, video promotion & ONVIF/beacons."""

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from typing import Any
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _write_synthetic_mp4(path: str) -> None:
    fourcc_fn = getattr(cv2, "VideoWriter_fourcc")
    for codec in ("mp4v", "avc1"):
        writer = cv2.VideoWriter(path, fourcc_fn(*codec), 10.0, (160, 120))
        if writer.isOpened():
            for i in range(6):
                writer.write(np.full((120, 160, 3), i * 20, dtype=np.uint8))
            writer.release()
            if os.path.exists(path) and os.path.getsize(path) > 0:
                return
    raise RuntimeError("Failed to synthesize probe MP4 with mp4v or avc1")


def _check_matching(pool: Any, failures: list[str]) -> bool:
    from dashboard.services.camera_discovery_match import annotate_discovered_cameras

    pool.camera_configs["cam_existing"] = {
        "name": "Front Gate", "source": "rtsp://admin:p@ss!@192.168.1.40/stream1", "type": "rtsp",
    }
    annotated = annotate_discovered_cameras(
        [
            {"id": "d1", "name": "Gate ONVIF", "source": "rtsp://192.168.1.40:554/stream2", "type": "onvif"},
            {"id": "d2", "name": "Side Yard", "source": "rtsp://192.168.1.99:554/live", "type": "onvif"},
        ],
        pool,
    )
    ok = (annotated[0]["already_added"] is True and annotated[0]["matched_camera_id"] == "cam_existing" and annotated[1]["already_added"] is False)
    if not ok:
        failures.append(f"discovery matching failed: {annotated}")
    return ok


def _check_video_promotion(pool: Any, db: Any, sm: Any, videos_dir: str, fname: str, failures: list[str]) -> bool:
    from dashboard.app import app
    from dashboard.dependencies import bind_app_state, clear_app_state

    db.upsert_video_metadata(
        fname, hubs={"canvas_hub": {"x": 0.1, "y": 0.1, "visible": True}},
        zones=[{"name": "Entry Zone", "points": [[10, 10], [80, 10], [80, 80]], "max_occupancy": 3}],
        tripwires=[{"name": "Door Line", "pt1": [10, 50], "pt2": [90, 50], "direction": "both"}],
        hud_timeline=[{"time": 1.0, "hubs": {"canvas_hub": {"x": 0.35, "y": 0.2, "visible": True}}}],
    )
    bind_app_state(app, camera_pool=pool, stream_manager=pool.primary_stream, scenario_manager=sm, db=db)
    try:
        with patch.dict(os.environ, {"IT_AUTH_MODE": "superuser"}, clear=False), \
             patch("dashboard.routers.videos.VIDEOS_DIR", videos_dir), \
             patch("dashboard.services.stream_pool_coordinator._start_stream_if_ready"):
            resp = TestClient(app).post(
                f"/api/videos/{fname}/add_as_camera",
                json={"camera_id": "cam_promoted", "detector": "mock", "copy_hubs": True, "copy_scenarios": True},
            )
        body = resp.json() if resp.status_code == 200 else {}
        ok = resp.status_code == 200 and body.get("copied_hubs_count") == 1 and body.get("copied_zones_count") == 1 and body.get("copied_tripwires_count") == 1
        if not ok:
            failures.append(f"video promotion failed: status={resp.status_code} text={resp.text[:200]}")
        return ok
    finally:
        clear_app_state(app)


def _check_discovery_matching_and_promotion(failures: list[str]) -> dict[str, Any]:
    from dashboard.camera_pool import CameraPool
    from intelligent_tracker.database import TrackerDB
    from intelligent_tracker.scenarios import ScenarioManager

    with tempfile.TemporaryDirectory(prefix="it_probe_s9s2_") as tmp:
        videos_dir = os.path.join(tmp, "videos")
        os.makedirs(videos_dir, exist_ok=True)
        fname = "probe_promo.mp4"
        _write_synthetic_mp4(os.path.join(videos_dir, fname))
        db_path = os.path.join(tmp, "tracker.db")
        db = TrackerDB(db_path)
        pool = CameraPool(config_file=os.path.join(tmp, "cameras.json"), db_path=db_path, autostart=False)
        try:
            sm = ScenarioManager(config_path=os.path.join(tmp, "scenarios.yaml"), db=db, world_graph=pool.world_graph)
            pool._coordinator.scenario_manager = sm
            return {
                "match_ok": _check_matching(pool, failures),
                "promo_ok": _check_video_promotion(pool, db, sm, videos_dir, fname, failures),
            }
        finally:
            pool.stop_all()
            db.close()


def _mock_soap_transport(_url: str, data: bytes, _headers: dict[str, str], _timeout: float) -> tuple[int, dict[str, str], bytes]:
    text = data.decode("utf-8")
    if "GetDeviceInformation" in text:
        return 200, {}, b"<Envelope><Body><GetDeviceInformationResponse><Model>P-1</Model></GetDeviceInformationResponse></Body></Envelope>"
    if "GetCapabilities" in text:
        return 200, {}, b"<Envelope><Body><GetCapabilitiesResponse><Capabilities><Media><XAddr>http://192.168.1.55/onvif/media</XAddr></Media></Capabilities></GetCapabilitiesResponse></Body></Envelope>"
    if "GetProfiles" in text:
        return 200, {}, b'<Envelope><Body><GetProfilesResponse><Profiles token="t0"><Name>Main</Name></Profiles></GetProfilesResponse></Body></Envelope>'
    return 200, {}, b"<Envelope><Body><GetStreamUriResponse><MediaUri><Uri>rtsp://admin:Pr0beOnvifSecret@192.168.1.55/main</Uri></MediaUri></GetStreamUriResponse></Body></Envelope>"


def _check_onvif_and_beacons(failures: list[str]) -> dict[str, Any]:
    from intelligent_tracker.discovery.onvif import WS_DISCOVERY_PROBE_XML, _parse_onvif_packet, build_ws_discovery_probe_xml
    from intelligent_tracker.discovery.onvif_soap import probe_onvif_device_details
    from intelligent_tracker.discovery.vendor_beacons import (
        parse_dahua_beacon_packet, parse_hikvision_sadp_packet, parse_tuya_beacon_packet,
        parse_v380_p2p_beacon_packet, parse_xmeye_beacon_packet,
    )

    xml_ok = "2005/04/discovery/Probe" in WS_DISCOVERY_PROBE_XML and build_ws_discovery_probe_xml() != build_ws_discovery_probe_xml()
    if not xml_ok:
        failures.append("WS-Discovery Probe XML action or MessageID uniqueness failed")
    soap = probe_onvif_device_details("http://192.168.1.55/onvif/device_service", username="admin", password="Pr0beOnvifSecret", transport=_mock_soap_transport)
    soap_ok = bool(soap["success"] and "Pr0beOnvifSecret" not in json.dumps(soap) and soap["streams"])
    if not soap_ok:
        failures.append(f"ONVIF SOAP probe failed or leaked secret: {soap}")
    ws_cam = _parse_onvif_packet(b'<Envelope><Body><ProbeMatches><ProbeMatch><XAddrs>http://192.168.1.55/onvif/device_service</XAddrs><Scopes>onvif://www.onvif.org/name/Lab_Cam</Scopes></ProbeMatch></ProbeMatches></Body></Envelope>', ("192.168.1.55", 3702))
    beacons = [
        parse_hikvision_sadp_packet(b"<ProbeMatch><DeviceDescription>DS-1</DeviceDescription><IPv4Address>192.168.1.70</IPv4Address></ProbeMatch>", ("192.168.1.70", 37020)),
        parse_dahua_beacon_packet(b"\x00" * 32 + json.dumps({"params": {"deviceInfo": {"DeviceType": "DH-1"}}}).encode(), ("192.168.1.71", 37810)),
        parse_xmeye_beacon_packet(struct.pack("<BBHIIII", 0xFF, 0, 0, 0, 0, 0, 0) + json.dumps({"SN": "XM1"}).encode(), ("192.168.1.72", 34569)),
        parse_tuya_beacon_packet(json.dumps({"ip": "192.168.1.73", "gwId": "gw1"}).encode(), ("192.168.1.73", 6666)),
        parse_v380_p2p_beacon_packet(b"V380 beacon", ("192.168.1.74", 9999)),
    ]
    beacons_ok = ws_cam is not None and all(b is not None for b in beacons)
    if not beacons_ok:
        failures.append("One or more WS-Discovery / vendor beacon parsers returned None")
    return {"xml_ok": xml_ok, "soap_ok": soap_ok, "beacons_ok": beacons_ok}


def run_probe() -> dict[str, Any]:
    failures: list[str] = []
    details = {
        "matching_and_promotion": _check_discovery_matching_and_promotion(failures),
        "onvif_and_beacons": _check_onvif_and_beacons(failures),
        "failures": failures,
    }
    status = "ok" if not failures else "error"
    summary = (
        "Discovery matching, video-to-live promotion, ONVIF SOAP redaction, and vendor beacon checks passed."
        if status == "ok"
        else f"{len(failures)} failure(s): " + "; ".join(failures)
    )
    return {"status": status, "summary": summary, "details": details}


if __name__ == "__main__":
    out = run_probe()
    print(json.dumps(out, indent=2))
    raise SystemExit(0 if out["status"] == "ok" else 1)
