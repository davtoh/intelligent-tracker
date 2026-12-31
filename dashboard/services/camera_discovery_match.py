"""Normalize discovered camera endpoints and annotate matches against CameraPool."""

from contextlib import nullcontext
import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

DEFAULT_SCHEME_PORTS: dict[str, int] = {
    "rtsp": 554, "rtsps": 322, "http": 80, "https": 443, "rtmp": 1935, "rtmps": 443,
}
SAFE_IDENTITY_DETAIL_KEYS: tuple[str, ...] = (
    "mac", "onvif_uuid", "serial", "model", "vendor", "preset", "last_known_ip",
)
_MAC_HEX_RE = re.compile(r"^[0-9a-fA-F]{12}$")
_CameraMatch = tuple[str, str]


def _normalize_mac(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = re.sub(r"[^0-9a-fA-F]", "", raw).lower()
    if not _MAC_HEX_RE.match(cleaned) or cleaned in ("000000000000", "ffffffffffff"):
        return None
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def merge_camera_identity_details(
    existing: Any, incoming: Any, *, source: Any = None,
) -> dict[str, Any]:
    """Merge safe camera identity keys without dropping existing metadata or storing junk."""
    merged: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    if isinstance(incoming, dict):
        for key in SAFE_IDENTITY_DETAIL_KEYS:
            val = incoming.get(key)
            if val is None:
                continue
            if key == "mac":
                norm = _normalize_mac(val)
                if norm:
                    merged["mac"] = norm
            elif key == "onvif_uuid":
                cleaned = str(val).strip().lower()
                if cleaned:
                    merged["onvif_uuid"] = cleaned
            elif isinstance(val, (str, int, float)) and not isinstance(val, bool):
                cleaned = str(val).strip()
                if cleaned:
                    merged[key] = cleaned
    ep = extract_normalized_endpoint(source)
    if ep is not None and ep[0] and not incoming_has_ip(incoming):
        merged.setdefault("last_known_ip", ep[0])
    return merged


def incoming_has_ip(incoming: Any) -> bool:
    return isinstance(incoming, dict) and bool(str(incoming.get("last_known_ip") or "").strip())


def extract_normalized_endpoint(source: Any) -> tuple[str, int] | None:
    """Return ``(host.lower(), port_or_default)`` for supported network URIs, ignoring auth/path."""
    if not isinstance(source, str) or "://" not in source:
        return None
    try:
        parts = urlsplit(source.strip())
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    default_port = DEFAULT_SCHEME_PORTS.get(scheme)
    hostport = parts.netloc.rsplit("@", 1)[-1]
    if default_port is None or not hostport:
        return None
    try:
        parsed = urlsplit(f"{scheme}://{hostport}")
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    return (host.lower(), port if port is not None else default_port) if host else None


def _parse_usb_index(value: Any) -> int | None:
    """Parse a non-negative USB device index without treating booleans as ints."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _normalized_device_name(entry: dict[str, Any]) -> str | None:
    """Extract case-insensitive hardware ``device_name`` from a camera config or device dict."""
    raw_details = entry.get("details")
    details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
    raw = entry.get("device_name") or details.get("device_name")
    return raw.strip().lower() or None if isinstance(raw, str) else None


def _is_docker_notice(entry: dict[str, Any]) -> bool:
    return str(entry.get("id") or "").strip().lower() == "docker_notice"


def _is_synthetic(entry: dict[str, Any]) -> bool:
    return (
        str(entry.get("source") or "").strip().lower() == "synthetic"
        or str(entry.get("type") or "").strip().lower() == "synthetic"
    )


def _snapshot_pool_state(pool: Any) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Take a shallow lock-bounded snapshot of configured cameras and active streams."""
    if pool is None:
        return {}, {}
    lock = getattr(pool, "_lock", None)
    with lock if (lock is not None and hasattr(lock, "__enter__")) else nullcontext():
        raw_configs = getattr(pool, "camera_configs", None)
        raw_streams = getattr(pool, "streams", None)
        configs = {
            cid: dict(cfg)
            for cid, cfg in (raw_configs.items() if isinstance(raw_configs, dict) else ())
            if isinstance(cfg, dict)
        }
        streams = dict(raw_streams) if isinstance(raw_streams, dict) else {}
    return configs, streams


def _build_pool_index(
    configs: dict[str, dict[str, Any]], streams: dict[str, Any],
) -> tuple[
    dict[tuple[str, int], _CameraMatch],
    dict[int, tuple[_CameraMatch, str | None]],
    dict[str, _CameraMatch],
    _CameraMatch | None,
]:
    """Index configured cameras by endpoint, USB index, device_name, and synthetic fallback."""
    by_ep: dict[tuple[str, int], _CameraMatch] = {}
    by_usb: dict[int, tuple[_CameraMatch, str | None]] = {}
    by_dev: dict[str, _CameraMatch] = {}
    synthetic: _CameraMatch | None = None
    for cam_id, cfg in configs.items():
        match: _CameraMatch = (str(cam_id), str(cfg.get("name") or cam_id))
        dev_name = _normalized_device_name(cfg)
        mgr = streams.get(cam_id)
        vs = getattr(mgr, "video_source", None) if mgr is not None else None
        for src in (
            cfg.get("source"),
            getattr(mgr, "source_override", None) if mgr is not None else None,
            getattr(mgr, "_resolved_source", None) if mgr is not None else None,
            getattr(vs, "source", None) if vs is not None else None,
        ):
            ep = extract_normalized_endpoint(src)
            if ep is not None:
                by_ep.setdefault(ep, match)
            usb_idx = _parse_usb_index(src)
            if usb_idx is not None:
                by_usb.setdefault(usb_idx, (match, dev_name))
        if dev_name is not None:
            by_dev.setdefault(dev_name, match)
        if synthetic is None and _is_synthetic(cfg):
            synthetic = match
    return by_ep, by_usb, by_dev, synthetic


def _device_endpoint(dev: dict[str, Any]) -> tuple[str, int] | None:
    ep = extract_normalized_endpoint(dev.get("source"))
    if ep is not None:
        return ep
    ip_raw, port_raw = dev.get("ip"), dev.get("port")
    if isinstance(ip_raw, str) and ip_raw.strip():
        port = port_raw if (isinstance(port_raw, int) and not isinstance(port_raw, bool) and port_raw > 0) else 554
        return ip_raw.strip().lower().strip("[]"), port
    return None


def _ipv4_subnet_24(host: str | None) -> str | None:
    if not host:
        return None
    try:
        addr = ipaddress.ip_address(host.strip().strip("[]"))
    except ValueError:
        return None
    if not isinstance(addr, ipaddress.IPv4Address):
        return None
    parts = str(addr).split(".")
    return ".".join(parts[:3])


def _uri_path(source: Any) -> str:
    if not isinstance(source, str) or "://" not in source:
        return ""
    try:
        return urlsplit(source.strip()).path.rstrip("/").lower()
    except ValueError:
        return ""


def _build_suggested_rebind_source(source: str, new_ip: str, new_port: int | None = None) -> str:
    """Preview masked URI with host replaced while keeping scheme, user, :****@, path, query."""
    try:
        parts = urlsplit(source.strip())
    except ValueError:
        return source
    if not parts.scheme or not parts.netloc:
        return source
    userinfo, sep, hostport = parts.netloc.rpartition("@")
    try:
        orig_port = urlsplit(f"{parts.scheme}://{hostport}").port
    except ValueError:
        orig_port = None
    eff_port = new_port if new_port is not None else orig_port
    host_fmt = f"[{new_ip}]" if ":" in new_ip and not new_ip.startswith("[") else new_ip
    new_hostport = f"{host_fmt}:{eff_port}" if eff_port is not None else host_fmt
    if sep and userinfo:
        user, has_col, pwd = userinfo.partition(":")
        safe_userinfo = f"{user}:****" if (has_col and pwd and not pwd.startswith("${")) else userinfo
        new_netloc = f"{safe_userinfo}@{new_hostport}"
    else:
        new_netloc = new_hostport
    return urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))


