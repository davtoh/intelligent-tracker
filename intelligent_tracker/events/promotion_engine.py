"""Alert Promotion Rules Engine: Elevates Event Severity & Alert Flag During Write-Through Indexing."""

import logging
import threading
from typing import Any

from intelligent_tracker.repositories._event_filter_sql import (
    SEVERITY_RANK,
    normalize_zone_name,
    split_filter_terms,
)

logger = logging.getLogger(__name__)
VALID_ALARM_THRESHOLDS = frozenset({"info", "warning", "critical", "rules_only"})


def normalize_alarm_threshold(raw: Any) -> str:
    """Normalize alarm_min_severity threshold value, defaulting to ``warning``."""
    val = str(raw or "").strip().lower()
    return val if val in VALID_ALARM_THRESHOLDS else "warning"


def _matches_entity(rule: dict[str, Any], doc: dict[str, Any], meta: dict[str, Any]) -> bool:
    """Check optional entity_id and case-insensitive entity_name rule filters."""
    eid_terms = split_filter_terms(rule.get("entity_id"))
    if eid_terms:
        raw_eid = doc.get("entity_id") if doc.get("entity_id") is not None else meta.get("entity_id")
        if str(raw_eid if raw_eid is not None else "").strip().lower() not in eid_terms:
            return False
    ename_terms = split_filter_terms(rule.get("entity_name"))
    if ename_terms:
        ename_val = str(doc.get("entity_name") or meta.get("entity_name") or "").strip().lower()
        if not ename_val or ename_val not in ename_terms:
            return False
    return True


def _matches_dwell(rule: dict[str, Any], meta: dict[str, Any]) -> bool:
    """Check optional min_dwell_time threshold against event metadata."""
    min_dwell = rule.get("min_dwell_time")
    if min_dwell is None:
        return True
    raw_dwell = meta.get("dwell_time")
    if raw_dwell is None:
        return False
    try:
        return float(raw_dwell) >= float(min_dwell)
    except (TypeError, ValueError):
        return False


