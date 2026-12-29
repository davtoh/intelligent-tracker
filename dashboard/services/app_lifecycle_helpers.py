#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Intelligent Tracker - Dashboard Application Lifecycle Helpers.

Provides deterministic rollback helpers for partial startup failures
so SQLite TrackerDB handles and EventBus/StreamManager threads never leak
across failed initialization attempts (TRC-018).
"""

import logging
from typing import Any

logger = logging.getLogger("intelligent_tracker.dashboard.lifecycle")


def teardown_partial_runtime(
    pool: Any = None,
    db: Any = None,
    lifecycle_mgr: Any = None,
) -> None:
    """Release partially initialized dashboard resources on startup error.

    Each resource is torn down independently so a secondary cleanup error
    cannot prevent SQLite file handles from closing on Windows.
    """
    if lifecycle_mgr is not None and hasattr(lifecycle_mgr, "stop_sampler"):
        try:
            lifecycle_mgr.stop_sampler()
        except Exception as exc:
            logger.debug("Partial teardown lifecycle_mgr.stop_sampler error: %s", exc)
    if pool is not None and hasattr(pool, "stop_all"):
        try:
            pool.stop_all()
        except Exception as exc:
            logger.debug("Partial teardown pool.stop_all error: %s", exc)
    if db is not None and hasattr(db, "close"):
        try:
            db.close()
        except Exception as exc:
            logger.debug("Partial teardown db.close error: %s", exc)


def teardown_pool_resources(pool: Any, parallel: bool = True) -> None:
    """Stop coordinator streams and release EventFTSIndex, EventBus, and TrackerDB idempotently."""
    coordinator = getattr(pool, "_coordinator", None)
    if coordinator is not None:
        try:
            coordinator.stop_all(parallel=parallel)
        except Exception as exc:
            logger.debug("Error stopping coordinator during CameraPool teardown: %s", exc)
    fts = getattr(pool, "event_fts_index", None)
    if fts is not None:
        try:
            fts.detach()
        except Exception as exc:
            logger.debug("Error detaching EventFTSIndex during CameraPool teardown: %s", exc)
        finally:
            pool.event_fts_index = None
    bus = getattr(pool, "event_bus", None)
    if bus is not None:
        try:
            bus.stop(timeout=0.2)
        except Exception as exc:
            logger.debug("Error stopping EventBus during CameraPool teardown: %s", exc)
        finally:
            pool.event_bus = None
    db = getattr(pool, "_db", None)
    if db is not None:
        try:
            db.close()
        except Exception as exc:
            logger.debug("Error closing TrackerDB during CameraPool teardown: %s", exc)
        finally:
            pool._db = None


def wire_pool_scenarios(pool: Any, scen_mgr: Any) -> None:
    """Attach ScenarioManager topology and overlays to CameraPool and active streams."""
    from dashboard.services.camera_pool_queries import snapshot_pool_streams

    if getattr(pool, "handoff_coordinator", None) is not None:
        pool.handoff_coordinator.topology = scen_mgr.topology
        pool.handoff_coordinator.transition_registry = scen_mgr.world_transitions
    if getattr(pool, "_coordinator", None) is not None:
        pool._coordinator.scenario_manager = scen_mgr
    for sm in snapshot_pool_streams(pool).values():
        scen_mgr.apply_to_stream_manager(sm)


def run_startup_gallery_reembed(db: Any) -> None:
    """Run best-effort startup Re-ID gallery re-embedding without failing boot."""
    try:
        from intelligent_tracker.reid.gallery_reembed import reembed_mismatched_signatures

        reembed_mismatched_signatures(db)
    except Exception as exc:
        logger.warning("Startup gallery re-embed check skipped: %s", exc)


def start_hardware_watcher(application: Any, pool: Any) -> None:
    """Start non-blocking HardwareWatcher and RtspRecoveryWatcher on ``app.state``."""
    from dashboard.services.hardware_watcher import HardwareWatcher
    from dashboard.services.rtsp_recovery_watcher import RtspRecoveryWatcher

    watcher = HardwareWatcher(pool)
    watcher.start()
    application.state.hardware_watcher = watcher
    rtsp_watcher = RtspRecoveryWatcher(pool)
    rtsp_watcher.start()
    application.state.rtsp_recovery_watcher = rtsp_watcher


def stop_hardware_watcher(application: Any) -> None:
    """Stop HardwareWatcher and RtspRecoveryWatcher before pool teardown."""
    for attr in ("rtsp_recovery_watcher", "hardware_watcher"):
        watcher = getattr(application.state, attr, None)
        if watcher is not None:
            watcher.stop()
            setattr(application.state, attr, None)