def _is_camera_offline_for_rebind(cam_id: str, cfg: dict[str, Any], pool: Any) -> bool:
    """Only propose rebind candidates for enabled network cameras that are offline/errored."""
    if cfg.get("enabled") is False:
        return False
    health_mgr = getattr(pool, "health_manager", None) if pool is not None else None
    if health_mgr is None:
        from dashboard.services.camera_diagnostics import CameraHealthManager
        health_mgr = CameraHealthManager()
    rep = health_mgr.get_health(cam_id) if hasattr(health_mgr, "get_health") else None
    status = str(getattr(rep, "status", None) or cfg.get("status") or "").lower()
    if status == "online":
        return False
    streams = getattr(pool, "streams", None)
    mgr = streams.get(cam_id) if isinstance(streams, dict) else None
    if mgr is not None and bool(getattr(mgr, "is_running", False)) and status not in ("error", "offline", "degraded", "reconnecting"):
        return False
    return True


def _match_rebind_tier(
    dev: dict[str, Any], dev_ep: tuple[str, int], cfg: dict[str, Any], cfg_ep: tuple[str, int],
) -> tuple[int, str, str]:
    raw_dev_det = dev.get("details")
    raw_cfg_det = cfg.get("details")
    dev_det: dict[str, Any] = raw_dev_det if isinstance(raw_dev_det, dict) else {}
    cfg_det: dict[str, Any] = raw_cfg_det if isinstance(raw_cfg_det, dict) else {}
    dev_mac, cfg_mac = _normalize_mac(dev_det.get("mac")), _normalize_mac(cfg_det.get("mac"))
    dev_uuid = str(dev_det.get("onvif_uuid") or "").strip().lower()
    cfg_uuid = str(cfg_det.get("onvif_uuid") or "").strip().lower()
    dev_vendor = str(dev_det.get("vendor") or "").strip().lower()
    cfg_vendor = str(cfg_det.get("vendor") or "").strip().lower()
    dev_serial = str(dev_det.get("serial") or "").strip().lower()
    cfg_serial = str(cfg_det.get("serial") or "").strip().lower()
    if dev_mac and cfg_mac and dev_mac == cfg_mac:
        return 1, "mac_match", "high"
    if dev_uuid and cfg_uuid and dev_uuid == cfg_uuid:
        return 1, "onvif_uuid_match", "high"
    if dev_vendor and cfg_vendor and dev_serial and cfg_serial and (dev_vendor, dev_serial) == (cfg_vendor, cfg_serial):
        return 1, "serial_match", "high"
    same_subnet = bool(_ipv4_subnet_24(dev_ep[0]) and _ipv4_subnet_24(dev_ep[0]) == _ipv4_subnet_24(cfg_ep[0]))
    if not (same_subnet and dev_ep[1] == cfg_ep[1]):
        return 0, "", ""
    dev_model, cfg_model = str(dev_det.get("model") or "").strip().lower(), str(cfg_det.get("model") or "").strip().lower()
    dev_preset, cfg_preset = str(dev_det.get("preset") or "").strip().lower(), str(cfg_det.get("preset") or "").strip().lower()
    dev_path, cfg_path = _uri_path(dev.get("source")), _uri_path(cfg.get("source"))
    hint_match = (
        (dev_model and cfg_model and dev_model == cfg_model)
        or (dev_vendor and cfg_vendor and dev_vendor == cfg_vendor)
        or (dev_preset and cfg_preset and dev_preset == cfg_preset)
        or (dev_path and cfg_path and dev_path == cfg_path and dev_path not in ("/", "/live"))
    )
    return (2, "subnet_profile_match", "medium") if hint_match else (0, "", "")


