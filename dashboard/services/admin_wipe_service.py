"""Selective, Non-Blocking Admin Data Wipe Service (OBS-167, ADR-24).

Clears only requested scopes without pre-measuring unselected directories, wipes
the SQLite database in-place over an open TrackerDB connection (avoiding Windows
WinError 32 file-in-use locks), and reports structured per-scope results.
"""

from collections.abc import Callable
import errno
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
from typing import Any

from dashboard.services.admin_wipe_invalidation import invalidate_runtime_after_db_wipe
from dashboard.services.data_reset_service import resolve_reset_paths
from dashboard.services.dvr_service import get_dvr_service
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.repositories.connection import SQLiteConnectionCoordinator

logger = logging.getLogger("intelligent_tracker.admin_wipe")

WIPE_SCOPES = frozenset({"db", "crops", "reports", "videos", "dvr", "debug_session"})
_BLOCKING_VIDEO_JOB_TYPES = frozenset({"transcode", "analytics"})


class WipeConflictError(ValueError):
    """Raised when a requested wipe conflicts with active DVR, recording, transcode, or analytics work."""


# Child tables before parents so FK constraints hold cleanly without disabling PRAGMA foreign_keys.
_DOMAIN_TABLES_DELETE_ORDER = (
    "entity_signatures",
    "descriptor_versions",
    "sightings",
    "entity_confidence_state",
    "negative_exemplars",
    "review_decisions",
    "review_queue",
    "learned_class_exemplars",
    "learned_classes",
    "camera_class_overrides",
    "world_timeline_events",
    "video_runs",
    "video_metadata",
    "spatial_zones",
    "spatial_tripwires",
    "spatial_transitions",
    "homography_calibrations",
    "camera_world_poses",
    "rsac_zone_rules",
    "tracker_sync_state",
    "local_whitelist",
    "offline_access_queue",
    "system_resource_metrics",
    "stream_lifecycle_events",
    "alert_promotion_rules",
    "alert_policy_settings",
    "entities",
    "custom_categories",
    "pet_whitelist",
)


def _assert_wipe_scopes_idle(requested: list[str], dvr_service: Any, pool: Any, job_mgr: Any) -> None:
    """Reject wiping DVR/videos while active recordings, transcode, or analytics jobs run."""
    svc = dvr_service if dvr_service is not None else get_dvr_service()
    active_dvr = svc.list_sessions(active_only=True) if hasattr(svc, "list_sessions") else []
    if active_dvr:
        raise WipeConflictError(f"Cannot wipe DVR/videos while {len(active_dvr)} active DVR session(s) are running")
    if "videos" not in requested:
        return
    if pool is None:
        import dashboard.dependencies as _deps
        pool = getattr(_deps, "_camera_pool", None)
    if pool is not None:
        from dashboard.services.camera_pool_queries import snapshot_pool_streams
        if any(getattr(m, "is_recording", False) for m in snapshot_pool_streams(pool).values()):
            raise WipeConflictError("Cannot wipe videos while active camera recording(s) are running")
    if job_mgr is None:
        from dashboard.services.video_jobs_service import get_video_job_manager
        job_mgr = get_video_job_manager()
    if job_mgr is not None and hasattr(job_mgr, "list_jobs"):
        active_types = [
            jtype
            for job in job_mgr.list_jobs(active_only=True)
            if (jtype := str(rt.value if hasattr(rt := getattr(job, "job_type", ""), "value") else rt))
            in _BLOCKING_VIDEO_JOB_TYPES
        ]
        if active_types:
            kinds = "/".join(dict.fromkeys(active_types))
            raise WipeConflictError(f"Cannot wipe videos while active {kinds} job(s) are running")


def _is_db_open(candidate: Any) -> bool:
    return candidate is not None and getattr(candidate, "_conn", None) is not None


def _matches_db_path(candidate: Any, target_path: Path) -> bool:
    cand_path = getattr(candidate, "db_path", None)
    if not cand_path:
        return False
    norm = SQLiteConnectionCoordinator.normalize_path
    cand_norm = norm(str(cand_path))
    target_norm = norm(str(target_path))
    return cand_norm is not None and cand_norm == target_norm


