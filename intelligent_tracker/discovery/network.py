"""Network Scanning & Subnet Inspection Utilities.

Provides lightweight socket probes to check TCP port accessibility and
generate candidate IP addresses in local subnets for LAN discovery.
"""

import os
from pathlib import Path
import re
import socket
import subprocess
from typing import Dict, List, Optional, Tuple

_ARP_LINE_RE = re.compile(
    r"(\d{1,3}(?:\.\d{1,3}){3})\s+(?:[a-zA-Z0-9_]+\s+)*?([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})"
)
_ZERO_OR_BROADCAST_MACS = frozenset({"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"})


def _normalize_arp_mac(raw: str) -> Optional[str]:
    mac = raw.strip().lower().replace("-", ":")
    if len(mac) != 17 or mac in _ZERO_OR_BROADCAST_MACS:
        return None
    return mac


def _read_proc_net_arp() -> Dict[str, str]:
    table: Dict[str, str] = {}
    proc_arp = Path("/proc/net/arp")
    if not proc_arp.exists():
        return table
    try:
        lines = proc_arp.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]
    except OSError:
        return table
    for line in lines:
        parts = line.split()
        if len(parts) >= 4:
            mac = _normalize_arp_mac(parts[3])
            if mac:
                table[parts[0]] = mac
    return table


def get_arp_table(timeout: float = 1.0) -> Dict[str, str]:
    """Return bounded best-effort IPv4 -> lowercase colon-separated MAC map from OS ARP cache."""
    if os.name != "nt":
        proc_table = _read_proc_net_arp()
        if proc_table:
            return proc_table
    cmd = ["arp", "-a"]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=max(0.2, float(timeout)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    table: Dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        match = _ARP_LINE_RE.search(line)
        if not match:
            continue
        mac = _normalize_arp_mac(match.group(2))
        if mac:
            table[match.group(1)] = mac
    return table


def lookup_arp_mac(ip: str, timeout: float = 1.0) -> Optional[str]:
    """Best-effort single-IP lookup in the local OS ARP/neighbor cache."""
    target = (ip or "").strip().strip("[]")
    if not target or target.startswith("127."):
        return None
    return get_arp_table(timeout=timeout).get(target)


def check_port_open(ip: str, port: int, timeout: float = 0.25) -> bool:
    """Check if TCP port is open on specified IPv4, IPv6, or hostname with short timeout."""
    host = ip.strip().strip("[]")
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _determine_local_ip() -> str:
    """Determines the local non-loopback IPv4 address."""
    local_ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        try:
            local_ip = socket.gethostbyname(socket.gethostname())
        except Exception:
            local_ip = "127.0.0.1"
    return local_ip


def _generate_subnet_candidates(local_ip: str, max_hosts: int) -> List[str]:
    """Generates prioritized candidate host IPs in the local /24 subnet."""
    parts = local_ip.split(".")
    prefix = ".".join(parts[:3])
    current_host = int(parts[3])

    candidates: List[str] = []

    # 1. Immediate neighbors around local host IP first for speed
    for offset in range(-15, 16):
        h = current_host + offset
        if 1 <= h <= 254:
            candidates.append(f"{prefix}.{h}")

    # 2. Common gateway, router, and static camera device IPs
    for common in [1, 2, 10, 20, 50, 100, 200, 254]:
        ip_str = f"{prefix}.{common}"
        if ip_str not in candidates:
            candidates.append(ip_str)

    # 3. Remaining hosts up to max_hosts
    for h in range(1, 255):
        ip_str = f"{prefix}.{h}"
        if ip_str not in candidates:
            candidates.append(ip_str)
        if len(candidates) >= max_hosts:
            break

    return candidates


def get_local_subnet_ips(max_hosts: int = 64) -> Tuple[str, List[str]]:
    """
    Determines the local non-loopback IPv4 address and generates
    candidate host IPs in the local /24 subnet.
    """
    local_ip = _determine_local_ip()
    if local_ip.startswith("127."):
        return local_ip, ["127.0.0.1"]

    candidates = _generate_subnet_candidates(local_ip, max_hosts)
    return local_ip, candidates

