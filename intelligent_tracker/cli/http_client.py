"""Shared stdlib-only HTTP & RBAC authentication client for Intelligent Tracker CLI."""

import argparse
from dataclasses import dataclass
from http.cookies import SimpleCookie
import json
import os
from typing import Any
import urllib.error
import urllib.request

SESSION_COOKIE_NAME = "it_session"
CSRF_COOKIE_NAME = "it_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"


@dataclass(frozen=True)
class CliAuthConfig:
    """Authentication configuration resolved from CLI flags or environment variables."""

    token: str | None = None
    password: str | None = None
    username: str = "admin"

    @classmethod
    def from_args(cls, args: argparse.Namespace | None = None) -> "CliAuthConfig":
        """Build a CliAuthConfig from parsed argparse Namespace and env fallbacks."""
        token = (getattr(args, "token", None) or os.getenv("IT_AUTH_TOKEN") or "").strip() or None
        password = (getattr(args, "password", None) or os.getenv("IT_AUTH_PASSWORD") or "").strip() or None
        username = (getattr(args, "username", None) or os.getenv("IT_AUTH_USERNAME") or "admin").strip() or "admin"
        return cls(token=token, password=password, username=username)


class CliAuthError(urllib.error.HTTPError):
    """HTTP 401/403 error enriched with actionable CLI authentication guidance."""

    def __init__(self, source: urllib.error.HTTPError, hint: str, detail: str = "") -> None:
        super().__init__(source.url, source.code, source.msg, source.hdrs, source.fp)
        self.detail = detail
        self.hint = hint

    def __str__(self) -> str:
        detail_part = f": {self.detail}" if self.detail else ""
        return f"HTTP {self.code} {self.msg}{detail_part} ({self.hint})"


def add_auth_arguments(parser: argparse.ArgumentParser, *, suppress_default: bool = False) -> None:
    """Register standard `--token`, `--password`, and `--username` auth options."""
    default_val: Any = argparse.SUPPRESS if suppress_default else None
    parser.add_argument(
        "--token",
        default=default_val,
        help="Bearer / Enterprise Hub HMAC token (or IT_AUTH_TOKEN env var)",
    )
    parser.add_argument(
        "--password",
        default=default_val,
        help="Dashboard admin password for session login (or IT_AUTH_PASSWORD env var)",
    )
    parser.add_argument(
        "--username",
        default=default_val,
        help="Username for password login (default: admin or IT_AUTH_USERNAME env var)",
    )


def _extract_error_detail(exc: urllib.error.HTTPError) -> str:
    """Read optional JSON `detail` field from an HTTPError body without raising."""
    try:
        raw = exc.read() if exc.fp is not None else b""
        if not raw:
            return ""
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(parsed, dict) and parsed.get("detail"):
            return str(parsed["detail"])
        return raw.decode("utf-8", errors="replace").strip()[:160]
    except Exception:
        return ""


def _build_auth_error(exc: urllib.error.HTTPError, auth: CliAuthConfig) -> CliAuthError:
    """Wrap HTTP 401/403 errors with clear remediation instructions."""
    detail = _extract_error_detail(exc)
    if exc.code == 401:
        hint = (
            "Authentication required or credentials rejected. "
            "Pass --token / IT_AUTH_TOKEN or --password / IT_AUTH_PASSWORD."
        )
    elif auth.token or auth.password:
        hint = (
            "Authenticated caller lacks required role or CSRF permission. "
            "Verify ADMIN credentials or Hub token role."
        )
    else:
        hint = (
            "RBAC enforcement blocked this request. "
            "Pass --token / IT_AUTH_TOKEN or --password / IT_AUTH_PASSWORD."
        )
    return CliAuthError(exc, hint=hint, detail=detail)


def _extract_set_cookie_headers(resp: Any) -> list[str]:
    """Collect all Set-Cookie header values from a urllib or mock response object."""
    headers = getattr(resp, "headers", None)
    if headers is None and hasattr(resp, "info"):
        headers = resp.info()
    if headers is None:
        return []
    if hasattr(headers, "get_all"):
        values = headers.get_all("Set-Cookie") or []
        if values:
            return [str(v) for v in values]
    if hasattr(headers, "get_list"):
        values = headers.get_list("set-cookie") or []
        if values:
            return [str(v) for v in values]
    if hasattr(headers, "items"):
        return [str(v) for k, v in headers.items() if str(k).lower() == "set-cookie"]
    return []


def _parse_session_cookies(resp: Any) -> dict[str, str]:
    """Parse `it_session` and `it_csrf` cookies from response Set-Cookie headers."""
    cookies: dict[str, str] = {}
    for raw_header in _extract_set_cookie_headers(resp):
        jar: SimpleCookie = SimpleCookie()
        jar.load(raw_header)
        for name in (SESSION_COOKIE_NAME, CSRF_COOKIE_NAME):
            if name in jar and jar[name].value:
                cookies[name] = jar[name].value
    return cookies


class CliHttpClient:
    """Stdlib HTTP JSON client supporting Bearer tokens and session/CSRF cookie auth."""

    def __init__(
        self,
        base_url: str,
        auth: CliAuthConfig | None = None,
        *,
        timeout_s: float = 8.0,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.auth = auth or CliAuthConfig()
        self.timeout_s = float(timeout_s)
        self._cookies: dict[str, str] = {}
        self._csrf_token: str | None = None
        self._logged_in = False

    def _resolve_url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        suffix = path_or_url if path_or_url.startswith("/") else f"/{path_or_url}"
        return f"{self.base_url}{suffix}"

    def _ensure_session(self, timeout_s: float) -> None:
        """Lazily authenticate via POST /api/auth/login when password auth is configured."""
        if self._logged_in or self.auth.token or not self.auth.password:
            return
        body = json.dumps(
            {"username": self.auth.username, "password": self.auth.password}
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/login",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                self._cookies.update(_parse_session_cookies(resp))
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise _build_auth_error(exc, self.auth) from exc
            raise

        data = json.loads(raw.decode("utf-8")) if raw else {}
        csrf_from_body = data.get("csrf_token") if isinstance(data, dict) else None
        self._csrf_token = str(csrf_from_body or self._cookies.get(CSRF_COOKIE_NAME) or "") or None
        if self._csrf_token and CSRF_COOKIE_NAME not in self._cookies:
            self._cookies[CSRF_COOKIE_NAME] = self._csrf_token
        self._logged_in = True

    def _build_auth_headers(self) -> dict[str, str]:
        """Return Authorization or Cookie + X-CSRF-Token headers for the current session."""
        headers: dict[str, str] = {}
        if self.auth.token:
            headers["Authorization"] = f"Bearer {self.auth.token}"
            return headers
        if self._cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        if self._csrf_token:
            headers[CSRF_HEADER_NAME] = self._csrf_token
        return headers

    def request_json(
        self,
        path_or_url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        """Execute an HTTP request against the dashboard and decode the JSON response."""
        eff_timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        self._ensure_session(eff_timeout)

        headers = self._build_auth_headers()
        data: bytes | None = None
        if method.upper() != "GET":
            if payload is not None:
                data = json.dumps(payload).encode("utf-8")
                headers["Content-Type"] = "application/json"
            else:
                data = b""

        req = urllib.request.Request(
            self._resolve_url(path_or_url),
            data=data,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise _build_auth_error(exc, self.auth) from exc
            raise