def _resolve_open_db(target_path: Path, explicit_db: Any = None) -> tuple[Any | None, bool]:
    """Return (TrackerDB, owned) matching target_path; opens short-lived handle only if file exists."""
    if _is_db_open(explicit_db):
        if _matches_db_path(explicit_db, target_path):
            return explicit_db, False
        logger.warning("Ignoring mismatched explicit_db %s for target %s", getattr(explicit_db, "db_path", None), target_path)
    import dashboard.dependencies as _deps
    pool = getattr(_deps, "_camera_pool", None)
    primary = getattr(pool, "primary_stream", None) if pool is not None else None
    mgr = getattr(_deps, "_stream_manager", None)
    candidates = (
        getattr(_deps, "_db", None),
        getattr(primary, "db", None) if primary is not None else None,
        getattr(mgr, "db", None) if mgr is not None else None,
    )
    for cand in candidates:
        if _is_db_open(cand) and _matches_db_path(cand, target_path):
            return cand, False
    if target_path.is_file():
        return TrackerDB(str(target_path)), True
    return None, False


def _clear_tables_in_transaction(db: Any, cur: sqlite3.Cursor) -> tuple[int, list[str]]:
    """Delete domain rows inside an open cursor transaction and restore default seed rows."""
    rows = cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    existing = {str(r[0]) for r in rows}
    total_deleted = 0
    cleared: list[str] = []
    for table in _DOMAIN_TABLES_DELETE_ORDER:
        if table not in existing:
            continue
        cur.execute(f'DELETE FROM "{table}"')
        deleted = int(cur.rowcount) if cur.rowcount and cur.rowcount > 0 else 0
        total_deleted += deleted
        cleared.append(table)
    if cleared and "sqlite_sequence" in existing:
        placeholders = ",".join("?" for _ in cleared)
        cur.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({placeholders})", cleared)
    seed_fn = getattr(db, "_seed_default_data", None)
    if callable(seed_fn):
        seed_fn(cur)
    return total_deleted, cleared


def _post_wipe_compact(db: Any, conn: sqlite3.Connection) -> None:
    """Best-effort WAL checkpoint and VACUUM after committing an in-place table wipe."""
    db_path = getattr(db, "db_path", "")
    is_memory = not db_path or SQLiteConnectionCoordinator.is_memory_path(str(db_path))
    if not is_memory:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.Error as exc:
            logger.warning("Post-wipe WAL checkpoint skipped for %s: %s", db_path, exc)
    try:
        conn.execute("VACUUM;")
    except sqlite3.Error as exc:
        logger.warning("Post-wipe VACUUM skipped for %s: %s", db_path, exc)


def _wipe_db_scope(target_path: Path, explicit_db: Any = None) -> dict[str, Any]:
    """Clear all domain SQLite tables in-place without unlinking the active DB file."""
    db, owned = _resolve_open_db(target_path, explicit_db=explicit_db)
    if db is None:
        return {"scope": "db", "status": "ok", "removed_count": 0, "errors": []}
    errors: list[str] = []
    total_deleted = 0
    try:
        with db._lock:
            conn = getattr(db, "_conn", None)
            if conn is None:
                return {"scope": "db", "status": "error", "removed_count": 0, "errors": ["db: connection closed"]}
            cur = conn.cursor()
            try:
                total_deleted, _ = _clear_tables_in_transaction(db, cur)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                errors.append(f"db: {exc}")
                return {"scope": "db", "status": "error", "removed_count": 0, "errors": errors}
            finally:
                cur.close()
            _post_wipe_compact(db, conn)
    finally:
        if owned:
            db.close()
    return {"scope": "db", "status": "ok", "removed_count": total_deleted, "errors": errors}


def _is_not_empty_error(exc: BaseException) -> bool:
    return getattr(exc, "winerror", None) == 145 or getattr(exc, "errno", None) == errno.ENOTEMPTY


def _make_rmtree_onexc(errors: list[str], failed_paths: set[str]) -> Callable[[Any, str, BaseException], None]:
    """Return a Python 3.12+ shutil.rmtree onexc callback that retries read-only files."""
    def _onexc(func: Any, path: str, exc: BaseException) -> None:
        if _is_not_empty_error(exc):
            return
        if isinstance(exc, PermissionError):
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
                return
            except OSError as retry_exc:
                exc = retry_exc
        if path not in failed_paths:
            failed_paths.add(path)
            errors.append(f"{path}: {exc}")
    return _onexc


def _unlink_with_readonly_retry(file_path: Path) -> None:
    try:
        file_path.unlink()
    except PermissionError:
        os.chmod(file_path, stat.S_IWRITE)
        file_path.unlink()


