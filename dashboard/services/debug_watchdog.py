#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Lightweight asyncio event-loop stall watchdog for --debug sessions."""

import asyncio
import faulthandler
import hashlib
import json
import logging
from pathlib import Path
import threading
import time
import traceback
from typing import Any, IO, Optional

logger = logging.getLogger("intelligent_tracker.dashboard.debug_watchdog")


def compute_event_fingerprint(
    level: str,
    logger_name: str,
    exc_type: str,
    top_frame: str,
    message: str,
) -> str:
    """Compute a stable 10-char fingerprint grouping identical warnings/errors."""
    norm_msg = " ".join((message or "").split())[:160]
    seed = f"{level}|{logger_name}|{exc_type}|{top_frame}|{norm_msg}"
    return hashlib.sha1(seed.encode("utf-8", errors="replace")).hexdigest()[:10]


def extract_frames_from_exc(exc_info: Any) -> tuple[str, list[str], str]:
    """Return (exc_type, top_frames, full_traceback) from a sys.exc_info tuple."""
    if not exc_info or not exc_info[0]:
        return "", [], ""
    exc_type = getattr(exc_info[0], "__name__", str(exc_info[0]))
    tb_obj = exc_info[2]
    frames: list[str] = []
    if tb_obj is not None:
        for frame in traceback.extract_tb(tb_obj)[-4:]:
            frames.append(f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}")
    full_tb = "".join(traceback.format_exception(*exc_info))
    return exc_type, frames, full_tb


class StructuredJsonlHandler(logging.Handler):
    """Logging handler writing WARNING+ events with persistent handle and burst throttling."""

    def __init__(
        self,
        jsonl_path: Path,
        level: int = logging.WARNING,
        *,
        burst_window_s: float = 2.0,
        burst_limit: int = 10,
    ) -> None:
        super().__init__(level=level)
        self.jsonl_path = Path(jsonl_path)
        self._write_lock = threading.Lock()
        self._fh: Optional[IO[str]] = None
        self._burst_window_s = max(0.0, float(burst_window_s))
        self._burst_limit = max(1, int(burst_limit))
        self._fp_window: dict[str, tuple[float, int]] = {}
        self.dropped_count: int = 0

    def _allow_fingerprint(self, fp: str) -> bool:
        """Throttle runaway bursts of identical fingerprints within burst_window_s."""
        if self._burst_window_s <= 0.0:
            return True
        now_mono = time.monotonic()
        win_start, count = self._fp_window.get(fp, (now_mono, 0))
        if (now_mono - win_start) >= self._burst_window_s:
            win_start, count = now_mono, 0
        if count >= self._burst_limit:
            self.dropped_count += 1
            return False
        self._fp_window[fp] = (win_start, count + 1)
        if len(self._fp_window) > 512:
            self._fp_window = {
                k: v for k, v in self._fp_window.items()
                if (now_mono - v[0]) < self._burst_window_s
            }
        return True

    def _write_line_unlocked(self, line: str) -> None:
        """Lazily open persistent handle and append one JSONL line (caller holds _write_lock)."""
        if self._fh is None or self._fh.closed:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.jsonl_path, "a", encoding="utf-8")
        self._fh.write(line + "\n")
        self._fh.flush()

    def emit(self, record: logging.LogRecord) -> None:
        """Format and append log record without raising into application threads."""
        try:
            msg = record.getMessage()
            exc_type, frames, full_tb = extract_frames_from_exc(record.exc_info)
            top_frame = frames[-1] if frames else f"{record.filename}:{record.lineno}"
            fp = compute_event_fingerprint(record.levelname, record.name, exc_type, top_frame, msg)
            payload = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
                "epoch": round(record.created, 3),
                "level": record.levelname,
                "logger": record.name,
                "fingerprint": fp,
                "exc_type": exc_type,
                "message": msg[:500],
                "top_frames": frames,
                "traceback": full_tb[-3000:] if full_tb else "",
                "http_method": getattr(record, "http_method", ""),
                "http_path": getattr(record, "http_path", ""),
            }
            line = json.dumps(payload, ensure_ascii=False)
            with self._write_lock:
                if not self._allow_fingerprint(fp):
                    return
                self._write_line_unlocked(line)
        except Exception:
            pass

    def close(self) -> None:
        """Close the persistent JSONL handle cleanly."""
        with self._write_lock:
            if self._fh is not None and not self._fh.closed:
                try:
                    self._fh.close()
                except Exception:
                    pass
            self._fh = None
        super().close()


