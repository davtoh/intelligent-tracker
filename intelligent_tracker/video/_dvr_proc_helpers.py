"""FFmpeg subprocess pipe draining and non-deadlocking shutdown helpers (ADR-24, AUD-25)."""

import subprocess
import threading
from typing import Any


def drain_pipe(pipe: Any) -> None:
    """Drain a subprocess pipe until EOF to prevent 64KB OS buffer deadlocks."""
    if pipe is None:
        return
    try:
        while pipe.read(4096):
            pass
    except Exception:
        pass
    finally:
        try:
            if not pipe.closed:
                pipe.close()
        except Exception:
            pass


def close_pipe_quietly(pipe: Any) -> None:
    """Close a subprocess pipe ignoring OSError when already closed or broken."""
    if pipe is not None and not getattr(pipe, "closed", True):
        try:
            pipe.close()
        except OSError:
            pass


def _try_terminate_proc(proc: subprocess.Popen[bytes], wait_grace_s: float) -> None:
    """Wait gracefully if requested, else terminate and kill to unblock stalled pipes."""
    if wait_grace_s > 0.0:
        try:
            proc.wait(timeout=wait_grace_s)
            return
        except subprocess.TimeoutExpired:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
        return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        return
    try:
        proc.kill()
        proc.wait(timeout=2.0)
    except (subprocess.TimeoutExpired, OSError):
        pass


def stop_ffmpeg_process(
    proc: subprocess.Popen[bytes] | None,
    stderr_thread: threading.Thread | None,
    io_lock: Any = None,
) -> None:
    """Close stdin without deadlocking on a stalled writer; terminate/kill first if busy."""
    if proc is not None:
        acquired = (io_lock is None) or bool(io_lock.acquire(timeout=0.2))
        if acquired:
            try:
                close_pipe_quietly(proc.stdin)
            finally:
                if io_lock is not None:
                    io_lock.release()
            _try_terminate_proc(proc, wait_grace_s=15.0)
        else:
            _try_terminate_proc(proc, wait_grace_s=0.0)
            if io_lock.acquire(timeout=1.0):
                try:
                    close_pipe_quietly(proc.stdin)
                finally:
                    io_lock.release()
            else:
                close_pipe_quietly(proc.stdin)
        close_pipe_quietly(proc.stderr)
    if stderr_thread is not None and stderr_thread.is_alive():
        stderr_thread.join(timeout=2.0)
