#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Isolated debug session management, runtime crash capture, and error deduplication."""

from logging.handlers import RotatingFileHandler
from pathlib import Path
import faulthandler
import json
import logging
import os
import threading
import time
from typing import Any, IO, Optional

from dashboard.services.data_reset_service import wipe_debug_session
from dashboard.services.debug_triage import (
    get_issue_context,
    sanitize_breadcrumbs as _sanitize_breadcrumbs,
    sanitize_viewport as _sanitize_viewport,
    summarize_debug_session,
)
from dashboard.services.debug_watchdog import (
    EventLoopStallWatchdog,
    StructuredJsonlHandler,
    compute_event_fingerprint,
    extract_frames_from_exc as _extract_frames_from_exc,
)

_STATE_LOCK = threading.Lock()
_INSTALLED_DIR: Optional[Path] = None
_ATTACHED_HANDLERS: list[logging.Handler] = []
_FAULT_FILE: Optional[IO[str]] = None
_WATCHDOG: Optional[EventLoopStallWatchdog] = None
_NOISY_CONSOLE_LOGGERS = ("watchfiles", "watchfiles.main", "uvicorn.access", "asyncio")

__all__ = [
    "StructuredJsonlHandler",
    "compute_event_fingerprint",
    "get_debug_recordings_dir",
    "get_debug_session_dir",
    "get_issue_context",
    "install_debug_runtime",
    "is_debug_mode",
    "prepare_debug_session_env",
    "record_debug_event",
    "record_user_observation",
    "summarize_debug_session",
    "uninstall_debug_runtime",
]


def _wall_now() -> float:
    """Return current Unix wall-clock epoch timestamp in seconds."""
    return time.time()


def _env_flag(name: str) -> bool:
    """Return True when an environment variable is explicitly truthy."""
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def is_debug_mode() -> bool:
    """Return True when IT_DEBUG_MODE is enabled in the environment."""
    return _env_flag("IT_DEBUG_MODE")


def get_debug_session_dir() -> Path:
    """Resolve the active debug session directory."""
    raw = os.getenv("TRACKER_DEBUG_DIR", "").strip()
    return Path(raw) if raw else Path("data") / "debug_session"


def get_debug_recordings_dir(debug_dir: Optional[Path] = None) -> Path:
    """Resolve the isolated recordings directory under data/debug_session/recordings/ when IT_DEBUG_MODE=1."""
    if debug_dir is not None:
        return Path(debug_dir) / "recordings"
    stored = os.getenv("STORED_RECORDINGS", "").strip()
    if stored:
        return Path(stored)
    if is_debug_mode():
        return get_debug_session_dir() / "recordings"
    videos = os.getenv("TRACKER_VIDEOS_DIR", "").strip()
    return Path(videos) if videos else Path("data") / "videos"


def prepare_debug_session_env(
    debug_dir: Optional[Path] = None,
    *,
    clean: bool = False,
    asyncio_debug: bool = False,
) -> dict[str, str]:
    """Prepare isolated debug directories and export environment variables for server and reloader."""
    target = Path(debug_dir) if debug_dir else get_debug_session_dir()
    if clean:
        wipe_debug_session(target)
    else:
        (target / "crops").mkdir(parents=True, exist_ok=True)
        (target / "reports").mkdir(parents=True, exist_ok=True)
    recordings_dir = target / "recordings"
    recordings_dir.mkdir(parents=True, exist_ok=True)

    env_values = {
        "IT_DEBUG_MODE": "1",
        "TRACKER_DEBUG_DIR": str(target),
        "TRACKER_DB_PATH": str(target / "tracker.db"),
        "TRACKER_DB": str(target / "tracker.db"),
        "CAMERAS_CONFIG_PATH": str(target / "cameras.json"),
        "SCENARIOS_CONFIG_PATH": str(target / "scenarios.yaml"),
        "TRACKER_CROPS_DIR": str(target / "crops"),
        "TRACKER_REPORTS_DIR": str(target / "reports"),
        "TRACKER_VIDEOS_DIR": str(recordings_dir),
        "STORED_RECORDINGS": str(recordings_dir),
        "FRONTIER_DEBUG_OBSERVATIONS": os.environ.get("FRONTIER_DEBUG_OBSERVATIONS") or "1",
    }
    if asyncio_debug or _env_flag("IT_ASYNCIO_DEBUG"):
        env_values["PYTHONASYNCIODEBUG"] = "1"
        env_values["IT_ASYNCIO_DEBUG"] = "1"
    os.environ.update(env_values)
    return env_values


def _append_jsonl(jsonl_path: Path, payload: dict[str, Any], lock: threading.Lock) -> None:
    """Thread-safely append one JSON object line to events.jsonl."""
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False)
    with lock:
        with open(jsonl_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def record_debug_event(
    exc: BaseException,
    *,
    http_method: str = "",
    http_path: str = "",
    debug_dir: Optional[Path] = None,
) -> Optional[str]:
    """Directly record an HTTP/runtime exception into the debug session events.jsonl."""
    target = Path(debug_dir) if debug_dir else get_debug_session_dir()
    exc_info = (type(exc), exc, exc.__traceback__)
    exc_type, frames, full_tb = _extract_frames_from_exc(exc_info)
    msg = str(exc) or exc_type
    top_frame = frames[-1] if frames else ""
    fp = compute_event_fingerprint("ERROR", "dashboard.http", exc_type, top_frame, msg)
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "epoch": round(_wall_now(), 3),
        "level": "ERROR",
        "logger": "dashboard.http",
        "fingerprint": fp,
        "exc_type": exc_type,
        "message": msg[:500],
        "top_frames": frames,
        "traceback": full_tb[-3000:],
        "http_method": http_method,
        "http_path": http_path,
    }
    _append_jsonl(target / "events.jsonl", payload, _STATE_LOCK)
    return fp


