#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Diagnostic Trace Bridge & FastAPI Exception Middleware.

Integrates the Universal Runtime Diagnostic Trace Recorder with FastAPI.
Captures unhandled request panics, background thread exceptions, and
records contextual metadata (path, method, client) into .diagnostics/traces/.
"""

import contextvars
import logging
import os
from pathlib import Path
import sys
from typing import Any, Optional

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response
from starlette.websockets import WebSocketDisconnect

logger = logging.getLogger("intelligent_tracker.diagnostic_bridge")

_SKILL = "system-diagnostics"
_CURRENT_RECORDING_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "frontier_recording_id", default=None
)


def _default_workspace_root() -> Path:
    """Return the repository root path independent of current working directory."""
    return Path(__file__).resolve().parents[2]


def _is_active_test_runner() -> bool:
    """Return True only when an actual test runner is executing (ignores numpy's unittest import)."""
    if os.environ.get("DIAGNOSTICS_TRACE_IN_TESTS") == "1":
        return False
    if os.environ.get("IT_TRACE_TEST_MODE", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if "pytest" in sys.modules or "_pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST")):
        return True
    main_mod = sys.modules.get("__main__")
    spec = getattr(main_mod, "__spec__", None)
    spec_name = getattr(spec, "name", "") or ""
    if spec_name == "unittest" or spec_name.startswith("unittest."):
        return True
    main_file = str(getattr(main_mod, "__file__", "") or "").replace("\\", "/").lower()
    if main_file:
        base = Path(main_file).name
        if "/unittest/" in main_file or "/tests/" in main_file or base.startswith("test_") or base.endswith("_test.py"):
            return True
    return False


def get_current_recording_id() -> Optional[str]:
    """Return the validated X-Debug-Recording-Id bound to the current request/WS context."""
    return _CURRENT_RECORDING_ID.get()


def _engine_candidates() -> list[Path]:
    """Return Runtime Parity candidate paths for the system-diagnostics engine."""
    if os.environ.get("IT_DISABLE_EXTERNAL_SKILLS", "").strip().lower() in {"1", "true", "yes"}:
        return []
    here = Path(__file__).resolve()
    roots = list(here.parents)[:4]
    home = Path.home()
    found: list[Path] = []
    if os.environ.get("SYSTEM_DIAGNOSTICS_DIR"):
        found.append(Path(os.environ["SYSTEM_DIAGNOSTICS_DIR"]))
    found += [r / ".claude" / "skills" / _SKILL for r in roots]
    found.append(home / ".claude" / "skills" / _SKILL)
    found += [r.parent / _SKILL for r in roots]
    found += [r / "skills" / _SKILL for r in roots]
    found.append(home / ".gemini" / "config" / "skills" / _SKILL)
    return [c / "scripts" if (c / "scripts").is_dir() else c for c in found]


for _p in _engine_candidates():
    if (_p / "trace_recorder.py").is_file():
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
        break

_recorder_mod: Optional[Any] = None
_obs: Optional[Any] = None

try:
    import trace_recorder as _recorder_mod  # type: ignore
    if _recorder_mod is not None and hasattr(_recorder_mod, "_is_test_runner_active"):
        _recorder_mod._is_test_runner_active = _is_active_test_runner
except ImportError:
    _recorder_mod = None

try:
    import observation_routes as _obs  # type: ignore
except ImportError:
    _obs = None

DIAGNOSTICS_BASE_PATH = "/api/diagnostics"
MAX_BODY_READ = 65537  # contract cap (64 KB) + 1 so oversize bodies still answer 413
MAX_SCREENSHOT_BODY_READ = 8 * 1024 * 1024 + 1  # screenshot cap (8 MiB) + 1 for 413
MAX_BUNDLE_BODY_READ = 8 * 1024 * 1024 + 1  # import bundle cap (8 MiB) + 1 for 413
RECORDING_ID_HEADER = "X-Debug-Recording-Id"
_MAX_RECORDING_ID = 64


def _max_body_read(method: str, rel_path: str) -> int:
    """Allow 8 MiB (+1) for screenshot/attachment uploads and imports; keep all other routes at 64 KB (+1)."""
    path = "/" + str(rel_path or "").strip("/")
    if str(method or "").upper() != "POST":
        return MAX_BODY_READ
    if path == "/observations/import":
        return MAX_BUNDLE_BODY_READ
    parts = path.split("/")
    is_obs_media = len(parts) == 4 and parts[1] == "observations" and parts[2] and parts[3] in ("screenshot", "attachment")
    return MAX_SCREENSHOT_BODY_READ if is_obs_media else MAX_BODY_READ


