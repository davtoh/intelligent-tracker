#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Stream Media & Overlay Mixin.
Handles JPEG placeholder creation, overlay toggling, BEV minimap generation,
heatmap encoding, telemetry reads, and interactive entity tagging.
"""

import asyncio
import copy
import logging
import threading
from typing import Any, Dict, List, Optional
import cv2
import numpy as np

from dashboard.schemas_hubs import default_hubs, validate_hub_entry
from dashboard.services.entity_tagger import EntityTaggerService

logger = logging.getLogger("intelligent_tracker.dashboard.media")


def _default_hubs() -> Dict[str, Dict[str, Any]]:
    """Return fresh deep copy of default per-camera HUB overlays."""
    return default_hubs()


def _merge_hubs_update(overlays: Dict[str, Any], hubs_patch: Dict[str, Any]) -> None:
    """Validate and merge incoming HUB overlay updates and sync canvas_hub -> hud_position."""
    hubs = overlays.get("hubs")
    if not isinstance(hubs, dict):
        hubs = _default_hubs()
        overlays["hubs"] = hubs
    for hub_id, patch in hubs_patch.items():
        if patch is None:
            if str(hub_id).startswith("custom_"):
                hubs.pop(hub_id, None)
            continue
        if not isinstance(patch, dict):
            raise ValueError(f"Invalid hub payload for '{hub_id}'")
        hubs[hub_id] = validate_hub_entry(hub_id, patch, existing=hubs.get(hub_id))
    if "canvas_hub" in hubs_patch and isinstance(hubs.get("canvas_hub"), dict):
        ch = hubs["canvas_hub"]
        overlays["hud_position"] = {
            "x": float(ch["x"]),
            "y": float(ch["y"]),
            "anchor": str(ch.get("anchor", "top-left")),
        }


def _copy_overlays(overlays: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of overlays with deep-copied nested hubs and hud_position dicts."""
    snap = dict(overlays)
    if isinstance(snap.get("hud_position"), dict):
        snap["hud_position"] = dict(snap["hud_position"])
    if isinstance(snap.get("hubs"), dict):
        snap["hubs"] = copy.deepcopy(snap["hubs"])
    else:
        snap["hubs"] = _default_hubs()
    return snap


def _ensure_waiter_registry(obj: Any) -> tuple[threading.Lock, list[tuple[Any, Any]]]:
    """Lazily initialize thread-safe frame-ready waiter state on a StreamMediaMixin host."""
    lock = getattr(obj, "_frame_waiter_lock", None)
    if lock is None:
        lock = threading.Lock()
        obj._frame_waiter_lock = lock
    waiters = getattr(obj, "_frame_waiters", None)
    if waiters is None:
        waiters = []
        obj._frame_waiters = waiters
    if not hasattr(obj, "_frame_seq"):
        obj._frame_seq = 0
    return lock, waiters


def create_placeholder_jpeg(text: str) -> bytes:
    """Generate a slate-dark JPEG placeholder with centered text."""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (20, 24, 33)
    cv2.putText(img, text, (160, 240), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 220, 255), 2)
    ret, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return buf.tobytes() if ret else b""


