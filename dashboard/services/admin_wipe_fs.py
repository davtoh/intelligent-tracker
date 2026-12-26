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


def _record_scope_error(
    path: Path,
    exc: OSError,
    failed_paths: set[str],
    errors: list[str],
    stop_at: Path | None = None,
    failed_dirs: set[Path] | None = None,
) -> None:
    key = str(path)
    if key not in failed_paths:
        failed_paths.add(key)
        errors.append(f"{path}: {exc}")
    if stop_at is not None and failed_dirs is not None:
        _mark_ancestor_dirs(path, stop_at, failed_dirs)


def _wipe_symlink_root(scope: str, target: Path, *, recreate: bool) -> dict[str, Any]:
    """Remove a symlinked/junctioned scope root without traversing into its target."""
    try:
        _remove_dir_entry(target)
    except OSError as exc:
        return {"scope": scope, "status": "error", "removed_count": 0, "errors": [f"{target}: {exc}"], "deleted_root": False}
    if not recreate:
        return {"scope": scope, "status": "ok", "removed_count": 1, "errors": [], "deleted_root": True}
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"scope": scope, "status": "partial", "removed_count": 1, "errors": [f"{target}: {exc}"], "deleted_root": False}
    return {"scope": scope, "status": "ok", "removed_count": 1, "errors": [], "deleted_root": False}


def _finalize_scope_root(
    target: Path,
    *,
    recreate: bool,
    failed_dirs: set[Path],
    failed_paths: set[str],
    errors: list[str],
) -> bool:
    if recreate:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _record_scope_error(target, exc, failed_paths, errors)
        return False
    if target in failed_dirs or (not target.exists() and not _is_link_or_junction(target)):
        return False
    try:
        _remove_dir_entry(target)
        return not target.exists() and not _is_link_or_junction(target)
    except OSError as exc:
        _record_scope_error(target, exc, failed_paths, errors)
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
                _record_scope_error(fpath, exc, failed_paths, errors, target, failed_dirs)
        for dname in dirs:
            dpath = root_path / dname
            if dpath in failed_dirs:
                continue
            try:
                removed_count += int(_remove_dir_entry(dpath))
            except OSError as exc:
                _record_scope_error(dpath, exc, failed_paths, errors, target, failed_dirs)
    deleted_root = _finalize_scope_root(
        target,
        recreate=recreate,
        failed_dirs=failed_dirs,
        failed_paths=failed_paths,
        errors=errors,
    )
    status = "ok" if not errors else ("partial" if removed_count > 0 else "error")
    return {"scope": scope, "status": status, "removed_count": removed_count, "errors": errors, "deleted_root": deleted_root}