def _clean_recording_id(value: Any) -> Optional[str]:
    """Return a validated recording id or None (request headers are untrusted input)."""
    text = str(value or "").strip()
    ok = bool(text) and text.isascii() and len(text) <= _MAX_RECORDING_ID and all(c.isalnum() or c in "-_." for c in text)
    return text if ok else None


def init_diagnostic_tracer(workspace_root: Optional[Path] = None) -> bool:
    """Initialize runtime trace recording hooks (skipped when running under a test runner)."""
    if _recorder_mod and hasattr(_recorder_mod, "install_trace_recorder"):
        if workspace_root is None and _is_active_test_runner():
            return False
        ws = (workspace_root or _default_workspace_root()).resolve()
        installed = bool(_recorder_mod.install_trace_recorder(workspace_root=ws))
        if installed:
            logger.info("Initialized Universal Runtime Diagnostic Trace Recorder (%s).", ws)
        return installed
    logger.debug("Runtime Diagnostic Trace Recorder not installed or not discoverable.")
    return False


def capture_runtime_exception(
    exc: BaseException, context: Optional[dict[str, Any]] = None, workspace_root: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """Capture an explicit exception into .diagnostics/trace_catalog.json."""
    if _recorder_mod and hasattr(_recorder_mod, "record_exception"):
        if workspace_root is None and _is_active_test_runner():
            return {"skipped": True, "reason": "test_runner_active"}
        ws = (workspace_root or _default_workspace_root()).resolve()
        return _recorder_mod.record_exception(exc, context=context, workspace_root=ws)
    return None


def get_recent_traces(limit: int = 10, workspace_root: Optional[Path] = None) -> list[dict[str, Any]]:
    """Retrieve recent crash issues from .diagnostics/trace_catalog.json."""
    if _recorder_mod and hasattr(_recorder_mod, "TraceCatalogManager"):
        ws = workspace_root or _default_workspace_root()
        mgr = _recorder_mod.TraceCatalogManager(ws)
        catalog = mgr.load_catalog()
        issues = catalog.get("issues", [])
        return sorted(issues, key=lambda x: x.get("last_seen", ""), reverse=True)[:limit]
    return []


class StaticNoCacheMiddleware:
    """Pure ASGI middleware adding Cache-Control: no-cache to /static/* without buffering /videos/*."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not str(scope.get("path", "")).startswith("/static/"):
            await self.app(scope, receive, send)
            return

        async def _send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", b"no-cache"))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_wrapper)


class DiagnosticTraceMiddleware:
    """Pure ASGI middleware capturing HTTP 5xx responses, unhandled exceptions, and WebSocket errors.

    Copies validated ``X-Debug-Recording-Id`` request headers into both trace context and
    a request-scoped ContextVar (``get_current_recording_id()``) for log correlation.
    """

    def __init__(self, app: Any, workspace_root: Optional[Path] = None) -> None:
        self.app = app
        self.workspace_root = workspace_root

    @staticmethod
    def _build_context(
        scope: dict[str, Any],
        recording_id: Optional[str],
        *,
        is_ws: bool = False,
        status_code: Optional[int] = None,
        handled_5xx: bool = False,
    ) -> dict[str, Any]:
        client = scope.get("client")
        path = str(scope.get("path", "/"))
        ctx: dict[str, Any] = {
            "http_path": path,
            "client_host": str(client[0]) if client else "unknown",
        }
        if is_ws:
            ctx["scope_type"] = "websocket"
            ctx["ws_path"] = path
        else:
            ctx["http_method"] = str(scope.get("method", "GET"))
        if status_code is not None:
            ctx["http_status"] = status_code
        if handled_5xx:
            ctx["handled_5xx"] = True
        if recording_id:
            ctx["recording_id"] = recording_id
        return ctx

    def _record_failure(self, exc: BaseException, context: dict[str, Any], *, is_ws: bool) -> None:
        capture_runtime_exception(exc, context=context, workspace_root=self.workspace_root)
        from dashboard.services.debug_session import is_debug_mode, record_debug_event

        if is_debug_mode():
            method = "WS" if is_ws else str(context.get("http_method", "GET"))
            path = str(context.get("ws_path") if is_ws else context.get("http_path", "/"))
            kind = "WebSocket" if is_ws else "HTTP 500"
            logger.exception("Unhandled %s error on %s %s", kind, method, path, extra={"_diagnostic_traced": True})
            record_debug_event(exc, http_method=method, http_path=path)

    async def _handle_http(self, scope: dict[str, Any], receive: Any, send: Any, recording_id: Optional[str]) -> None:
        response_status = 0

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal response_status
            if message.get("type") == "http.response.start":
                response_status = int(message.get("status", 200))
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        except Exception as exc:
            ctx = self._build_context(scope, recording_id, status_code=500)
            self._record_failure(exc, ctx, is_ws=False)
            raise
        # 503 is the handled "stream/camera offline" contract, not a crash (AUD-12).
        if response_status >= 500 and response_status != 503:
            ctx = self._build_context(scope, recording_id, status_code=response_status, handled_5xx=True)
            err = RuntimeError(f"HTTP {response_status} response on {ctx['http_method']} {ctx['http_path']}")
            capture_runtime_exception(err, context=ctx, workspace_root=self.workspace_root)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        recording_id = _clean_recording_id(Headers(scope=scope).get(RECORDING_ID_HEADER))
        token = _CURRENT_RECORDING_ID.set(recording_id)
        try:
            if scope_type == "http":
                await self._handle_http(scope, receive, send, recording_id)
                return
            try:
                await self.app(scope, receive, send)
            except WebSocketDisconnect:
                raise
            except Exception as exc:
                ctx = self._build_context(scope, recording_id, is_ws=True)
                self._record_failure(exc, ctx, is_ws=True)
                raise
        finally:
            _CURRENT_RECORDING_ID.reset(token)


def _readable(host: str) -> bool:
    return _obs is not None and str(host or "").strip().lower() in _obs.LOOPBACK_HOSTS


def observations_enabled() -> bool:
    """Return True when the observation engine is available and FRONTIER_DEBUG_OBSERVATIONS=1."""
    return _obs is not None and _obs.enabled()


def handle_diagnostics_request(
    method: str, rel_path: str, query: Any, headers: dict[str, str],
    client_host: str, body: bytes = b"", workspace_root: Optional[Path] = None,
) -> tuple[int, dict[str, str], bytes]:
    """Framework-neutral entry point: returns (status, headers, body_bytes)."""
    if _obs is None:
        return 404, {"X-Diagnostics-Contract": "1"}, b'{"error": "not_found", "message": "engine unavailable"}'
    return _obs.handle(method, rel_path, query, headers, client_host, body, workspace_root)


def _preflight_body_limit(rel: str, hdrs: dict[str, str], limit: int, ws: Path) -> tuple[int, Optional[Response]]:
    """Skip buffering 8 MiB uploads on bad Content-Type, missing auth, or unknown observation id."""
    low = {str(k).lower(): str(v) for k, v in hdrs.items()}
    if _obs is None or not _obs.observation_token.authorized(ws, low):
        return 0, None
    if not low.get("content-type", "").lower().startswith("application/json"):
        return 0, None
    path = "/" + str(rel or "").strip("/")
    if path == "/observations/import":
        return limit, None
    try:
        if _obs.store.get_observation(ws, path.split("/")[2]) is None:
            s, h, p = _obs._error(404, "not_found", "no such observation")
            return 0, Response(content=p, status_code=s, headers=h)
    except Exception:
        return 0, None
    return limit, None


def register_observation_routes(app: Any, workspace_root: Optional[Path] = None) -> bool:
    """Mount the Wire Contract v1 routes on a FastAPI app (only when FRONTIER_DEBUG_OBSERVATIONS=1)."""
    if not observations_enabled():
        return False

    @app.api_route(DIAGNOSTICS_BASE_PATH + "/{rest:path}", methods=["GET", "POST", "PATCH", "DELETE"], include_in_schema=False)
    async def _frontier_diagnostics(rest: str, request: Request) -> Response:
        host = (request.client.host if request.client else "").strip().lower()
        rel, req_hdrs, body = "/" + rest, dict(request.headers), b""
        if _readable(host):  # never buffer bodies for remote callers; cap the read for local ones
            limit = _max_body_read(request.method, rel)
            if limit > MAX_BODY_READ:
                ws = Path(workspace_root) if workspace_root else Path.cwd()
                limit, early = _preflight_body_limit(rel, req_hdrs, limit, ws)
                if early is not None:
                    return early
            if limit > 0:
                buf = bytearray()
                async for chunk in request.stream():
                    rem = limit - len(buf)
                    buf.extend(chunk if len(chunk) <= rem else chunk[:rem])
                    if len(buf) >= limit:
                        break
                body = bytes(buf)
        status, headers, payload = handle_diagnostics_request(
            request.method, rel, request.url.query, req_hdrs, host, body, workspace_root
        )
        return Response(content=payload, status_code=status, headers=headers)

    return True