def _mark_ancestor_dirs(path: Path, stop_at: Path, failed_dirs: set[Path]) -> None:
    cur = path.parent
    while cur != stop_at.parent:
        failed_dirs.add(cur)
        if cur == stop_at:
            break
        cur = cur.parent


def _rmtree_resilient(path: Path, onexc: Callable[[Any, str, BaseException], None]) -> None:
    """Invoke shutil.rmtree with Python 3.12+ onexc or 3.10-3.11 onerror fallback."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onexc)
    else:
        shutil.rmtree(path, onerror=lambda fn, p, ei: onexc(fn, p, ei[1]))


def _wipe_directory_scope(scope: str, target: Path, *, recreate: bool) -> dict[str, Any]:
    """Single-pass resilient directory wipe without double rglob measurement."""
    if not target.exists():
        return {"scope": scope, "status": "ok", "removed_count": 0, "errors": [], "deleted_root": False}
    removed_count = 0
    errors: list[str] = []
    failed_paths: set[str] = set()
    failed_dirs: set[Path] = set()
    onexc = _make_rmtree_onexc(errors, failed_paths)

    for root, dirs, files in os.walk(target, topdown=False):
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            try:
                _unlink_with_readonly_retry(fpath)
                removed_count += 1
            except OSError as exc:
                failed_paths.add(str(fpath))
                errors.append(f"{fpath}: {exc}")
                _mark_ancestor_dirs(fpath, target, failed_dirs)
        for dname in dirs:
            dpath = root_path / dname
            if dpath not in failed_dirs and dpath.exists():
                _rmtree_resilient(dpath, onexc)

    deleted_root = False
    if recreate:
        target.mkdir(parents=True, exist_ok=True)
    elif target not in failed_dirs and target.exists():
        _rmtree_resilient(target, onexc)
        deleted_root = not target.exists()

    status = "ok" if not errors else ("partial" if removed_count > 0 else "error")
    return {
        "scope": scope,
        "status": status,
        "removed_count": removed_count,
        "errors": errors,
        "deleted_root": deleted_root,
    }


def _execute_scope(scope: str, paths: Any, explicit_db: Any) -> dict[str, Any]:
    if scope == "db":
        return _wipe_db_scope(paths.db_path, explicit_db=explicit_db)
    dir_map: dict[str, tuple[Path, bool]] = {
        "crops": (paths.crops_dir, True),
        "reports": (paths.reports_dir, True),
        "videos": (paths.videos_dir, True),
        "dvr": (paths.videos_dir / ".dvr", False),
        "debug_session": (paths.debug_dir, False),
    }
    target, recreate = dir_map[scope]
    return _wipe_directory_scope(scope, target, recreate=recreate)


def _validate_wipe_scopes(scopes: list[str], confirm_token: str) -> list[str]:
    if confirm_token != "WIPE":
        raise ValueError("Confirmation token must be exact string 'WIPE'")
    requested = list(dict.fromkeys(str(s).strip().lower() for s in (scopes or []) if str(s).strip()))
    if not requested:
        raise ValueError("At least one wipe scope must be specified")
    invalid = [s for s in requested if s not in WIPE_SCOPES]
    if invalid:
        raise ValueError(f"Invalid wipe scopes: {invalid}. Allowed: {sorted(WIPE_SCOPES)}")
    return requested


def wipe_custom_data(
    scopes: list[str], confirm_token: str, *, base_dir: Path | None = None,
    dvr_service: Any = None, camera_pool: Any = None, video_job_manager: Any = None, db: Any = None,
) -> dict[str, Any]:
    """Selectively wipe requested data scopes when guarded by confirm_token == 'WIPE'."""
    requested = _validate_wipe_scopes(scopes, confirm_token)
    if "dvr" in requested or "videos" in requested:
        _assert_wipe_scopes_idle(requested, dvr_service, camera_pool, video_job_manager)
    paths = resolve_reset_paths(base_dir)
    results, removed, errors = [], [], []
    for scope in requested:
        res = _execute_scope(scope, paths, explicit_db=db)
        deleted_root = bool(res.pop("deleted_root", False))
        results.append(res)
        if res["removed_count"] > 0 or (scope == "dvr" and deleted_root):
            removed.append(scope)
        if scope == "db" and res["status"] == "ok":
            invalidate_runtime_after_db_wipe(paths.db_path, explicit_pool=camera_pool)
        errors.extend(res["errors"])
    status = "ok" if not errors else ("partial" if removed else "error")
    return {"status": status, "scopes": requested, "removed": removed, "errors": errors, "results": results}
