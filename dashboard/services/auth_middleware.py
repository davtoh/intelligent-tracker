"""Pure ASGI Least-Privilege RBAC & Double-Submit CSRF Middleware (ADR-24)."""

from collections.abc import Mapping
from http.cookies import SimpleCookie
import json
import re
from typing import Any
from urllib.parse import urlsplit

from dashboard.services.admin_config_service import get_admin_config_service
from dashboard.services.auth_service import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    Role,
    get_auth_service,
)

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
DIAGNOSTICS_PREFIX = "/api/diagnostics"
DIAGNOSTICS_CLIENT_HEADER = "x-diagnostics-client"
DIAGNOSTICS_CLIENT_VALUE = "hud"
DIAGNOSTICS_PROXY_HEADERS = frozenset({"x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host"})

EXEMPT_EXACT_PATHS = frozenset({
    "/",
    "/favicon.ico",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/resume-superuser",
    "/api/auth/hub-exchange",
})

EXEMPT_PREFIXES = ("/static/",)

# Non-/api/ data & media routes gated by ``require_login_for_view`` (AUD-06).
VIEW_PROTECTED_PREFIXES = (
    "/api/",
    "/stream/",
    "/videos/",
    "/cameras",
    "/entities",
    "/events",
    "/sightings",
    "/analytics/",
    "/zones",
    "/status",
    "/crops/",
)

ADMIN_GET_EXACT_PATHS = frozenset({
    "/api/admin/config",
    "/api/backup/export",
    "/api/system/debug/summary",
    "/api/cameras/diagnostics/traces/recent",
})

ADMIN_GET_PREFIXES = ("/api/admin/",)

# Self-scoped user job POST paths permitted for Role.VIEW (ownership enforced in router/service).
VIEW_SELF_JOB_POST_PATTERNS = (
    re.compile(r"^/api/videos/[^/]+/(?:transcode|analyze)$"),
    re.compile(r"^/api/videos/jobs/[^/]+/cancel$"),
    re.compile(r"^/api/processes/jobs/[^/]+/cancel$"),
)


def _decode_headers(scope: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_k, raw_v in scope.get("headers", ()):
        headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")
    return headers


def _parse_cookies(cookie_header: str) -> dict[str, str]:
    if not cookie_header:
        return {}
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return {}
    return {k: morsel.value for k, morsel in jar.items()}


def _is_exempt_path(path: str) -> bool:
    if path in EXEMPT_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in EXEMPT_PREFIXES)


def _is_view_protected_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in VIEW_PROTECTED_PREFIXES)


def _is_admin_get_path(path: str) -> bool:
    if path in ADMIN_GET_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in ADMIN_GET_PREFIXES)


def _is_view_allowed_job_mutation(method: str, path: str) -> bool:
    """Return True for self-scoped job POST paths where Role.VIEW ownership is enforced downstream."""
    if method != "POST":
        return False
    return any(pattern.match(path) for pattern in VIEW_SELF_JOB_POST_PATTERNS)