def record_user_observation(
    note: str,
    tab: str = "",
    url: str = "",
    breadcrumbs: Optional[list[dict[str, Any]]] = None,
    viewport: Optional[dict[str, Any]] = None,
    debug_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Record a structured user observation with bounded breadcrumbs into events.jsonl."""
    clean_note = " ".join(str(note or "").split())[:1000]
    if not clean_note:
        raise ValueError("Observation note cannot be empty")
    clean_tab = str(tab or "").strip()[:120]
    clean_url = str(url or "").strip()[:500]
    epoch = round(_wall_now(), 3)
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))
    fp = compute_event_fingerprint("OBSERVATION", "dashboard.observation", "", clean_tab, clean_note)
    payload: dict[str, Any] = {
        "ts": ts,
        "epoch": epoch,
        "level": "OBSERVATION",
        "logger": "dashboard.observation",
        "fingerprint": fp,
        "note": clean_note,
        "message": clean_note[:500],
        "tab": clean_tab,
        "url": clean_url,
        "breadcrumbs": _sanitize_breadcrumbs(breadcrumbs, max_items=30),
        "viewport": _sanitize_viewport(viewport),
    }
    target = Path(debug_dir) if debug_dir else get_debug_session_dir()
    _append_jsonl(target / "events.jsonl", payload, _STATE_LOCK)
    return payload


def _configure_debug_loggers(root: logging.Logger, *, verbose_console: bool) -> None:
    """Route DEBUG to file handlers while clamping console handlers to INFO by default."""
    root.setLevel(logging.DEBUG)
    for name in ("intelligent_tracker", "dashboard"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    if verbose_console:
        return
    for handler in list(root.handlers):
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            if handler.level == logging.NOTSET or handler.level < logging.INFO:
                handler.setLevel(logging.INFO)
    for noisy in _NOISY_CONSOLE_LOGGERS:
        logging.getLogger(noisy).setLevel(logging.WARNING)


def install_debug_runtime(debug_dir: Optional[Path] = None, *, loop: Any = None) -> dict[str, Any]:
    """Attach rotating debug.log, structured events.jsonl, faulthandler, and stall watchdog."""
    global _INSTALLED_DIR, _FAULT_FILE, _WATCHDOG
    target = Path(debug_dir) if debug_dir else get_debug_session_dir()
    target.mkdir(parents=True, exist_ok=True)
    prev_wd: Optional[EventLoopStallWatchdog] = None
    with _STATE_LOCK:
        if _INSTALLED_DIR == target and _ATTACHED_HANDLERS:
            return {"debug_dir": str(target), "already_installed": True}
        prev_wd = uninstall_debug_runtime_unlocked()

        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s (%(filename)s:%(lineno)d): %(message)s")
        rot = RotatingFileHandler(target / "debug.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        rot.setLevel(logging.DEBUG)
        rot.setFormatter(fmt)
        jsonl_handler = StructuredJsonlHandler(target / "events.jsonl", level=logging.WARNING)

        root = logging.getLogger()
        _configure_debug_loggers(root, verbose_console=_env_flag("IT_VERBOSE_CONSOLE"))
        root.addHandler(rot)
        root.addHandler(jsonl_handler)
        _ATTACHED_HANDLERS.extend([rot, jsonl_handler])

        _FAULT_FILE = open(target / "faulthandler.log", "a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
        wd = EventLoopStallWatchdog(target / "faulthandler.log", loop=loop)
        if wd.start(loop=loop):
            _WATCHDOG = wd
        _INSTALLED_DIR = target
    if prev_wd is not None:
        prev_wd.join(timeout=1.5)
    return {
        "debug_dir": str(target),
        "debug_log": str(target / "debug.log"),
        "events_jsonl": str(target / "events.jsonl"),
        "faulthandler_log": str(target / "faulthandler.log"),
        "watchdog_active": _WATCHDOG is not None,
    }


def uninstall_debug_runtime_unlocked() -> Optional[EventLoopStallWatchdog]:
    """Detach debug handlers and close faulthandler file (caller holds _STATE_LOCK)."""
    global _INSTALLED_DIR, _FAULT_FILE, _WATCHDOG
    wd = _WATCHDOG
    _WATCHDOG = None
    if wd is not None:
        wd.signal_stop()
    root = logging.getLogger()
    for h in list(_ATTACHED_HANDLERS):
        try:
            root.removeHandler(h)
            h.close()
        except Exception:
            pass
    _ATTACHED_HANDLERS.clear()
    try:
        if faulthandler.is_enabled():
            faulthandler.disable()
    except Exception:
        pass
    if _FAULT_FILE is not None:
        try:
            _FAULT_FILE.close()
        except Exception:
            pass
        _FAULT_FILE = None
    _INSTALLED_DIR = None
    return wd


def uninstall_debug_runtime() -> None:
    """Thread-safely detach debug handlers, stop stall watchdog, and release open log files."""
    with _STATE_LOCK:
        wd = uninstall_debug_runtime_unlocked()
    if wd is not None:
        wd.join(timeout=1.5)
