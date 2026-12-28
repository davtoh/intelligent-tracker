"""Tripwire projection and rendering helpers for WorldTacticalMinimap."""

from typing import Any


def build_tripwires_telemetry(
    snapshot: dict[str, Any], raw_cameras: dict[str, Any], project_fn: Any,
) -> list[dict[str, Any]]:
    """Serialize global-projected TripwireNodes owned by each camera."""
    tripwires: list[dict[str, Any]] = []
    for tid, tw in sorted(snapshot.get("tripwires", {}).items()):
        if tw.get("active") is False:
            continue
        cid = tw.get("camera_id", "")
        pt1, pt2 = tw.get("pt1"), tw.get("pt2")
        pts = [pt1, pt2] if pt1 is not None and pt2 is not None else []
        tripwires.append({
            "node_id": tw.get("node_id", tid),
            "tripwire_id": tw.get("tripwire_id", tid),
            "camera_id": cid,
            "name": tw.get("name", tid),
            "direction": tw.get("direction", "both"),
            "crossing_count": int(tw.get("crossing_count", 0)),
            "active": bool(tw.get("active", True)),
            "global_line": project_fn(cid, pts, raw_cameras.get(cid, {})),
        })
    return tripwires