async def _send_json_error(send: Any, status_code: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status_code,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


def is_same_origin_request(headers: Mapping[str, str]) -> bool:
    """Verify request carries same-origin Sec-Fetch-Site or matching Origin header."""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    sec_fetch_site = lowered.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site and sec_fetch_site != "same-origin":
        return False
    origin = lowered.get("origin", "").strip()
    if origin:
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        host = lowered.get("host", "").strip().lower()
        if not host or parsed.netloc.lower() != host:
            return False
    return bool(sec_fetch_site == "same-origin" or origin)


def _has_proxy_headers(headers: Mapping[str, str]) -> bool:
    """Return True if the request carries any proxy forwarding header."""
    return any(str(k).lower() in DIAGNOSTICS_PROXY_HEADERS for k in headers)


def _evaluate_diagnostics_policy(
    method: str,
    path: str,
    headers: dict[str, str],
    client_host: str,
) -> tuple[bool, tuple[int, dict[str, Any]] | None]:
    """Gate /api/diagnostics/* with env flag, unproxied loopback, same-origin, and HUD header.

    Because dashboard/server.py enables Uvicorn proxy_headers=True with optional
    FORWARDED_ALLOW_IPS, scope["client"] can be rewritten by trusted proxies (or any
    peer if FORWARDED_ALLOW_IPS="*"). Reject forwarding headers outright so proxied
    or spoofed requests cannot satisfy the loopback check. Configure FORWARDED_ALLOW_IPS
    with explicit trusted proxy IPs only (never "*").
    """
    if path != DIAGNOSTICS_PREFIX and not path.startswith(DIAGNOSTICS_PREFIX + "/"):
        return False, None
    from dashboard.services.diagnostic_bridge import observations_enabled

    if not observations_enabled():
        return True, (404, {"error": "not_found", "detail": "Diagnostics endpoint is disabled"})
    if _has_proxy_headers(headers):
        return True, (403, {"error": "forbidden", "detail": "Diagnostics endpoints reject proxied requests"})
    host = (client_host or "").strip().lower()
    if host not in LOOPBACK_HOSTS:
        return True, (403, {"error": "forbidden", "detail": "Diagnostics endpoints are restricted to loopback"})
    if method in MUTATING_METHODS:
        client_hdr = headers.get(DIAGNOSTICS_CLIENT_HEADER, "").strip().lower()
        if client_hdr == DIAGNOSTICS_CLIENT_VALUE and is_same_origin_request(headers):
            return True, None
        return True, (
            403,
            {
                "error": "forbidden",
                "detail": "Loopback diagnostics mutation requires same-origin and X-Diagnostics-Client: hud",
            },
        )
    return True, None


def _evaluate_policy(
    method: str,
    path: str,
    ctx: Any,
    cookies: dict[str, str],
    headers: dict[str, str],
    auth_cfg: dict[str, Any],
    auth_svc: Any,
    client_host: str = "",
) -> tuple[int, dict[str, Any]] | None:
    """Return (status_code, error_payload) when blocked, or None when allowed."""
    if method == "OPTIONS" or _is_exempt_path(path):
        return None
    diag_handled, diag_denied = _evaluate_diagnostics_policy(method, path, headers, client_host)
    if diag_handled:
        return diag_denied
    if ctx.auth_error:
        return 401, {"detail": ctx.auth_error, "role": ctx.role.value}
    need_login = bool(auth_cfg.get("require_login_for_view", False)) and not ctx.authenticated
    if method in MUTATING_METHODS:
        if ctx.role != Role.ADMIN:
            if not _is_view_allowed_job_mutation(method, path):
                return 403, {"detail": "Admin privileges required for mutating operation", "role": ctx.role.value, "auth_mode": ctx.auth_mode}
            if need_login:
                return 401, {"detail": "Authentication required for view access"}
        if ctx.auth_method == "session" and not auth_svc.verify_csrf(cookies.get(CSRF_COOKIE_NAME), headers.get(CSRF_HEADER_NAME)):
            return 403, {"detail": "Invalid or missing CSRF token"}
        return None
    if _is_admin_get_path(path) and ctx.role != Role.ADMIN:
        return 403, {"detail": "Admin privileges required", "role": ctx.role.value, "auth_mode": ctx.auth_mode}
    if need_login and _is_view_protected_path(path):
        return 401, {"detail": "Authentication required for view access"}
    return None


def authenticate_websocket_ctx(websocket: Any) -> Any:
    """Resolve the RBAC identity of a WebSocket handshake (headers + cookies)."""
    headers = {str(k).lower(): str(v) for k, v in websocket.headers.items()}
    cookies = _parse_cookies(headers.get("cookie", ""))
    auth_cfg = get_admin_config_service().get_settings().get("auth", {})
    return get_auth_service().authenticate_request(
        headers,
        cookies,
        hub_delegation_enabled=bool(auth_cfg.get("hub_delegation_enabled", True)),
    )


def is_websocket_view_allowed(ctx: Any) -> bool:
    """Return False when login is required for view and the WS caller is unauthenticated."""
    auth_cfg = get_admin_config_service().get_settings().get("auth", {})
    if ctx.auth_error:
        return False
    return not (bool(auth_cfg.get("require_login_for_view", False)) and not ctx.authenticated)


class RbacAuthMiddleware:
    """Pure ASGI middleware enforcing ADMIN on mutations/admin GETs and CSRF on cookie writes."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        headers = _decode_headers(scope)
        cookies = _parse_cookies(headers.get("cookie", ""))
        auth_cfg = get_admin_config_service().get_settings().get("auth", {})
        auth_svc = get_auth_service()
        ctx = auth_svc.authenticate_request(
            headers,
            cookies,
            hub_delegation_enabled=bool(auth_cfg.get("hub_delegation_enabled", True)),
        )
        scope.setdefault("state", {})["auth"] = ctx

        client = scope.get("client")
        client_host = str(client[0]) if client else ""
        denied = _evaluate_policy(method, path, ctx, cookies, headers, auth_cfg, auth_svc, client_host=client_host)
        if denied is not None:
            await _send_json_error(send, denied[0], denied[1])
            return
        await self.app(scope, receive, send)
