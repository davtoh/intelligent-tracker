#!/usr/bin/env python3
"""Diagnostic Probe: pipeline_perf_and_replay_probe (OBS-166, ADR-27).

Verifies in strict tempfile isolation:
  (a) 1-cam synthetic source achieves >= 25 FPS.
  (b) synthetic cam_01 + armed replay video under concurrent DB writes keeps
      replay_reloads <= 1 and cam_01 >= 22 FPS.
  (c) indexed unread count query on world_timeline_events(is_read) executes
      in < 5 ms using idx_world_timeline_events_is_read.
  (d) exhausted RTSP source sets _eof == True and _running == False.
"""

import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _write_synthetic_mp4(path: Path, frames: int = 12, fps: float = 30.0) -> None:
    """Create a small synthetic MP4 clip with mp4v->avc1 codec fallback."""
    for fourcc in ("mp4v", "avc1"):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), fps, (640, 480))  # type: ignore[attr-defined]
        if not writer.isOpened():
            writer.release()
            continue
        try:
            for i in range(frames):
                img = np.zeros((480, 640, 3), dtype=np.uint8)
                cv2.rectangle(img, (40 + i * 8, 120), (140 + i * 8, 320), (0, 220, 0), -1)
                writer.write(img)
        finally:
            writer.release()
        if path.exists() and path.stat().st_size > 0:
            return
    path.unlink(missing_ok=True)
    raise RuntimeError(f"OpenCV VideoWriter failed to create synthetic MP4: {path}")


def _measure_synthetic_fps(duration_s: float = 0.7) -> float:
    """Measure sustained FPS from synthetic VideoSource without CaptureReadGuard."""
    from intelligent_tracker.video.source import VideoSource

    vs = VideoSource("synthetic", fps_limit=30.0, width=640, height=480)
    vs.start()
    try:
        count = 0
        t0 = time.monotonic()
        while (time.monotonic() - t0) < duration_s:
            ok, frame = vs.read(timeout=0.5)
            if ok and frame is not None:
                count += 1
        elapsed = max(1e-3, time.monotonic() - t0)
        return round(count / elapsed, 2)
    finally:
        vs.stop()


def _start_bg_writer(db_writer: Any, stop_ev: threading.Event, errors: list[str]) -> threading.Thread:
    """Spawn background writer issuing unrelated world_timeline_events writes."""
    def _loop() -> None:
        i = 0
        try:
            while not stop_ev.is_set():
                db_writer.index_timeline_event(event_type="alert", summary=f"bg_write_{i}", timestamp=1700000000.0 + i)
                i += 1
                stop_ev.wait(0.02)
        except Exception as exc:
            errors.append(str(exc))

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread


def _pump_concurrent_replay(vs_cam: Any, vs_rep: Any, replay: Any, duration_s: float = 0.8) -> float:
    """Pump synthetic camera alongside armed replay source and return cam FPS."""
    t0, cam_frames, seq = time.monotonic(), 0, 0
    while (time.monotonic() - t0) < duration_s:
        ok_c, fc = vs_cam.read(timeout=0.5)
        if ok_c and fc is not None:
            cam_frames += 1
        ok_r, fr = vs_rep.read(timeout=0.5)
        if ok_r and fr is not None:
            seq += 1
            replay.build_step_result(fr, now=1700000100.0 + seq * 0.03, frame_seq=seq, fps=30.0)
    return round(cam_frames / max(1e-3, time.monotonic() - t0), 2)


def _check_replay_under_db_writes(
    tmp: Path, failures: list[str], checks: dict[str, Any],
) -> None:
    """Benchmark cam_01 synthetic + armed replay video under concurrent unrelated DB writes."""
    from dashboard.services.cached_replay_provider import CachedReplayProvider
    from intelligent_tracker.database import TrackerDB
    from intelligent_tracker.video.source import VideoSource

    db_path, clip_path = str(tmp / "perf_replay.db"), tmp / "armed_clip.mp4"
    _write_synthetic_mp4(clip_path, frames=12, fps=30.0)
    db_reader, db_writer = TrackerDB(db_path), TrackerDB(db_path)
    vs_cam = VideoSource("synthetic", fps_limit=30.0, width=640, height=480)
    vs_rep = VideoSource(str(clip_path), fps_limit=30.0, loop_video=True)
    stop_ev = threading.Event()
    writer_err: list[str] = []
    try:
        dets = [{"frame": i, "time": round(i / 30.0, 3), "tracks": [{"id": 1, "bbox": [40 + i * 8, 120, 100, 200]}]} for i in range(12)]
        db_writer.save_video_run(clip_path.name, {"total_frames": 12}, frame_detections=dets, source_fps=30.0, source_resolution=[640, 480], run_id="perf_run_1", timestamp=1700000000.0)
        replay = CachedReplayProvider(db_reader, vs_rep)
        _start_bg_writer(db_writer, stop_ev, writer_err)
        vs_cam.start()
        vs_rep.start()
        cam_fps = _pump_concurrent_replay(vs_cam, vs_rep, replay)
        reloads = int(replay.replay._reload_count)
        checks.update({"replay_concurrent_cam_fps": cam_fps, "replay_reloads": reloads, "bg_writer_errors": writer_err})
        if writer_err: failures.append(f"Background DB writer failed: {writer_err[0]}")
        if reloads > 1: failures.append(f"Replay cache thrashed under unrelated DB writes: reloads={reloads} (> 1)")
        if cam_fps < 22.0: failures.append(f"Synthetic cam_01 FPS collapsed under replay+DB writes: {cam_fps} (< 22.0)")
    finally:
        stop_ev.set()
        vs_cam.stop()
        vs_rep.stop()
        db_reader.close()
        db_writer.close()


