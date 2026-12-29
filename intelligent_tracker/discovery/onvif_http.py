"""SSRF-hardened URL validation and redirect-disabled HTTP transport for ONVIF SOAP."""

import ipaddress
import re
import socket
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

from intelligent_tracker.video.uri_redaction import redact_text_credentials

MAX_SOAP_RESPONSE_BYTES = 1 * 1024 * 1024

_METADATA_HOSTS = frozenset({"metadata.goog", "instance-data"})
_INTERNAL_SUFFIX = ".internal"
_AWS_V6_METADATA = ipaddress.ip_network("fd00:ec2::/32")
_NON_CANONICAL_IP_RE = re.compile(
    r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*$"
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from automatically following HTTP 3xx redirects."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _validate_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            _validate_ip(ip_obj.ipv4_mapped, allow_loopback=allow_loopback)
            return
        if ip_obj.sixtofour is not None:
            _validate_ip(ip_obj.sixtofour, allow_loopback=allow_loopback)
            return
        if ip_obj in _AWS_V6_METADATA:
            raise ValueError("ONVIF endpoint IP range is blocked by SSRF policy")
    if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
        raise ValueError("ONVIF endpoint IP range is blocked by SSRF policy")
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj.packed[0] == 0:
        raise ValueError("ONVIF endpoint IP range is blocked by SSRF policy")
    if ip_obj.is_loopback and not allow_loopback:
        raise ValueError("Loopback ONVIF endpoints are blocked")


def _resolve_and_validate_host(host: str, port: int, *, allow_loopback: bool) -> None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"ONVIF endpoint host could not be resolved: {redact_text_credentials(exc)}") from exc
    if not infos:
        raise ValueError("ONVIF endpoint host resolved to no addresses")
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError("ONVIF endpoint resolved to an invalid IP address") from exc
        _validate_ip(resolved_ip, allow_loopback=allow_loopback)


def validate_onvif_url(url: str, *, allow_loopback: bool = False) -> str:
    """Validate ONVIF URL scheme, reject non-canonical IPs, and check DNS resolutions against SSRF rules."""
    cleaned = str(url or "").strip()
    try:
        parts = urlsplit(cleaned)
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise ValueError(f"Malformed ONVIF URL: {redact_text_credentials(exc)}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("ONVIF endpoint must use http:// or https:// with a valid host")
    host = parts.hostname.lower().strip("[]").rstrip(".")
    if not host:
        raise ValueError("ONVIF endpoint must use http:// or https:// with a valid host")
    if host in _METADATA_HOSTS or host.endswith(_INTERNAL_SUFFIX):
        raise ValueError("ONVIF endpoint host is blocked by SSRF policy")
    if (host == "localhost" or host.endswith(".localhost")) and not allow_loopback:
        raise ValueError("Loopback ONVIF endpoints are blocked")
    host_no_zone = host.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(host_no_zone)
    except ValueError:
        if _NON_CANONICAL_IP_RE.match(host_no_zone):
            raise ValueError("Non-canonical numeric IP ONVIF endpoints are blocked by SSRF policy") from None
        _resolve_and_validate_host(host_no_zone, port, allow_loopback=allow_loopback)
        return cleaned
    _validate_ip(ip_obj, allow_loopback=allow_loopback)
    return cleaned


def _read_bounded(fp: Any, max_bytes: int) -> bytes:
    if max_bytes <= 0:
        return b""
    data = fp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"ONVIF response exceeded maximum size ({max_bytes} bytes)")
    return data


def default_soap_transport(
    url: str,
    data: bytes,
    headers: dict[str, str],
    timeout: float,
    *,
    allow_loopback: bool = False,
    max_bytes: int = MAX_SOAP_RESPONSE_BYTES,
) -> tuple[int, dict[str, str], bytes]:
    """Send an HTTP POST without following redirects and enforce bounded response reads."""
    safe_url = validate_onvif_url(url, allow_loopback=allow_loopback)
    req = urllib.request.Request(safe_url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, _read_bounded(resp, max_bytes)
    except urllib.error.HTTPError as exc:
        try:
            hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else ())}
            code = int(exc.code)
            if 300 <= code < 400:
                location = hdrs.get("location", "").strip()
                if location:
                    validate_onvif_url(urljoin(safe_url, location), allow_loopback=allow_loopback)
            body = _read_bounded(exc.fp, max_bytes) if exc.fp else b""
            return code, hdrs, body
        finally:
            exc.close()
