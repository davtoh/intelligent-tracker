"""Safe LAN IP-change diagnosis, opt-in credential verification, and atomic camera rebinding."""

from collections.abc import Callable
from contextlib import nullcontext
import ipaddress
import logging
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from dashboard.services.camera_discovery_match import (
    DEFAULT_SCHEME_PORTS,
    annotate_discovered_cameras,
    extract_normalized_endpoint,
    merge_camera_identity_details,
)
from dashboard.services.camera_secret_store import sanitize_camera_payload
from intelligent_tracker.discovery.connection import test_camera_connection
from intelligent_tracker.discovery.network import check_port_open, get_arp_table
from intelligent_tracker.discovery.scanner import discover_all_cameras
from intelligent_tracker.video.uri_redaction import (
    MASKED_PASSWORD,
    extract_uri_credentials,
    inject_uri_credentials,
    is_env_token,
    redact_source_uri,
    redact_text_credentials,
)

logger = logging.getLogger("intelligent_tracker.dashboard.services.camera_rebind")
_BAD_HOST_CHARS_RE = re.compile(r"[\s@/?#\\]")


def _pool_secret_store(pool: Any) -> Any:
    return getattr(getattr(pool, "_config_store", None), "secret_store", None)


def _snapshot_camera_config(pool: Any, camera_id: str) -> dict[str, Any] | None:
    lock = getattr(pool, "_lock", None)
    with lock if (lock is not None and hasattr(lock, "__enter__")) else nullcontext():
        raw = getattr(pool, "camera_configs", None)
        if not isinstance(raw, dict) or camera_id not in raw:
            return None
        return dict(raw[camera_id])


def validate_rebind_host(host: str) -> str:
    """Validate target IP/hostname, rejecting embedded credentials and SSRF-sensitive ranges."""
    clean = str(host or "").strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1].strip()
    if not clean or _BAD_HOST_CHARS_RE.search(clean):
        raise ValueError("Invalid target host: must not contain whitespace, '@', or URI delimiters.")
    lower = clean.lower()
    if lower in ("localhost", "localhost.localdomain") or lower.endswith(".localhost"):
        raise ValueError("Rebinding to localhost is blocked.")
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$", clean):
            raise ValueError(f"Invalid target hostname: {clean!r}")
        return clean
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        raise ValueError(f"Target IP {addr} is in a blocked range (loopback/link-local/multicast/unspecified).")
    return str(addr)


def rewrite_uri_host_port(source: str, new_ip: str, new_port: int | None = None) -> str:
    """Rewrite URI host (and optional port), preserving scheme, user, password token, path, query."""
    if not isinstance(source, str) or "://" not in source:
        raise ValueError("Camera source is not a network URI.")
    safe_host = validate_rebind_host(new_ip)
    parts = urlsplit(source.strip())
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_SCHEME_PORTS:
        raise ValueError(f"Unsupported camera URI scheme: {scheme!r}")
    if new_port is not None and not (1 <= int(new_port) <= 65535):
        raise ValueError("Target port must be between 1 and 65535.")
    userinfo, has_at, hostport = parts.netloc.rpartition("@")
    orig_port = urlsplit(f"{scheme}://{hostport}").port
    eff_port = int(new_port) if new_port is not None else orig_port
    host_fmt = f"[{safe_host}]" if ":" in safe_host else safe_host
    new_hostport = f"{host_fmt}:{eff_port}" if eff_port is not None else host_fmt
    if has_at and userinfo:
        user, has_col, pwd = userinfo.partition(":")
        safe_userinfo = (
            f"{user}:{pwd}"
            if (has_col and (is_env_token(pwd) or pwd == MASKED_PASSWORD))
            else (f"{user}:{MASKED_PASSWORD}" if (has_col and pwd) else userinfo)
        )
        new_netloc = f"{safe_userinfo}@{new_hostport}"
    else:
        new_netloc = new_hostport
    return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))


