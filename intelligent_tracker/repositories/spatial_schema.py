"""Schema v8 migration for active/inactive spatial zones and tripwires."""

import sqlite3


def migrate_v8_spatial_active(cursor: sqlite3.Cursor) -> None:
    """Idempotently add active flag columns to spatial_zones and spatial_tripwires."""
    for table in ("spatial_zones", "spatial_tripwires"):
        try:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN active INTEGER DEFAULT 1;")
        except sqlite3.OperationalError:
            pass
        cursor.execute(f"UPDATE {table} SET active = 1 WHERE active IS NULL;")
    cursor.execute("PRAGMA user_version = 8;")
