"""Alert Promotion SSOT Service: Rule CRUD, Policy Sync, and Offline FTS Wiring."""

from typing import Any

from intelligent_tracker.database import TrackerDB
from intelligent_tracker.events.promotion_engine import (
    AlertPromotionEngine,
    VALID_ALARM_THRESHOLDS,
    normalize_alarm_threshold,
)
from intelligent_tracker.memory.fts_index import EventFTSIndex


def resolve_promotion_engine(request: Any) -> Any:
    """Resolve the active AlertPromotionEngine from app state or CameraPool."""
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    pool = getattr(state, "camera_pool", None)
    engine = getattr(pool, "promotion_engine", None) if pool is not None else None
    if engine is None:
        fts = getattr(state, "event_fts_index", None)
        engine = getattr(fts, "promotion_engine", None) if fts is not None else None
    return engine


def reload_promotion_engine(request: Any) -> None:
    """Reload cached rules and alarm threshold on the active AlertPromotionEngine."""
    engine = resolve_promotion_engine(request)
    if engine is not None and hasattr(engine, "reload"):
        engine.reload()


def sync_policy_to_runtime(request: Any, policy: dict[str, Any]) -> None:
    """Sync updated alert policy settings to the active AlertPromotionEngine & WorldGraph."""
    engine = resolve_promotion_engine(request)
    if engine is not None and hasattr(engine, "sync_policy"):
        engine.sync_policy(policy)
        return
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    pool = getattr(state, "camera_pool", None)
    wg = getattr(pool, "world_graph", None) if pool is not None else getattr(state, "world_graph", None)
    if wg is not None:
        updater = getattr(wg, "update_policy", None) or getattr(wg, "set_policy", None)
        if callable(updater):
            updater(
                dwell_override=policy.get("dwell_override"),
                alert_sensitivity=policy.get("alert_sensitivity"),
                quiet_hours=policy.get("quiet_hours"),
                extra=policy.get("extra"),
            )


def _format_policy_response(policy: dict[str, Any]) -> dict[str, Any]:
    """Ensure top-level alarm_min_severity is present alongside extra."""
    extra = dict(policy.get("extra") or {}) if isinstance(policy.get("extra"), dict) else {}
    threshold = normalize_alarm_threshold(extra.get("alarm_min_severity"))
    extra["alarm_min_severity"] = threshold
    return {**policy, "extra": extra, "alarm_min_severity": threshold}


def create_rule(db: TrackerDB, request: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a new alert promotion rule and reload the runtime promotion engine."""
    rule = db.create_alert_rule(
        name=str(payload.get("name") or ""),
        enabled=bool(payload.get("enabled", True)),
        event_type=str(payload.get("event_type") or ""),
        zone_id=str(payload.get("zone_id") or ""),
        camera_id=str(payload.get("camera_id") or ""),
        category=str(payload.get("category") or ""),
        entity_id=str(payload.get("entity_id") or ""),
        entity_name=str(payload.get("entity_name") or ""),
        min_dwell_time=payload.get("min_dwell_time"),
        target_severity=str(payload.get("target_severity") or "warning"),
        promote_to_alert=bool(payload.get("promote_to_alert", True)),
        add_tags=str(payload.get("add_tags") or ""),
    )
    reload_promotion_engine(request)
    return rule


def update_rule(db: TrackerDB, request: Any, rule_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update an existing alert promotion rule and reload the runtime promotion engine."""
    rule = db.update_alert_rule(rule_id, **updates)
    if rule is not None:
        reload_promotion_engine(request)
    return rule


def delete_rule(db: TrackerDB, request: Any, rule_id: int) -> bool:
    """Delete an alert promotion rule and reload the runtime promotion engine."""
    deleted = db.delete_alert_rule(rule_id)
    if deleted:
        reload_promotion_engine(request)
    return deleted


def get_policy(db: TrackerDB) -> dict[str, Any]:
    """Read singleton alert policy with normalized top-level alarm_min_severity."""
    return _format_policy_response(db.get_alert_policy())


def update_policy(db: TrackerDB, request: Any, updates: dict[str, Any]) -> dict[str, Any]:
    """Persist alert policy updates (including alarm_min_severity) and sync runtime."""
    kwargs: dict[str, Any] = {}
    for key in ("dwell_override", "alert_sensitivity", "quiet_hours"):
        if key in updates:
            kwargs[key] = updates[key]
    extra_updates = dict(updates.get("extra") or {}) if isinstance(updates.get("extra"), dict) else {}
    if "alarm_min_severity" in updates and updates["alarm_min_severity"] is not None:
        raw_thresh = str(updates["alarm_min_severity"]).strip().lower()
        if raw_thresh not in VALID_ALARM_THRESHOLDS:
            raise ValueError(
                f"Invalid alarm_min_severity {updates['alarm_min_severity']!r}; "
                f"expected one of {sorted(VALID_ALARM_THRESHOLDS)}"
            )
        extra_updates["alarm_min_severity"] = raw_thresh
    if extra_updates:
        kwargs["extra"] = extra_updates
    policy = _format_policy_response(db.update_alert_policy(**kwargs))
    sync_policy_to_runtime(request, policy)
    return policy


def create_offline_fts_index(db: TrackerDB) -> EventFTSIndex:
    """Build an offline EventFTSIndex wired to a DB-backed AlertPromotionEngine."""
    engine = AlertPromotionEngine(db=db)
    engine.sync_policy()
    return EventFTSIndex(db=db, auto_attach=False, promotion_engine=engine)