def _resolve_candidate_uri_for_probe(
    camera_id: str,
    cfg_source: str,
    cand_ip: str,
    cand_port: int,
    secret_store: Any,
) -> str:
    """Build in-memory authenticated URI for active verification without mutating secrets."""
    rewritten = rewrite_uri_host_port(cfg_source, cand_ip, cand_port)
    uri_user, uri_pass = extract_uri_credentials(rewritten)
    if is_env_token(uri_pass):
        return rewritten
    if secret_store is not None:
        secret = secret_store.get_camera_secret(camera_id)
        if secret and secret.get("password"):
            eff_user = uri_user or secret.get("username")
            return inject_uri_credentials(rewritten, username=eff_user, password=secret["password"])
    return rewritten


def _build_subnet_sweep_ips(old_ip: str, existing_ips: set[str], max_hosts: int) -> list[str]:
    """Generate safe same-/24 IPv4 neighbor candidates excluding ``old_ip`` and already-seen IPs."""
    try:
        addr = ipaddress.ip_address(old_ip)
    except ValueError:
        return []
    if not isinstance(addr, ipaddress.IPv4Address) or addr.is_loopback or addr.is_link_local:
        return []
    parts = old_ip.split(".")
    prefix, host = ".".join(parts[:3]), int(parts[3])
    out: list[str] = []
    for delta in range(1, 255):
        for cand_h in (host + delta, host - delta):
            if 1 <= cand_h <= 254:
                ip_str = f"{prefix}.{cand_h}"
                if ip_str not in existing_ips and ip_str != old_ip:
                    out.append(ip_str)
                    if len(out) >= max_hosts:
                        return out
    return out


def _verify_candidate_with_probe(
    camera_id: str,
    cfg_source: str,
    cand: dict[str, Any],
    secret_store: Any,
    probe_fn: Callable[[str], dict[str, Any]],
) -> None:
    cand_ip = str(cand.get("new_ip") or "").strip()
    cand_port = int(cand.get("port") or 554)
    try:
        probe_uri = _resolve_candidate_uri_for_probe(camera_id, cfg_source, cand_ip, cand_port, secret_store)
        result = probe_fn(probe_uri) or {}
    except Exception as exc:
        cand["verified"] = False
        cand["probe_error"] = redact_text_credentials(str(exc))
        return
    if result.get("success"):
        cand["verified"] = True
        cand["resolution"] = result.get("resolution")
        cand["fps"] = result.get("fps")
    else:
        cand["verified"] = False
        if result.get("error"):
            cand["probe_error"] = redact_text_credentials(str(result["error"]))


def _collect_active_subnet_candidates(
    camera_id: str,
    cfg: dict[str, Any],
    cfg_source: str,
    old_ip: str,
    old_port: int,
    seen_ips: set[str],
    max_hosts: int,
    timeout_s: float,
) -> list[dict[str, Any]]:
    arp_table = get_arp_table(timeout=min(1.0, timeout_s))
    extra: list[dict[str, Any]] = []
    for ip_str in _build_subnet_sweep_ips(old_ip, seen_ips, max(0, int(max_hosts))):
        if check_port_open(ip_str, old_port, timeout=min(0.25, timeout_s)):
            extra.append({
                "camera_id": camera_id, "camera_name": str(cfg.get("name") or camera_id),
                "old_ip": old_ip, "new_ip": ip_str, "port": old_port,
                "tier": 2, "confidence": "low", "reason": "open_port_subnet_probe",
                "suggested_source": redact_source_uri(rewrite_uri_host_port(cfg_source, ip_str, old_port)),
                "details": {"mac": arp_table[ip_str]} if ip_str in arp_table else {}, "name": None, "verified": False,
            })
    return extra


