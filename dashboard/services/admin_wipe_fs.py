"""Resilient single-pass filesystem wipe helpers for AdminDataWipe (RA-S8-05).

Walks target trees bottom-up without calling ``shutil.rmtree`` inside
``os.walk``, handles directory symlinks and NTFS junctions without traversing
their targets, and guards ``mkdir()`` recreation against ``OSError``.
"""

import os
from pathlib import Path
import stat
from typing import Any


def _unlink_with_readonly_retry(file_path: Path) -> None:
    try:
        file_path.unlink()
    except PermissionError:
        if not file_path.is_symlink():
            os.chmod(file_path, stat.S_IWRITE)
        file_path.unlink()


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _remove_dir_entry(dpath: Path) -> bool:
    """Remove a directory symlink/junction or an emptied dir; True if a link was removed."""
    if dpath.is_symlink():
        try:
            dpath.rmdir() if os.name == "nt" else dpath.unlink()
        except OSError:
            if os.name == "nt":
                dpath.unlink()
            else:
                raise
        return True
    is_junction = hasattr(dpath, "is_junction") and dpath.is_junction()
    try:
        dpath.rmdir()
    except FileNotFoundError:
        return False
    except PermissionError:
        if not is_junction:
            os.chmod(dpath, stat.S_IWRITE)
        dpath.rmdir()
    return is_junction


def _mark_ancestor_dirs(path: Path, stop_at: Path, failed_dirs: set[Path]) -> None:
    cur = path.parent
    while cur != stop_at.parent:
        failed_dirs.add(cur)
        if cur == stop_at:
            break
        cur = cur.parent


def _format_error_label(path: Path, scope_root: Path | None, scope: str) -> str:
    if scope_root is not None:
        if path == scope_root:
            return scope or path.name or "target"
        try:
            rel = path.relative_to(scope_root).as_posix()
            if rel and rel != ".":
                return rel
        except ValueError:
            pass
    return path.name or scope or "target"


def _format_os_error(exc: OSError, path: Path, scope_root: Path | None, label: str) -> str:
    if exc.strerror:
        return exc.strerror
    msg = str(exc)
    for raw in (str(path), str(scope_root) if scope_root is not None else ""):
        if raw:
            msg = msg.replace(raw, label)
    return msg or type(exc).__name__


def _format_error_entry(path: Path, exc: OSError, *, scope_root: Path | None = None, scope: str = "") -> str:
    label = _format_error_label(path, scope_root, scope)
    return f"{label}: {_format_os_error(exc, path, scope_root, label)}"


def _record_scope_error(
    path: Path,
    exc: OSError,
    failed_paths: set[str],
    errors: list[str],
    stop_at: Path | None = None,
    failed_dirs: set[Path] | None = None,
    scope: str = "",
) -> None:
    key = str(path)
    if key not in failed_paths:
        failed_paths.add(key)
        errors.append(_format_error_entry(path, exc, scope_root=stop_at, scope=scope))
    if stop_at is not None and failed_dirs is not None:
        _mark_ancestor_dirs(path, stop_at, failed_dirs)


def _wipe_symlink_root(scope: str, target: Path, *, recreate: bool) -> dict[str, Any]:
    """Remove a symlinked/junctioned scope root without traversing into its target."""
    try:
        _remove_dir_entry(target)
    except OSError as exc:
        err = _format_error_entry(target, exc, scope_root=target, scope=scope)
        return {"scope": scope, "status": "error", "removed_count": 0, "errors": [err], "deleted_root": False}
    if not recreate:
        return {"scope": scope, "status": "ok", "removed_count": 1, "errors": [], "deleted_root": True}
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        err = _format_error_entry(target, exc, scope_root=target, scope=scope)
        return {"scope": scope, "status": "partial", "removed_count": 1, "errors": [err], "deleted_root": False}
    return {"scope": scope, "status": "ok", "removed_count": 1, "errors": [], "deleted_root": False}


def _finalize_scope_root(
    target: Path,
    *,
    scope: str,
    recreate: bool,
    failed_dirs: set[Path],
    failed_paths: set[str],
    errors: list[str],
) -> bool:
    if recreate:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _record_scope_error(target, exc, failed_paths, errors, stop_at=target, scope=scope)
        return False
    if target in failed_dirs or (not target.exists() and not _is_link_or_junction(target)):
        return False
    try:
        _remove_dir_entry(target)
        return not target.exists() and not _is_link_or_junction(target)
    except OSError as exc:
        _record_scope_error(target, exc, failed_paths, errors, stop_at=target, scope=scope)
        return False


def wipe_directory_scope(scope: str, target: Path, *, recreate: bool) -> dict[str, Any]:
    """Single-pass resilient directory wipe without double rglob or redundant rmtree calls."""
    if _is_link_or_junction(target):
        return _wipe_symlink_root(scope, target, recreate=recreate)
    if not target.exists():
        return {"scope": scope, "status": "ok", "removed_count": 0, "errors": [], "deleted_root": False}
    removed_count = 0
    errors: list[str] = []
    failed_paths: set[str] = set()
    failed_dirs: set[Path] = set()
    for root, dirs, files in os.walk(target, topdown=False, followlinks=False):
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            try:
                _unlink_with_readonly_retry(fpath)
                removed_count += 1
            except OSError as exc:
                _record_scope_error(fpath, exc, failed_paths, errors, target, failed_dirs, scope=scope)
        for dname in dirs:
            dpath = root_path / dname
            if dpath in failed_dirs:
                continue
            try:
                removed_count += int(_remove_dir_entry(dpath))
            except OSError as exc:
                _record_scope_error(dpath, exc, failed_paths, errors, target, failed_dirs, scope=scope)
    deleted_root = _finalize_scope_root(
        target,
        scope=scope,
        recreate=recreate,
        failed_dirs=failed_dirs,
        failed_paths=failed_paths,
        errors=errors,
    )
    status = "ok" if not errors else ("partial" if removed_count > 0 else "error")
    return {"scope": scope, "status": status, "removed_count": removed_count, "errors": errors, "deleted_root": deleted_root}
