#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker — Process & Stream Lifecycle Manager.

Orchestrates live process/thread telemetry, hibernation tracking,
stale subscriber eviction, and historical resource metrics persistence in SQLite.
Exposes control interfaces for superuser admin APIs and terminal tooling.
"""

import os
import logging
import threading
from typing import Dict, List, Optional, Any

import psutil

from intelligent_tracker.database import TrackerDB

logger = logging.getLogger("intelligent_tracker.lifecycle")


def _snapshot_pool_streams(pool: Any) -> Dict[str, Any]:
    """Return a thread-safe shallow copy of ``pool.streams``."""
    if pool is None:
        return {}
    lock = getattr(pool, "_lock", None)
    if lock is not None and hasattr(lock, "__enter__"):
        with lock:
            return dict(getattr(pool, "streams", None) or {})
    return dict(getattr(pool, "streams", None) or {})


def _get_or_init_process(cached: Optional[psutil.Process]) -> tuple[psutil.Process, psutil.Process]:
    """Return a primed psutil.Process handle, initializing and priming on first call."""
    if cached is not None:
        return cached, cached
    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)
    return proc, proc


class StreamLifecycleManager:
    """
    Central orchestrator for stream lifecycles, background threads,
    resource telemetry logging, and administrative eviction controls.
    """

    def __init__(
        self,
        db: Optional[TrackerDB] = None,
        camera_pool: Optional[Any] = None,
        sample_interval: float = 15.0,
        autostart_sampler: bool = True,
    ):
        self.db = db
        self.camera_pool = camera_pool
        self.sample_interval = float(sample_interval)
        self._lock = threading.RLock()
        self._running = False
        self._stop_event = threading.Event()
        self._sampler_thread: Optional[threading.Thread] = None
        self._process: Optional[psutil.Process] = None
        try:
            self._process = psutil.Process(os.getpid())
            self._process.cpu_percent(interval=None)
        except Exception:
            self._process = None

        if autostart_sampler:
            self.start_sampler()

    def set_camera_pool(self, camera_pool: Any):
        """Bind or update the CameraPool instance."""
        with self._lock:
            self.camera_pool = camera_pool

    def start_sampler(self):
        """Start the background telemetry sampling daemon thread."""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_event.clear()
            self._sampler_thread = threading.Thread(
                target=self._sampler_worker,
                name="LifecycleTelemetrySampler",
                daemon=True,
            )
            self._sampler_thread.start()
            logger.info("LifecycleTelemetrySampler daemon started (interval=%.1fs)", self.sample_interval)

    def stop_sampler(self):
        """Stop the background telemetry sampling daemon cleanly without holding lock across join."""
        with self._lock:
            self._running = False
            self._stop_event.set()
            thread = self._sampler_thread
            self._sampler_thread = None
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _sampler_worker(self):
        """Periodic background thread that samples CPU, RAM, and stream states into SQLite."""
        while self._running and not self._stop_event.is_set():
            try:
                self.record_sample()
            except Exception as e:
                logger.debug("Telemetry sample error: %s", e)

            # Interruptible event wait for instant shutdown (<10ms)
            if self._stop_event.wait(timeout=self.sample_interval):
                break

    def record_sample(self) -> Optional[int]:
        """Sample current hardware and stream pool status and persist to TrackerDB."""
        if not self.db:
            return None

        try:
            self._process, process = _get_or_init_process(self._process)
            mem_mb = process.memory_info().rss / (1024 * 1024)
            cpu_pct = process.cpu_percent(interval=None)
        except Exception:
            mem_mb = 0.0
            cpu_pct = 0.0

        active_streams = 0
        hibernating_streams = 0
        total_subscribers = 0

        streams = _snapshot_pool_streams(self.camera_pool)
        with self._lock:
            for sm in streams.values():
                subs = getattr(sm, "subscriber_count", 0)
                total_subscribers += subs
                if sm.is_hibernating or subs == 0:
                    hibernating_streams += 1
                else:
                    active_streams += 1

        return self.db.record_resource_metric(
            cpu_percent=cpu_pct,
            memory_mb=mem_mb,
            active_streams=active_streams,
            hibernating_streams=hibernating_streams,
            total_subscribers=total_subscribers,
        )

    def log_event(
        self,
        camera_id: str,
        event_type: str,
        old_state: Optional[str] = None,
        new_state: Optional[str] = None,
        subscriber_count: int = 0,
        details: Optional[str] = None,
    ) -> Optional[int]:
        """Record an explicit stream lifecycle transition in SQLite audit trail."""
        if not self.db:
            return None
        return self.db.record_lifecycle_event(
            camera_id=camera_id,
            event_type=event_type,
            old_state=old_state,
            new_state=new_state,
            subscriber_count=subscriber_count,
            details=details,
        )

    def evict_subscribers(self, camera_id: str, reason: str = "Admin manual eviction") -> Dict[str, Any]:
        """
        Force-evicts all active subscriber leases for a camera channel,
        forcing immediate deep hibernation to protect server resources.
        """
        streams = _snapshot_pool_streams(self.camera_pool)
        with self._lock:
            if not self.camera_pool or camera_id not in streams:
                return {"success": False, "error": f"Camera stream '{camera_id}' not found"}
            sm = streams[camera_id]

        old_count = getattr(sm, "subscriber_count", 0)
        with sm._subscriber_lock:
            sm._subscribers.clear()
            sm._ws_subscribers.clear()
            reg = getattr(sm, "_subscriber_registry", None)
            if reg is not None and hasattr(reg, "_subscriber_modes"):
                reg._subscriber_modes.clear()

        if hasattr(sm, "_is_hibernating"):
            sm._is_hibernating = True
        if sm.video_source and hasattr(sm.video_source, "pause"):
            sm.video_source.pause()

        self.log_event(
            camera_id=camera_id, event_type="EVICT",
            old_state="ONLINE" if old_count > 0 else "HIBERNATING", new_state="HIBERNATING",
            subscriber_count=0, details=f"{reason} (evicted {old_count} subscribers)",
        )
        return {"success": True, "camera_id": camera_id, "evicted_subscribers": old_count, "new_state": "HIBERNATING"}

    def hibernate_all_idle(self) -> Dict[str, Any]:
        """
        Audits all registered camera streams and forces any idle channel
        (zero active subscribers, not actively recording) into deep hibernation.
        """
        streams = _snapshot_pool_streams(self.camera_pool)
        with self._lock:
            if not self.camera_pool:
                return {"success": False, "hibernated_count": 0, "skipped_recording": []}
            idle_pairs = [(cid, sm) for cid, sm in streams.items() if sm.subscriber_count == 0]

        hibernated: List[str] = []
        skipped_recording: List[str] = []
        for cid, sm in idle_pairs:
            if getattr(sm, "is_recording", False) is True:
                skipped_recording.append(cid)
                continue
            sm._is_hibernating = True
            if sm.video_source and hasattr(sm.video_source, "pause"):
                sm.video_source.pause()
            hibernated.append(cid)
            self.log_event(
                camera_id=cid,
                event_type="HIBERNATE",
                old_state="ONLINE",
                new_state="HIBERNATING",
                subscriber_count=0,
                details="Auto-hibernated idle channel by lifecycle sweep",
            )

        return {
            "success": True,
            "hibernated_count": len(hibernated),
            "channels": hibernated,
            "skipped_recording": skipped_recording,
        }

    def get_diagnostics(self) -> Dict[str, Any]:
        """Compile a comprehensive live diagnostics dictionary of threads and stream states."""
        try:
            self._process, proc = _get_or_init_process(self._process)
            mem_info = proc.memory_info()
            cpu_pct = proc.cpu_percent(interval=None)
            thread_count = proc.num_threads()
        except Exception:
            mem_info = None
            cpu_pct = 0.0
            thread_count = threading.active_count()

        streams_data = []
        streams = _snapshot_pool_streams(self.camera_pool)
        with self._lock:
            has_pool = self.camera_pool is not None
            items = list(streams.items()) if has_pool else []
        for cid, sm in items:
            telemetry = sm.get_latest_telemetry() if hasattr(sm, "get_latest_telemetry") else {}
            subs = getattr(sm, "subscriber_count", 0)
            is_hib = getattr(sm, "is_hibernating", False) or subs == 0
            streams_data.append({
                "camera_id": cid,
                "name": getattr(sm, "name", cid),
                "state": "HIBERNATING" if is_hib else "ACTIVE",
                "fps": round(telemetry.get("fps", 0.0), 1),
                "subscribers": subs,
                "is_running": sm.is_running,
                "video_paused": getattr(sm.video_source, "is_paused", False) if sm.video_source else False,
            })

        return {
            "pid": os.getpid(),
            "cpu_percent": cpu_pct,
            "memory_mb": round(mem_info.rss / (1024 * 1024), 2) if mem_info else 0.0,
            "thread_count": thread_count,
            "total_streams": len(streams_data),
            "active_streams": sum(1 for s in streams_data if s["state"] == "ACTIVE"),
            "hibernating_streams": sum(1 for s in streams_data if s["state"] == "HIBERNATING"),
            "streams": streams_data,
        }

    def get_metrics_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Retrieve historical system telemetry samples."""
        if not self.db:
            return []
        return self.db.get_resource_metrics(limit=limit)

    def get_lifecycle_history(self, camera_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Retrieve historical stream lifecycle events."""
        if not self.db:
            return []
        return self.db.get_lifecycle_events(camera_id=camera_id, limit=limit)

