"""Process-wide shared ONNX Runtime InferenceSession pool with bounded thread tuning."""

from collections.abc import Sequence
import contextlib
import os
import threading
from typing import Any

PRIORITY_PROVIDERS: list[str] = [
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "DirectMLExecutionProvider",
    "OpenVINOExecutionProvider",
    "CoreMLExecutionProvider",
    "CPUExecutionProvider",
]

_SessionKey = tuple[str, tuple[str, ...], int, int]

_REGISTRY_LOCK = threading.Lock()
_SESSIONS: dict[_SessionKey, Any] = {}
_KEY_LOCKS: dict[_SessionKey, threading.Lock] = {}
_STATS = {"hits": 0, "misses": 0}


def _parse_positive_int_env(name: str) -> int | None:
    """Parse a positive integer environment variable, returning None if unset or invalid."""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return None
    try:
        val = int(raw)
        return max(1, val)
    except ValueError:
        return None


def resolve_execution_providers(requested: Sequence[str] | str | None = None) -> list[str]:
    """Return prioritized execution providers supported by the local ONNX Runtime."""
    import onnxruntime as ort

    if requested:
        if isinstance(requested, (str, bytes)):
            return [str(requested)]
        return [str(p) for p in requested]
    available = set(ort.get_available_providers())
    providers = [p for p in PRIORITY_PROVIDERS if p in available]
    return providers if providers else ["CPUExecutionProvider"]


def compute_onnx_thread_budget(
    max_concurrent: int | None = None,
    intra_op_num_threads: int | None = None,
    inter_op_num_threads: int | None = None,
) -> tuple[int, int]:
    """Compute bounded (intra_op_num_threads, inter_op_num_threads) for ONNX sessions."""
    cores = max(1, int(os.cpu_count() or 4))
    conc = (
        max(1, int(max_concurrent))
        if max_concurrent is not None
        else max(2, min(8, cores // 2))
    )

    if intra_op_num_threads is not None:
        intra = max(1, int(intra_op_num_threads))
    else:
        env_intra = _parse_positive_int_env("IT_ONNX_INTRA_THREADS")
        intra = env_intra if env_intra is not None else max(1, min(4, cores // conc))

    if inter_op_num_threads is not None:
        inter = max(1, int(inter_op_num_threads))
    else:
        env_inter = _parse_positive_int_env("IT_ONNX_INTER_THREADS")
        inter = env_inter if env_inter is not None else 1

    return intra, inter


def _build_session(model_path: str, providers: list[str], intra: int, inter: int) -> Any:
    """Create a configured ort.InferenceSession with bounded thread pools."""
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.intra_op_num_threads = intra
    opts.inter_op_num_threads = inter
    if any(p in ("DmlExecutionProvider", "DirectMLExecutionProvider") for p in providers):
        opts.enable_mem_pattern = False
    with contextlib.suppress(Exception):
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(model_path, sess_options=opts, providers=providers)


def get_shared_onnx_session(
    model_path: str,
    providers: Sequence[str] | str | None = None,
    intra_op_num_threads: int | None = None,
    inter_op_num_threads: int | None = None,
) -> Any:
    """Return a cached InferenceSession keyed by (abspath, providers, intra, inter).

    Distinct keys construct concurrently without holding the global registry lock;
    identical keys serialize on a per-key lock so each model loads once.
    """
    abspath = os.path.abspath(model_path)
    resolved_providers = resolve_execution_providers(providers)
    intra, inter = compute_onnx_thread_budget(
        intra_op_num_threads=intra_op_num_threads,
        inter_op_num_threads=inter_op_num_threads,
    )
    key: _SessionKey = (abspath, tuple(resolved_providers), intra, inter)

    with _REGISTRY_LOCK:
        cached = _SESSIONS.get(key)
        if cached is not None:
            _STATS["hits"] += 1
            return cached
        key_lock = _KEY_LOCKS.setdefault(key, threading.Lock())

    with key_lock:
        with _REGISTRY_LOCK:
            cached = _SESSIONS.get(key)
            if cached is not None:
                _STATS["hits"] += 1
                return cached

        session = _build_session(abspath, resolved_providers, intra, inter)

        with _REGISTRY_LOCK:
            _SESSIONS[key] = session
            _STATS["misses"] += 1
            return session


def clear_shared_onnx_sessions() -> int:
    """Clear all cached ONNX sessions and reset pool counters."""
    with _REGISTRY_LOCK:
        count = len(_SESSIONS)
        _SESSIONS.clear()
        _KEY_LOCKS.clear()
        _STATS["hits"] = 0
        _STATS["misses"] = 0
        return count


def get_session_pool_stats() -> dict[str, Any]:
    """Return diagnostic counts and active cache keys for the ONNX session pool."""
    with _REGISTRY_LOCK:
        return {
            "cached_sessions": len(_SESSIONS),
            "hits": _STATS["hits"],
            "misses": _STATS["misses"],
            "keys": [
                {
                    "model_path": k[0],
                    "providers": list(k[1]),
                    "intra_op_num_threads": k[2],
                    "inter_op_num_threads": k[3],
                }
                for k in _SESSIONS
            ],
        }


__all__ = [
    "PRIORITY_PROVIDERS",
    "clear_shared_onnx_sessions",
    "compute_onnx_thread_budget",
    "get_session_pool_stats",
    "get_shared_onnx_session",
    "resolve_execution_providers",
]