class EventLoopStallWatchdog:
    """Probes an asyncio event loop and logs throttled traceback dumps on stalls."""

    def __init__(
        self,
        fault_log_path: Path,
        *,
        loop: Optional[asyncio.AbstractEventLoop] = None,
        interval_s: float = 1.0,
        stall_threshold_ms: float = 250.0,
        throttle_s: float = 10.0,
    ) -> None:
        self.fault_log_path = Path(fault_log_path)
        self._loop = loop
        self._interval_s = max(0.05, float(interval_s))
        self._stall_threshold_ms = max(10.0, float(stall_threshold_ms))
        self._throttle_s = max(0.0, float(throttle_s))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_dump_mono: Optional[float] = None
        self.stall_count: int = 0
        self.last_stall_ms: float = 0.0

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> bool:
        """Start the background probe thread if a running event loop is available."""
        if self._thread is not None and self._thread.is_alive():
            return True
        if loop is not None:
            self._loop = loop
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="debug-loop-watchdog",
            daemon=True,
        )
        self._thread.start()
        return True

    def signal_stop(self) -> None:
        """Request watchdog shutdown without blocking."""
        self._stop_event.set()

    def join(self, timeout: float = 1.5) -> None:
        """Join the watchdog thread outside locks."""
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    def stop(self, timeout: float = 1.5) -> None:
        """Signal shutdown and join the background thread."""
        self.signal_stop()
        self.join(timeout=timeout)

    def probe_once(self, wait_timeout_s: Optional[float] = None) -> Optional[float]:
        """Schedule a no-op callback on the target loop and measure stall latency in ms."""
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return None
        ack = threading.Event()
        t0 = time.monotonic()
        try:
            loop.call_soon_threadsafe(ack.set)
        except RuntimeError:
            return None
        timeout = wait_timeout_s if wait_timeout_s is not None else max(self._stall_threshold_ms / 1000.0 * 4.0, 1.0)
        signaled = ack.wait(timeout=timeout)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        if not signaled or elapsed_ms >= self._stall_threshold_ms:
            self._record_stall(elapsed_ms, timed_out=not signaled)
        return elapsed_ms

    def _record_stall(self, elapsed_ms: float, *, timed_out: bool) -> None:
        """Record stall metrics and write throttled faulthandler traceback dump."""
        self.stall_count += 1
        self.last_stall_ms = round(elapsed_ms, 1)
        now_mono = time.monotonic()
        if self._last_dump_mono is not None and (now_mono - self._last_dump_mono) < self._throttle_s:
            return
        self._last_dump_mono = now_mono
        status = "timeout" if timed_out else "slow"
        logger.warning(
            "Event loop stall detected (%s: %.1f ms >= %.1f ms)",
            status, elapsed_ms, self._stall_threshold_ms,
        )
        try:
            self.fault_log_path.parent.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y-%m-%dT%H:%M:%S")
            with open(self.fault_log_path, "a", encoding="utf-8") as fh:
                fh.write(f"\n=== EventLoopStallWatchdog [{ts}] {status} {elapsed_ms:.1f}ms ===\n")
                faulthandler.dump_traceback(file=fh, all_threads=True)
                fh.flush()
        except Exception:
            pass

    def _run_loop(self) -> None:
        """Periodically probe the event loop until stop_event is signaled."""
        while not self._stop_event.wait(timeout=self._interval_s):
            if self._stop_event.is_set():
                break
            self.probe_once()
