"""Normalize discovered camera endpoints and annotate matches against CameraPool."""

from contextlib import nullcontext
from typing import Any
from urllib.parse import urlsplit

DEFAULT_SCHEME_PORTS: dict[str, int] = {
    "rtsp": 554, "rtsps": 322, "http": 80, "https": 443, "rtmp": 1935, "rtmps": 443,
}
_CameraMatch = tuple[str, str]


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


def annotate_discovered_cameras(devices: list[dict[str, Any]], pool: Any) -> list[dict[str, Any]]:
    """Stamp ``already_added``, ``matched_camera_id``, and ``matched_camera_name`` onto devices."""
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
        annotated.append({
            **dev,
            "already_added": match is not None,
            "matched_camera_id": match[0] if match is not None else None,
            "matched_camera_name": match[1] if match is not None else None,
        })
    return annotated
