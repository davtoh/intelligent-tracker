"""SQLite Schema v6/v7: Alert Promotion Rules, Entity Matching & Alert Policy Settings."""

import sqlite3

ALERT_PROMOTION_RULES_DDL = """CREATE TABLE IF NOT EXISTS alert_promotion_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    event_type TEXT NOT NULL DEFAULT '',
    zone_id TEXT NOT NULL DEFAULT '',
    camera_id TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    entity_name TEXT NOT NULL DEFAULT '',
    min_dwell_time REAL DEFAULT NULL,
    target_severity TEXT NOT NULL DEFAULT 'warning',
    promote_to_alert INTEGER NOT NULL DEFAULT 1,
    add_tags TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

ALERT_POLICY_SETTINGS_DDL = """CREATE TABLE IF NOT EXISTS alert_policy_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    dwell_override REAL DEFAULT NULL,
    alert_sensitivity REAL NOT NULL DEFAULT 1.0,
    quiet_hours_json TEXT DEFAULT NULL,
    extra_json TEXT NOT NULL DEFAULT '{}',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);"""

ALERT_RULES_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_alert_promotion_rules_enabled ON alert_promotion_rules(enabled);",
)

_V7_RULE_ALTERS = (
    "ALTER TABLE alert_promotion_rules ADD COLUMN entity_id TEXT NOT NULL DEFAULT '';",
    "ALTER TABLE alert_promotion_rules ADD COLUMN entity_name TEXT NOT NULL DEFAULT '';",
    "ALTER TABLE alert_promotion_rules ADD COLUMN promote_to_alert INTEGER NOT NULL DEFAULT 1;",
)


def _exec_ignore_duplicate_col(cursor: sqlite3.Cursor, sql: str) -> None:
    try:
        cursor.execute(sql)
    except sqlite3.OperationalError:
        pass


def ensure_alert_rules_schema(conn_or_cursor: sqlite3.Connection | sqlite3.Cursor) -> None:
    """Idempotently create SQLite v6/v7 alert promotion rules and policy tables."""
    conn_or_cursor.execute(ALERT_PROMOTION_RULES_DDL)
    conn_or_cursor.execute(ALERT_POLICY_SETTINGS_DDL)
    for stmt in ALERT_RULES_INDEXES:
        conn_or_cursor.execute(stmt)


def _migrate_v6_alert_rules(cursor: sqlite3.Cursor) -> None:
    """Create alert_promotion_rules & alert_policy_settings tables and advance schema to v6."""
    ensure_alert_rules_schema(cursor)
    cursor.execute("PRAGMA user_version = 6;")


def _migrate_v7_alert_promotion_and_is_alert(cursor: sqlite3.Cursor) -> None:
    """Add entity rule columns, promote_to_alert, and timeline is_alert column (v7)."""
    ensure_alert_rules_schema(cursor)
    for stmt in _V7_RULE_ALTERS:
        _exec_ignore_duplicate_col(cursor, stmt)
    _exec_ignore_duplicate_col(
        cursor,
        "ALTER TABLE world_timeline_events ADD COLUMN is_alert INTEGER NOT NULL DEFAULT 1;",
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_world_timeline_unread_alert "
        "ON world_timeline_events(is_alert, is_read);"
    )
    cursor.execute("PRAGMA user_version = 7;")
