"""Post-wipe runtime cache invalidation for in-place SQLite wipes (RA-S8-04).

Synchronizes galleries, RSAC policies, learned-class matchers, replay caches,
EventBus history, unread alert counters, AlertPromotionEngine, ConfidenceEngine,
and dynamic WorldGraph nodes after ``wipe_custom_data(['db'], ...)`` commits.
"""

import logging
from pathlib import Path
from typing import Any

from dashboard.services.camera_pool_queries import snapshot_pool_streams
from dashboard.services.stream_telemetry import invalidate_unread_alert_cache
from dashboard.services.video_run_relabel_service import invalidate_pool_replay_caches
from intelligent_tracker.repositories.connection import SQLiteConnectionCoordinator

logger = logging.getLogger("intelligent_tracker.admin_wipe")


def _matches_path(candidate: Any, target_norm: str) -> bool:
    cand_path = getattr(candidate, "db_path", None) if candidate is not None else None
    if not cand_path:
        return False
    return SQLiteConnectionCoordinator.normalize_path(str(cand_path)) == target_norm


def _matches_runtime_db(target_path: Path, deps: Any) -> bool:
    """Return True when target_path matches an active runtime TrackerDB singleton."""
    target_norm = SQLiteConnectionCoordinator.normalize_path(str(target_path))
    if target_norm is None:
        return False
    pool = getattr(deps, "_camera_pool", None)
    primary = getattr(pool, "primary_stream", None) if pool is not None else None
    mgr = getattr(deps, "_stream_manager", None)
    for cand in (
        getattr(deps, "_db", None),
        getattr(primary, "db", None) if primary is not None else None,
        getattr(mgr, "db", None) if mgr is not None else None,
    ):
        if _matches_path(cand, target_norm):
            return True
    return False


def _reload_galleries_and_matchers(pool: Any, mgr: Any) -> int:
    reloaded = 0
    if pool is not None:
        if callable(getattr(pool, "reload_all_galleries", None)):
            pool.reload_all_galleries()
            reloaded += 1
        for sm in snapshot_pool_streams(pool).values():
            lcm = getattr(sm, "learned_class_matcher", None)
            if lcm is not None and callable(getattr(lcm, "reload", None)):
                lcm.reload()
                reloaded += 1
        return reloaded
    if mgr is not None:
        for attr, method in (
            ("gallery_matcher", "reload_gallery"),
            ("rsac_manager", "reload"),
            ("learned_class_matcher", "reload"),
        ):
            target = getattr(mgr, attr, None)
            fn = getattr(target, method, None) if target is not None else None
            if callable(fn):
                fn()
                reloaded += 1
    return reloaded


def _clear_confidence_engine(engine: Any) -> int:
    if engine is None:
        return 0
    reset_fn = getattr(engine, "reset", None) or getattr(engine, "clear", None)
    if callable(reset_fn):
        reset_fn()
        return 1
    lock = getattr(engine, "_lock", None)
    states = getattr(engine, "_states", None)
    last_persisted = getattr(engine, "_last_persisted", None)
    if lock is None or not isinstance(states, dict):
        return 0
    with lock:
        cleared = len(states)
        states.clear()
        if isinstance(last_persisted, dict):
            last_persisted.clear()
    return cleared


def _clear_world_graph_dynamic_state(world_graph: Any) -> int:
    """Clear DB-backed dynamic WorldGraph state while preserving camera nodes and policy."""
    if world_graph is None:
        return 0
    lock = getattr(world_graph, "_lock", None)
    if lock is None:
        return 0
    cleared = 0
    with lock:
        for attr in ("_entities", "_zones", "_tripwires", "_transitions"):
            reg = getattr(world_graph, attr, None)
            if isinstance(reg, dict):
                cleared += len(reg)
                reg.clear()
        edges_reg = getattr(world_graph, "_edges", None)
        edges_map = getattr(edges_reg, "_edges", None) if edges_reg is not None else None
        if isinstance(edges_map, dict):
            cleared += len(edges_map)
            edges_map.clear()
        cameras = getattr(world_graph, "_cameras", None)
        if isinstance(cameras, dict):
            for cam in cameras.values():
                for child_attr in ("zone_ids", "tripwire_ids"):
                    children = getattr(cam, child_attr, None)
                    if isinstance(children, (list, set)):
                        children.clear()
    return cleared


def _dedupe_objects(candidates: list[Any]) -> list[Any]:
    seen: set[int] = set()
    unique: list[Any] = []
    for obj in candidates:
        if obj is not None and id(obj) not in seen:
            seen.add(id(obj))
            unique.append(obj)
    return unique


def _run_safely(label: str, fn: Any, default: int = 0) -> int:
    try:
        return int(fn())
    except Exception as exc:
        logger.warning("Post-wipe invalidation step '%s' failed: %s", label, exc)
        return default


def _clear_unread_alert_cache() -> int:
    invalidate_unread_alert_cache()
    return 1


def _clear_event_and_world_state(
    pool: Any, primary: Any, mgr: Any, deps: Any, globals_match: bool,
) -> dict[str, int]:
    buses = _dedupe_objects([
        getattr(pool, "event_bus", None),
        getattr(primary, "event_bus", None),
        getattr(mgr, "event_bus", None),
    ])
    engines = _dedupe_objects([
        getattr(pool, "confidence_engine", None),
        getattr(primary, "confidence_engine", None),
        getattr(mgr, "confidence_engine", None),
        getattr(deps, "_confidence_engine", None) if globals_match else None,
    ])
    graphs = _dedupe_objects([
        getattr(pool, "world_graph", None),
        getattr(primary, "world_graph", None),
        getattr(mgr, "world_graph", None),
    ])
    out = {
        "event_buses": _run_safely(
            "event_bus",
            lambda: sum(1 for b in buses if callable(getattr(b, "clear_history", None)) and (b.clear_history() or True)),
        ),
        "confidence_entries": _run_safely("confidence_engine", lambda: sum(_clear_confidence_engine(eng) for eng in engines)),
        "world_nodes": _run_safely("world_graph", lambda: sum(_clear_world_graph_dynamic_state(wg) for wg in graphs)),
    }
    promo = getattr(pool, "promotion_engine", None)
    if promo is not None and callable(getattr(promo, "reload", None)):
        out["promotion_engine"] = _run_safely("promotion_engine", lambda: (promo.reload() is not None) or 1)
    return out


def invalidate_runtime_after_db_wipe(
    target_path: Path, *, explicit_pool: Any = None,
) -> dict[str, int]:
    """Invalidate galleries, replay caches, alert buffers, confidence, and world state."""
    import dashboard.dependencies as _deps

    globals_match = _matches_runtime_db(target_path, _deps)
    if explicit_pool is None and not globals_match:
        return {}
    pool = explicit_pool if explicit_pool is not None else getattr(_deps, "_camera_pool", None)
    mgr = getattr(_deps, "_stream_manager", None) if globals_match else None
    primary = getattr(pool, "primary_stream", None) if pool is not None else None
    summary = {
        "galleries": _run_safely("galleries", lambda: _reload_galleries_and_matchers(pool, mgr)),
        "replay_caches": _run_safely("replay_caches", lambda: invalidate_pool_replay_caches(pool)),
    }
    _run_safely("unread_alert_cache", _clear_unread_alert_cache)
    summary.update(_clear_event_and_world_state(pool, primary, mgr, _deps, globals_match))
    return summary
