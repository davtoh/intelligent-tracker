"""Single source of truth for network camera URI credential redaction and injection."""

import os
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

MASKED_PASSWORD = "****"
_URL_SCHEMES = ("rtsp", "rtsps", "http", "https", "rtmp", "rtmps", "ws", "wss")
_SCHEME_PREFIXES = tuple(f"{scheme}://" for scheme in _URL_SCHEMES)
_ENV_TOKEN_RE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")
_ANY_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_TEXT_CRED_RE = re.compile(
    r"(?i)\b((?:rtsp|rtsps|http|https|rtmp|rtmps|ws|wss)://)([^:/\s@'\"<>]*):([^\s/'\"<>]+)@"
)


def is_network_uri(source: Any) -> bool:
    """Return True when ``source`` is a string beginning with a supported stream URI scheme."""
    return isinstance(source, str) and source.strip().lower().startswith(_SCHEME_PREFIXES)


def is_env_token(value: str | None) -> bool:
    """Return True when ``value`` is an exact ``${ENV_VAR}`` placeholder token."""
    return bool(value and _ENV_TOKEN_RE.match(value.strip()))


def is_masked_password(value: str | None) -> bool:
    """Return True when ``value`` matches the redacted password sentinel."""
    return value == MASKED_PASSWORD


def expand_env_tokens(text: str, env: Mapping[str, str] | None = None) -> str:
    """Expand ``${ENV_VAR}`` placeholders using ``env`` (default: ``os.environ``)."""
    lookup = os.environ if env is None else env
    return _ANY_ENV_RE.sub(lambda m: lookup.get(m.group(1), m.group(0)), text)


def _split_netloc_auth(netloc: str) -> tuple[str | None, str | None, str]:
    """Split RFC 3986 netloc into ``(raw_user, raw_pass, hostport)`` using the last ``@``."""
    if "@" not in netloc:
        return None, None, netloc
    userinfo, hostport = netloc.rsplit("@", 1)
    if ":" not in userinfo:
        return userinfo, None, hostport
    user, pwd = userinfo.split(":", 1)
    return user, pwd, hostport


def _encode_userinfo_part(value: str, *, is_password: bool = False) -> str:
    """Percent-encode a username or password while preserving exact ``${ENV_VAR}`` tokens."""
    if is_password and (is_env_token(value) or is_masked_password(value)):
        return value
    return quote(value, safe="")


def _build_netloc(username: str | None, password: str | None, hostport: str) -> str:
    """Reassemble a URI netloc from decoded username, password, and host/port."""
    if not username and not password:
        return hostport
    enc_user = _encode_userinfo_part(username or "")
    if password is not None and password != "":
        enc_pass = _encode_userinfo_part(password, is_password=True)
        return f"{enc_user}:{enc_pass}@{hostport}"
    return f"{enc_user}@{hostport}"


def extract_uri_credentials(source: Any) -> tuple[str | None, str | None]:
    """Extract ``(username, password)`` from a network URI without exposing non-URI values."""
    if not is_network_uri(source):
        return None, None
    try:
        parts = urlsplit(source.strip())
    except ValueError:
        return None, None
    raw_user, raw_pass, _ = _split_netloc_auth(parts.netloc)
    user = unquote(raw_user) if raw_user else None
    pwd = raw_pass if (raw_pass and is_env_token(raw_pass)) else (unquote(raw_pass) if raw_pass else None)
    return user, pwd


def has_embedded_password(source: Any) -> bool:
    """Return True if ``source`` is a network URI with any non-empty password component."""
    _, pwd = extract_uri_credentials(source)
    return bool(pwd)


def has_plaintext_password(source: Any) -> bool:
    """Return True if ``source`` embeds a literal password (not masked or ``${ENV}``)."""
    _, pwd = extract_uri_credentials(source)
    return bool(pwd and not is_masked_password(pwd) and not is_env_token(pwd))


def redact_source_uri(source: Any) -> str:
    """Mask embedded URI passwords as ``****`` while preserving scheme, user, host, port, path, and ``${ENV}``."""
    if source is None:
        return ""
    if not isinstance(source, str):
        return str(source)
    cleaned = source.strip()
    if not is_network_uri(cleaned):
        return source
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return redact_text_credentials(source)
    raw_user, raw_pass, hostport = _split_netloc_auth(parts.netloc)
    if not raw_pass or is_env_token(raw_pass) or is_masked_password(raw_pass):
        return source
    new_netloc = f"{raw_user or ''}:{MASKED_PASSWORD}@{hostport}"
    return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))


def _scrub_text_match(match: re.Match[str]) -> str:
    scheme, user, pwd = match.group(1), match.group(2), match.group(3)
    if is_masked_password(pwd) or is_env_token(pwd):
        return match.group(0)
    return f"{scheme}{user}:{MASKED_PASSWORD}@"


def redact_text_credentials(text: Any) -> str:
    """Scrub embedded ``scheme://user:pass@`` secrets inside error messages, tracebacks, and logs."""
    if text is None:
        return ""
    return _TEXT_CRED_RE.sub(_scrub_text_match, str(text))


def inject_uri_credentials(
    masked_or_plain: str,
    username: str | None = None,
    password: str | None = None,
) -> str:
    """Insert or replace URI userinfo credentials, percent-encoding special characters."""
    if not is_network_uri(masked_or_plain):
        return masked_or_plain
    try:
        parts = urlsplit(masked_or_plain.strip())
    except ValueError:
        return masked_or_plain
    cur_user, cur_pass, hostport = _split_netloc_auth(parts.netloc)
    decoded_user = unquote(cur_user) if cur_user else None
    decoded_pass = (
        cur_pass if (cur_pass and is_env_token(cur_pass)) else (unquote(cur_pass) if cur_pass else None)
    )
    eff_user = username if username is not None else decoded_user
    if password is None:
        eff_pass = decoded_pass
    elif is_masked_password(password):
        eff_pass = decoded_pass if is_env_token(decoded_pass) else MASKED_PASSWORD
    else:
        eff_pass = password
    new_netloc = _build_netloc(eff_user, eff_pass, hostport)
    return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))