class StreamMediaMixin:
    """Provides video frame rendering, overlay toggling, and media export methods."""

    def set_overlays(self, options: Dict[str, Any]) -> Dict[str, Any]:
        """Update floating video overlay settings dynamically."""
        with self._lock:
            if not isinstance(self.overlays.get("hubs"), dict):
                self.overlays["hubs"] = _default_hubs()
            for k, v in options.items():
                if k == "hud_position" and isinstance(v, dict):
                    x, y = float(v["x"]), float(v["y"])
                    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                        raise ValueError("hud_position x and y must be in [0.0, 1.0]")
                    pos = {"x": x, "y": y, "anchor": str(v.get("anchor", "top-left"))}
                    self.overlays[k] = pos
                    ch = self.overlays["hubs"].get("canvas_hub") or _default_hubs()["canvas_hub"]
                    self.overlays["hubs"]["canvas_hub"] = {**ch, **pos}
                elif k == "hubs" and isinstance(v, dict):
                    _merge_hubs_update(self.overlays, v)
                elif k in self.overlays:
                    self.overlays[k] = bool(v)
            if "heatmap" in options:
                self.draw_heatmap = bool(options["heatmap"])
            self._overlays_version = int(getattr(self, "_overlays_version", 0)) + 1
            return _copy_overlays(self.overlays)

    def get_overlays(self) -> Dict[str, Any]:
        """Get current overlay visibility flags."""
        with self._lock:
            return _copy_overlays(self.overlays)

    def get_overlays_version(self) -> int:
        """Return monotonically incremented overlays revision counter."""
        with self._lock:
            return int(getattr(self, "_overlays_version", 0))

    def get_bev_minimap_jpeg(self) -> bytes:
        """Render and encode real-time 2D Bird's-Eye-View (BEV) minimap image."""
        with self._lock:
            homography = self.homography
            tracks = dict(self.tracker.tracks) if self.tracker and hasattr(self.tracker, "tracks") else {}
            zones = dict(self.analytics.zones) if self.analytics else {}
        if homography is None:
            return b""
        # Render and JPEG-encode outside self._lock to avoid blocking frame readers.
        bev = homography.render_bev_minimap(tracks, zones=zones)
        ret, buf = cv2.imencode(".jpg", bev, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        return buf.tobytes() if ret else b""

    def get_latest_frame_jpeg(
        self,
        camera_id: Optional[str] = None,
        annotated: bool = True,
    ) -> bytes:
        """Retrieve most recent encoded JPEG frame (annotated or raw) or placeholder."""
        svc = getattr(self, "_processing_mode_service", None)
        is_capture_only = getattr(svc, "mode", None) == "capture_only"
        with self._lock:
            raw_jpeg = getattr(self, "_latest_raw_jpeg", None)
            if (not annotated or is_capture_only) and raw_jpeg is not None:
                return raw_jpeg
            if self._latest_jpeg is not None:
                return self._latest_jpeg
            if raw_jpeg is not None:
                return raw_jpeg
            return create_placeholder_jpeg("Waiting for stream...")

    def get_latest_telemetry(
        self, camera_id: Optional[str] = None, *, include_recording: bool = True,
    ) -> Dict[str, Any]:
        """Retrieve a snapshot copy of the most recent telemetry state."""
        with self._lock:
            payload = dict(self._latest_telemetry)
        recorder = getattr(self, "_recording_controller", None)
        if include_recording and recorder is not None:
            payload["recording"] = recorder.status()
        return payload

    def get_heatmap_jpeg(self) -> bytes:
        """Render accumulated spatial occupancy heatmap as JPEG."""
        if not self.analytics or not self.analytics.heatmap:
            return create_placeholder_jpeg("Heatmap Not Initialized")
        hm_colored = self.analytics.heatmap.get_colored_map()
        ret, buf = cv2.imencode(".jpg", hm_colored, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        return buf.tobytes() if ret else b""

    def toggle_heatmap(self, enabled: Optional[bool] = None) -> bool:
        """Toggle or explicitly set spatial heatmap overlay state."""
        with self._lock:
            if enabled is not None:
                self.draw_heatmap = bool(enabled)
            else:
                self.draw_heatmap = not self.draw_heatmap
            return self.draw_heatmap

    def tag_entity(
        self,
        entity_name: str,
        category: str = "person",
        track_id: Optional[int] = None,
        bbox: Optional[List[int]] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Tag an entity bounding box and register into Re-ID gallery."""
        with self._lock:
            raw_frame = self._latest_raw_frame.copy() if self._latest_raw_frame is not None else None

        return EntityTaggerService.tag_entity(
            raw_frame=raw_frame,
            db=self.db,
            entity_name=entity_name,
            category=category,
            track_id=track_id,
            bbox=bbox,
            notes=notes,
            camera_id=self.camera_id,
            tracker=self.tracker,
            reid_extractor=self.reid_extractor,
            gallery_matcher=self.gallery_matcher,
        )

    def register_frame_waiter(
        self,
        loop: asyncio.AbstractEventLoop,
        event: asyncio.Event,
    ) -> None:
        """Register an asyncio event waiter to be signaled when a new frame is encoded."""
        lock, waiters = _ensure_waiter_registry(self)
        entry = (loop, event)
        with lock:
            if entry not in waiters:
                waiters.append(entry)

    def unregister_frame_waiter(
        self,
        loop: asyncio.AbstractEventLoop,
        event: asyncio.Event,
    ) -> None:
        """Remove a previously registered asyncio frame waiter."""
        lock, waiters = _ensure_waiter_registry(self)
        entry = (loop, event)
        with lock:
            self._frame_waiters = [w for w in waiters if w != entry]

    def notify_frame_ready(self) -> int:
        """Advance monotonic frame sequence and wake all registered frame waiters."""
        lock, waiters = _ensure_waiter_registry(self)
        with lock:
            self._frame_seq = int(getattr(self, "_frame_seq", 0)) + 1
            seq = self._frame_seq
            snapshot = list(waiters)

        for loop, event in snapshot:
            try:
                is_closed = getattr(loop, "is_closed", None)
                if callable(is_closed) and is_closed():
                    continue
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass
        return seq