def _score_rebind_pair(dev: dict[str, Any], dev_ep: tuple[str, int], cam_id: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    cfg_ep = extract_normalized_endpoint(cfg.get("source"))
    if cfg_ep is None or cfg_ep == dev_ep:
        return None
    tier, reason, confidence = _match_rebind_tier(dev, dev_ep, cfg, cfg_ep)
    if tier == 0:
        return None
    return {
        "camera_id": cam_id,
        "camera_name": str(cfg.get("name") or cam_id),
        "old_ip": cfg_ep[0],
        "new_ip": dev_ep[0],
        "port": dev_ep[1],
        "tier": tier,
        "confidence": confidence,
        "reason": reason,
        "suggested_source": _build_suggested_rebind_source(str(cfg.get("source") or ""), dev_ep[0]),
    }


def find_rebind_candidate(
    dev: dict[str, Any], configs: dict[str, dict[str, Any]], pool: Any,
) -> dict[str, Any] | None:
    """Find best offline network camera rebind candidate (Tier 1 identity > Tier 2 subnet/hint)."""
    dev_ep = _device_endpoint(dev)
    if dev_ep is None:
        return None
    best: dict[str, Any] | None = None
    for cam_id, cfg in configs.items():
        if not _is_camera_offline_for_rebind(cam_id, cfg, pool):
            continue
        cand = _score_rebind_pair(dev, dev_ep, cam_id, cfg)
        if cand is not None and (best is None or cand["tier"] < best["tier"]):
            best = cand
            if best["tier"] == 1:
                break
    return best


def annotate_discovered_cameras(devices: list[dict[str, Any]], pool: Any) -> list[dict[str, Any]]:
    """Stamp ``already_added``, ``matched_camera_id``, ``matched_camera_name``, and ``rebind_candidate``."""
    configs, streams = _snapshot_pool_state(pool)
    by_ep, by_usb, by_dev, synthetic = _build_pool_index(configs, streams)
    annotated: list[dict[str, Any]] = []
    for dev in devices:
        match: _CameraMatch | None = None
        ep = _device_endpoint(dev)
        if ep is not None:
            match = by_ep.get(ep)
        elif _is_docker_notice(dev):
            match = None
        elif _is_synthetic(dev):
            match = synthetic
        else:
            usb_idx = _parse_usb_index(dev.get("source"))
            dev_name = _normalized_device_name(dev)
            usb_hit = by_usb.get(usb_idx) if usb_idx is not None else None
            if usb_hit is not None:
                cand_match, cand_dev = usb_hit
                if not (dev_name and cand_dev and dev_name != cand_dev):
                    match = cand_match
            if match is None and dev_name is not None:
                match = by_dev.get(dev_name)
        rebind = None if match is not None else find_rebind_candidate(dev, configs, pool)
        annotated.append({
            **dev,
            "already_added": match is not None,
            "matched_camera_id": match[0] if match is not None else None,
            "matched_camera_name": match[1] if match is not None else None,
            "rebind_candidate": rebind,
        })
    return annotated