def discover_rebind_candidates(
    pool: Any,
    camera_id: str,
    *,
    active_verify: bool = False,
    max_hosts: int = 32,
    timeout_s: float = 1.5,
    discover_fn: Callable[..., list[Any]] | None = None,
    probe_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Discover and optionally probe moved-IP candidates for an offline network camera."""
    cfg = _snapshot_camera_config(pool, camera_id)
    if cfg is None:
        return 404, {"detail": f"Camera '{camera_id}' not found."}
    cfg_source = str(cfg.get("source") or "")
    ep = extract_normalized_endpoint(cfg_source)
    if ep is None:
        return 400, {"detail": f"Camera '{camera_id}' is not a network URI camera."}
    old_ip, old_port = ep
    raw_devices = (discover_fn or discover_all_cameras)(include_usb=False, include_onvif=True, include_lan_rtsp=True, mock_fallback=False)
    annotated = annotate_discovered_cameras(
        [d.to_dict() if hasattr(d, "to_dict") else (dict(d) if isinstance(d, dict) else {}) for d in raw_devices],
        pool,
    )
    candidates, seen_ips = [], set()
    for dev in annotated:
        rc = dev.get("rebind_candidate")
        if isinstance(rc, dict) and rc.get("camera_id") == camera_id and (ip := str(rc.get("new_ip") or "")) and ip not in seen_ips:
            seen_ips.add(ip)
            candidates.append({**rc, "details": dev.get("details") or {}, "name": dev.get("name"), "verified": False})
    if active_verify:
        candidates.extend(_collect_active_subnet_candidates(camera_id, cfg, cfg_source, old_ip, old_port, seen_ips, max_hosts, timeout_s))
        secret_store, prober = _pool_secret_store(pool), (probe_fn or test_camera_connection)
        for cand in candidates:
            _verify_candidate_with_probe(camera_id, cfg_source, cand, secret_store, prober)
    candidates.sort(key=lambda c: (not bool(c.get("verified")), int(c.get("tier") or 9), str(c.get("new_ip") or "")))
    return 200, {"camera_id": camera_id, "old_ip": old_ip, "port": old_port, "active_verify": bool(active_verify), "candidates": candidates}


def _maybe_probe_before_rebind(
    camera_id: str,
    old_source: str,
    safe_ip: str,
    eff_port: int,
    secret_store: Any,
    probe_fn: Callable[[str], dict[str, Any]] | None,
) -> tuple[int, dict[str, Any]] | None:
    probe_uri = _resolve_candidate_uri_for_probe(camera_id, old_source, safe_ip, eff_port, secret_store)
    res = (probe_fn or test_camera_connection)(probe_uri) or {}
    if res.get("success"):
        return None
    err = redact_text_credentials(res.get("error") or "unreachable")
    return 502, {"detail": f"Target {safe_ip}:{eff_port} failed pre-rebind probe: {err}", "probe": {"success": False, "error": err}}


def rebind_camera_ip(
    pool: Any, camera_id: str, new_ip: str, *, new_port: int | None = None,
    details: dict[str, Any] | None = None, probe_first: bool = False,
    probe_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Atomically rebind a network camera's host/port while preserving ID, secrets, zones, and hubs."""
    cfg = _snapshot_camera_config(pool, camera_id)
    if cfg is None:
        return 404, {"detail": f"Camera '{camera_id}' not found."}
    old_source = str(cfg.get("source") or "")
    old_ep = extract_normalized_endpoint(old_source)
    if old_ep is None:
        return 400, {"detail": f"Camera '{camera_id}' is not a network URI camera."}
    try:
        safe_ip = validate_rebind_host(new_ip)
        new_source = rewrite_uri_host_port(old_source, safe_ip, new_port)
    except ValueError as exc:
        return 400, {"detail": str(exc)}
    secret_store = _pool_secret_store(pool)
    existing_secret = secret_store.get_camera_secret(camera_id) if secret_store is not None else None
    has_secret = bool(existing_secret and existing_secret.get("password"))
    if probe_first:
        eff_port = int(new_port) if new_port is not None else old_ep[1]
        if (probe_err := _maybe_probe_before_rebind(camera_id, old_source, safe_ip, eff_port, secret_store, probe_fn)) is not None:
            return probe_err
    _, uri_pass = extract_uri_credentials(old_source)
    pw_hint = MASKED_PASSWORD if (has_secret and not is_env_token(uri_pass)) else None
    merged_details = merge_camera_identity_details(cfg.get("details"), {**(details or {}), "last_known_ip": safe_ip}, source=new_source)
    if not pool.update_camera(camera_id, source=new_source, password=pw_hint, details=merged_details):
        return 502, {"detail": f"Failed to rebind camera '{camera_id}' to {safe_ip}."}
    after_cfg = _snapshot_camera_config(pool, camera_id) or {}
    return 200, {
        "status": "success", "camera_id": camera_id, "previous_ip": old_ep[0], "new_ip": safe_ip,
        "old_source": redact_source_uri(old_source), "new_source": redact_source_uri(new_source),
        "secret_preserved": has_secret, "camera": sanitize_camera_payload(after_cfg, secret_store),
    }