def _check_indexed_unread_count(
    tmp: Path, failures: list[str], checks: dict[str, Any],
) -> None:
    """Seed 50k timeline rows and assert indexed unread count < 5 ms."""
    from intelligent_tracker.database import TrackerDB

    db = TrackerDB(str(tmp / "unread_idx.db"))
    try:
        assert db._conn is not None
        rows = [
            ("alert", "cam_01", f"Alert {i}", f"row {i}", 1700000000.0 + i, 1 if i % 10 else 0)
            for i in range(50_000)
        ]
        db._conn.executemany(
            "INSERT INTO world_timeline_events (event_type, camera_id, title, summary, timestamp, is_read) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        db._conn.commit()
        plan = " | ".join(
            str(r[3]) for r in db._conn.execute(
                "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM world_timeline_events WHERE is_read = 0"
            ).fetchall()
        )
        t0 = time.perf_counter()
        unread = db.count_unread_timeline_events()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        checks["unread_query_plan"] = plan
        checks["unread_query_ms"] = elapsed_ms
        checks["unread_count"] = unread
        if "idx_world_timeline_events_is_read" not in plan:
            failures.append(f"Unread count missing index plan: {plan}")
        if elapsed_ms >= 5.0:
            failures.append(f"Unread count too slow: {elapsed_ms} ms (>= 5.0 ms)")
        if unread != 5000:
            failures.append(f"Unexpected unread count: {unread} (expected 5000)")
    finally:
        db.close()


def _check_rtsp_exhaustion(failures: list[str], checks: dict[str, Any]) -> None:
    """Verify RTSP reconnect exhaustion marks _eof=True and _running=False."""
    from intelligent_tracker.video.source import VideoSource

    vs = VideoSource("rtsp://example.invalid/stream", auto_reconnect=True, max_reconnect_attempts=2, reconnect_delay=0.01)
    vs._running = True
    keep, attempts = vs._handle_reconnection(2)
    ret, frame = vs.read(timeout=0.05)
    checks["rtsp_eof_after_exhaustion"] = bool(vs._eof)
    checks["rtsp_running_after_exhaustion"] = bool(vs._running)
    checks["rtsp_read_stopped"] = (not ret and frame is None)
    checks["rtsp_reconnect_keep"] = bool(keep)
    checks["rtsp_reconnect_attempts"] = int(attempts)
    if keep or not vs._eof or vs._running or ret:
        failures.append(f"RTSP exhaustion failed: keep={keep}, _eof={vs._eof}, _running={vs._running}, ret={ret}")


def run_probe() -> dict[str, Any]:
    """Execute all isolated pipeline perf, replay, index, and RTSP checks."""
    checks: dict[str, Any] = {}
    failures: list[str] = []
    solo_fps = _measure_synthetic_fps(duration_s=0.7)
    checks["solo_synthetic_fps"] = solo_fps
    if solo_fps < 25.0:
        failures.append(f"Solo synthetic FPS too low: {solo_fps} (< 25.0)")
    with tempfile.TemporaryDirectory(prefix="it_perf_probe_") as tmp_dir:
        tmp = Path(tmp_dir)
        _check_replay_under_db_writes(tmp, failures, checks)
        _check_indexed_unread_count(tmp, failures, checks)
    _check_rtsp_exhaustion(failures, checks)
    return {"probe": "pipeline_perf_and_replay_probe", "passed": not failures, "checks": checks, "failures": failures}


if __name__ == "__main__":
    report = run_probe()
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["passed"] else 1)