def _rule_matches_doc(rule: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Return True if a single enabled promotion rule matches the event document."""
    if not rule.get("enabled", True):
        return False
    ev_terms = split_filter_terms(rule.get("event_type"))
    if ev_terms and not any(t in str(doc.get("event_type") or "").strip().lower() for t in ev_terms):
        return False
    zone_terms = [normalize_zone_name(t).lower() for t in split_filter_terms(rule.get("zone_id"))]
    if zone_terms:
        zone_val = normalize_zone_name(doc.get("zone_id")).lower()
        if not zone_val or not any(t in zone_val for t in zone_terms if t):
            return False
    cam_terms = split_filter_terms(rule.get("camera_id"))
    if cam_terms and str(doc.get("camera_id") or "").strip().lower() not in cam_terms:
        return False
    raw_meta = doc.get("metadata")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    cat_terms = split_filter_terms(rule.get("category"))
    if cat_terms and str(doc.get("category") or meta.get("category") or "").strip().lower() not in cat_terms:
        return False
    return _matches_entity(rule, doc, meta) and _matches_dwell(rule, meta)


def _merge_tags(existing_tags: str, additions: list[str]) -> str:
    """Append deduplicated tags preserving original order."""
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in existing_tags.split(",") + additions:
        tok = raw.strip()
        if not tok:
            continue
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            ordered.append(tok)
    return ",".join(ordered)


def _select_best_promotion(
    matched: list[dict[str, Any]], orig_rank: int, cur_sev: str
) -> tuple[int, str, dict[str, Any] | None, list[str], bool]:
    """Compute highest target severity, winning rule, extra tags, and rule-based alert flag."""
    best_rank = orig_rank
    best_sev = cur_sev if cur_sev in SEVERITY_RANK else "info"
    winning_rule: dict[str, Any] | None = None
    extra_tags: list[str] = ["promoted"]
    rule_triggers_alert = False
    for rule in matched:
        if bool(rule.get("promote_to_alert", True)):
            rule_triggers_alert = True
        target = str(rule.get("target_severity") or "warning").strip().lower()
        rank = SEVERITY_RANK.get(target, 0)
        if rank > best_rank:
            best_rank = rank
            best_sev = target
            winning_rule = rule
        raw_add = str(rule.get("add_tags") or "")
        extra_tags.extend(t.strip() for t in raw_add.split(",") if t.strip())
    return best_rank, best_sev, winning_rule, extra_tags, rule_triggers_alert


def _compute_is_alert(best_rank: int, threshold: str, rule_triggers_alert: bool) -> bool:
    """Determine whether an event qualifies as a Security Alert."""
    if rule_triggers_alert:
        return True
    if threshold == "rules_only":
        return False
    return best_rank >= SEVERITY_RANK.get(threshold, 1)


class AlertPromotionEngine:
    """Evaluates DB-backed alert promotion rules and syncs WorldGraph policy settings."""

    def __init__(self, db: Any = None, world_graph: Any = None) -> None:
        self._db = db
        self._world_graph = world_graph
        self._lock = threading.RLock()
        self._rules: list[dict[str, Any]] = []
        self._alarm_min_severity: str = "warning"
        self.reload()

    def _read_alarm_threshold(self) -> str:
        if self._db is None or getattr(self._db, "_closed", False) or not hasattr(self._db, "get_alert_policy"):
            return self._alarm_min_severity
        try:
            pol = self._db.get_alert_policy() or {}
            raw_extra = pol.get("extra")
            extra: dict[str, Any] = raw_extra if isinstance(raw_extra, dict) else {}
            return normalize_alarm_threshold(extra.get("alarm_min_severity"))
        except Exception as exc:
            logger.debug("AlertPromotionEngine policy read skipped: %s", exc)
            return self._alarm_min_severity

    def reload(self) -> list[dict[str, Any]]:
        """Reload enabled alert promotion rules and alarm threshold from TrackerDB."""
        rules: list[dict[str, Any]] = []
        if self._db is not None and not getattr(self._db, "_closed", False) and hasattr(self._db, "list_alert_rules"):
            try:
                rules = list(self._db.list_alert_rules(enabled_only=True))
            except Exception as exc:
                logger.debug("AlertPromotionEngine.reload skipped: %s", exc)
        threshold = self._read_alarm_threshold()
        with self._lock:
            self._rules = rules
            self._alarm_min_severity = threshold
            return list(self._rules)

    def get_rules(self) -> list[dict[str, Any]]:
        """Return a snapshot of cached enabled rules."""
        with self._lock:
            return list(self._rules)

    def get_alarm_min_severity(self) -> str:
        """Return the cached alarm_min_severity threshold."""
        with self._lock:
            return self._alarm_min_severity

    def sync_policy(self, policy: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Load persisted alert policy (if needed) and push updates to WorldGraph."""
        resolved = policy
        if resolved is None and self._db is not None and not getattr(self._db, "_closed", False):
            if hasattr(self._db, "get_alert_policy"):
                try:
                    resolved = self._db.get_alert_policy()
                except Exception as exc:
                    logger.debug("AlertPromotionEngine.sync_policy read failed: %s", exc)
        if resolved is None:
            return None
        raw_extra = resolved.get("extra")
        extra: dict[str, Any] = raw_extra if isinstance(raw_extra, dict) else {}
        with self._lock:
            self._alarm_min_severity = normalize_alarm_threshold(extra.get("alarm_min_severity"))
        wg = self._world_graph
        if wg is not None:
            updater = getattr(wg, "update_policy", None) or getattr(wg, "set_policy", None)
            if callable(updater):
                updates = {k: resolved[k] for k in ("dwell_override", "alert_sensitivity", "quiet_hours", "extra") if k in resolved}
                if updates:
                    try:
                        updater(**updates)
                    except Exception as exc:
                        logger.warning("AlertPromotionEngine failed syncing WorldGraph policy: %s", exc)
        return resolved

    def evaluate(self, doc: dict[str, Any]) -> dict[str, Any]:
        """Evaluate cached rules & alarm threshold; upgrade severity (never downgrade) and set is_alert."""
        with self._lock:
            rules = list(self._rules)
            threshold = self._alarm_min_severity

        meta = dict(doc.get("metadata") or {}) if isinstance(doc.get("metadata"), dict) else {}
        cur_sev = str(meta.get("severity") or doc.get("severity") or "info").strip().lower()
        orig_rank = SEVERITY_RANK.get(cur_sev, 0)
        matched = [r for r in rules if _rule_matches_doc(r, doc)] if rules else []

        if not matched:
            updated = dict(doc)
            updated["is_alert"] = _compute_is_alert(orig_rank, threshold, False)
            return updated

        best_rank, best_sev, winning_rule, extra_tags, rule_alert = _select_best_promotion(matched, orig_rank, cur_sev)
        is_alert = _compute_is_alert(best_rank, threshold, rule_alert)
        updated = dict(doc)
        updated["is_alert"] = is_alert

        if winning_rule is None or best_rank <= orig_rank:
            return updated

        meta["severity"] = best_sev
        meta["promoted_by_rule"] = str(winning_rule.get("name") or "")
        meta["promoted_by_rule_id"] = int(winning_rule["id"]) if winning_rule.get("id") is not None else None
        extra_tags.append(best_sev)
        updated["severity"] = best_sev
        updated["metadata"] = meta
        updated["tags"] = _merge_tags(str(doc.get("tags") or ""), extra_tags)
        return updated
