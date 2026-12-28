"""Stdlib ONVIF SOAP Client with WS-Security SHA-1 Digest & HTTP Digest Fallback.

Supports SSRF-validated calls to GetDeviceInformation, GetCapabilities,
GetProfiles, and GetStreamUri while scrubbing all credentials via uri_redaction.
"""

import base64
from collections.abc import Callable
from datetime import datetime, timezone
import hashlib
import ipaddress
import os
import re
from typing import Any, Optional
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from intelligent_tracker.video.uri_redaction import (
    has_embedded_password,
    redact_source_uri,
    redact_text_credentials,
)

SoapTransport = Callable[[str, bytes, dict[str, str], float], tuple[int, dict[str, str], bytes]]

_METADATA_HOSTS = frozenset({"metadata.goog", "instance-data"})
_INTERNAL_SUFFIX = ".internal"
_AWS_V6_METADATA = ipaddress.ip_network("fd00:ec2::/32")
_DIGEST_KV_RE = re.compile(r'([a-zA-Z0-9_-]+)=(?:"([^"]*)"|([^,\s]+))')

_SOAP_NS_DEVICE = "http://www.onvif.org/ver10/device/wsdl"
_SOAP_NS_MEDIA = "http://www.onvif.org/ver10/media/wsdl"
_SOAP_NS_SCHEMA = "http://www.onvif.org/ver10/schema"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _scrub_error(err: Any, password: str = "") -> str:
    text = redact_text_credentials(err)
    if password:
        text = text.replace(password, "****")
    return text


def validate_onvif_url(url: str, *, allow_loopback: bool = False) -> str:
    """Validate ONVIF endpoint scheme and reject metadata, multicast, and loopback (unless allowed)."""
    cleaned = str(url or "").strip()
    try:
        parts = urlsplit(cleaned)
    except ValueError as exc:
        raise ValueError(f"Malformed ONVIF URL: {redact_text_credentials(exc)}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("ONVIF endpoint must use http:// or https:// with a valid host")
    host = parts.hostname.lower().strip("[]")
    if host in _METADATA_HOSTS or host.endswith(_INTERNAL_SUFFIX):
        raise ValueError("ONVIF endpoint host is blocked by SSRF policy")
    if host == "localhost" and not allow_loopback:
        raise ValueError("Loopback ONVIF endpoints are blocked")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return cleaned
    if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
        raise ValueError("ONVIF endpoint IP range is blocked by SSRF policy")
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _AWS_V6_METADATA:
        raise ValueError("ONVIF endpoint IP range is blocked by SSRF policy")
    if ip_obj.is_loopback and not allow_loopback:
        raise ValueError("Loopback ONVIF endpoints are blocked")
    return cleaned


def build_ws_security_header(
    username: str,
    password: str,
    *,
    nonce_bytes: Optional[bytes] = None,
    created: Optional[str] = None,
) -> str:
    """Build OASIS WS-Security UsernameToken SHA-1 PasswordDigest SOAP Header XML."""
    raw_nonce = nonce_bytes if nonce_bytes is not None else os.urandom(16)
    ts = created or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_digest = hashlib.sha1(raw_nonce + ts.encode("utf-8") + password.encode("utf-8")).digest()
    digest_b64 = base64.b64encode(raw_digest).decode("ascii")
    nonce_b64 = base64.b64encode(raw_nonce).decode("ascii")
    return (
        "<s:Header>"
        '<wsse:Security s:mustUnderstand="1" '
        'xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
        'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{xml_escape(username)}</wsse:Username>"
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f"{digest_b64}</wsse:Password>"
        '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f"{nonce_b64}</wsse:Nonce>"
        f"<wsu:Created>{ts}</wsu:Created>"
        "</wsse:UsernameToken>"
        "</wsse:Security>"
        "</s:Header>"
    )


def _wrap_soap_envelope(body_xml: str, security_header: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        f'xmlns:tds="{_SOAP_NS_DEVICE}" xmlns:trt="{_SOAP_NS_MEDIA}" xmlns:tt="{_SOAP_NS_SCHEMA}">'
        f"{security_header}<s:Body>{body_xml}</s:Body></s:Envelope>"
    )


def _parse_digest_challenge(header_val: str) -> dict[str, str]:
    if not header_val or not header_val.strip().lower().startswith("digest "):
        return {}
    params: dict[str, str] = {}
    for key, quoted, bare in _DIGEST_KV_RE.findall(header_val):
        params[key.lower()] = quoted if quoted else bare
    return params


def _hash_algo(algo: str) -> Any:
    return hashlib.sha256 if "sha-256" in algo.lower() else hashlib.md5


def _build_digest_auth_header(
    method: str, uri: str, username: str, password: str,
    challenge: dict[str, str], nc: str = "00000001", cnonce: Optional[str] = None,
) -> str:
    realm, nonce = challenge.get("realm", ""), challenge.get("nonce", "")
    algo = challenge.get("algorithm", "MD5")
    hasher = _hash_algo(algo)
    cnonce_val = cnonce or os.urandom(8).hex()
    ha1 = hasher(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()
    if algo.lower().endswith("-sess"):
        ha1 = hasher(f"{ha1}:{nonce}:{cnonce_val}".encode("utf-8")).hexdigest()
    ha2 = hasher(f"{method}:{uri}".encode("utf-8")).hexdigest()
    qop_opts = [q.strip() for q in challenge.get("qop", "").split(",") if q.strip()]
    qop = "auth" if "auth" in qop_opts else ""
    if qop:
        response = hasher(f"{ha1}:{nonce}:{nc}:{cnonce_val}:{qop}:{ha2}".encode("utf-8")).hexdigest()
        parts = [
            f'username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"',
            f'uri="{uri}"', f'response="{response}"', f'qop={qop}', f"nc={nc}", f'cnonce="{cnonce_val}"',
        ]
    else:
        response = hasher(f"{ha1}:{nonce}:{ha2}".encode("utf-8")).hexdigest()
        parts = [f'username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"', f'response="{response}"']
    if "opaque" in challenge:
        parts.append(f'opaque="{challenge["opaque"]}"')
    if "algorithm" in challenge:
        parts.append(f"algorithm={algo}")
    return "Digest " + ", ".join(parts)


def _default_transport(url: str, data: bytes, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else ())}
        return int(exc.code), hdrs, exc.read() if exc.fp else b""


def _send_soap_request(
    url: str, body_xml: str, *, action: str = "", username: str = "", password: str = "",
    timeout: float = 3.0, transport: Optional[SoapTransport] = None, allow_loopback: bool = False,
) -> tuple[int, str, str]:
    safe_url = validate_onvif_url(url, allow_loopback=allow_loopback)
    sender = transport or _default_transport
    has_creds = bool(username or password)
    sec_header = build_ws_security_header(username, password) if has_creds else ""
    auth_method = "ws_security" if has_creds else "none"
    content_type = f'application/soap+xml; charset=utf-8; action="{action}"' if action else "application/soap+xml; charset=utf-8"
    headers = {"Content-Type": content_type}
    status, resp_hdrs, resp_body = sender(safe_url, _wrap_soap_envelope(body_xml, sec_header).encode("utf-8"), headers, timeout)
    www_auth = next((v for k, v in resp_hdrs.items() if k.lower() == "www-authenticate"), "")
    if status == 401 and has_creds and www_auth.lower().startswith("digest "):
        challenge = _parse_digest_challenge(www_auth)
        parts = urlsplit(safe_url)
        req_uri = parts.path or "/"
        if parts.query:
            req_uri = f"{req_uri}?{parts.query}"
        headers["Authorization"] = _build_digest_auth_header("POST", req_uri, username, password, challenge)
        status, _, resp_body = sender(safe_url, _wrap_soap_envelope(body_xml).encode("utf-8"), headers, timeout)
        auth_method = "http_digest"
    return status, resp_body.decode("utf-8", errors="ignore"), auth_method


def _find_child_text(root: ET.Element, target: str) -> str:
    for elem in root.iter():
        if _local_tag(elem.tag) == target and elem.text and elem.text.strip():
            return elem.text.strip()
    return ""


def parse_device_information(xml_text: str) -> dict[str, str]:
    """Extract manufacturer, model, firmware, serial, and hardware ID from SOAP XML."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return {}
    mapping = {
        "manufacturer": "Manufacturer", "model": "Model", "firmware_version": "FirmwareVersion",
        "serial_number": "SerialNumber", "hardware_id": "HardwareId",
    }
    return {k: v for k, tag in mapping.items() if (v := _find_child_text(root, tag))}


def parse_media_xaddr(xml_text: str) -> Optional[str]:
    """Extract Media service XAddr from GetCapabilities response XML."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return None
    for elem in root.iter():
        if _local_tag(elem.tag) == "Media":
            xaddr = _find_child_text(elem, "XAddr")
            if xaddr:
                return xaddr
    return None


def parse_profiles(xml_text: str) -> list[dict[str, Any]]:
    """Extract ONVIF media profiles (token, name, encoding, width, height)."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return []
    profiles: list[dict[str, Any]] = []
    for elem in root.iter():
        if _local_tag(elem.tag) != "Profiles":
            continue
        token = elem.attrib.get("token", "").strip()
        if not token:
            continue
        width_s, height_s = _find_child_text(elem, "Width"), _find_child_text(elem, "Height")
        profiles.append({
            "token": token,
            "name": _find_child_text(elem, "Name") or token,
            "encoding": _find_child_text(elem, "Encoding") or None,
            "width": int(width_s) if width_s.isdigit() else None,
            "height": int(height_s) if height_s.isdigit() else None,
        })
    return profiles


def parse_stream_uri(xml_text: str) -> Optional[str]:
    """Extract RTSP stream URI from GetStreamUri SOAP response XML."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return None
    return _find_child_text(root, "Uri") or None


def _stream_uri_body(profile_token: str) -> str:
    return (
        "<trt:GetStreamUri>"
        "<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
        "<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
        f"<trt:ProfileToken>{xml_escape(profile_token)}</trt:ProfileToken>"
        "</trt:GetStreamUri>"
    )


def _fetch_streams(
    media_url: str, profiles: list[dict[str, Any]], *, username: str, password: str,
    timeout: float, transport: Optional[SoapTransport], allow_loopback: bool,
) -> list[dict[str, Any]]:
    streams: list[dict[str, Any]] = []
    for idx, prof in enumerate(profiles[:2]):
        status, body, _ = _send_soap_request(
            media_url, _stream_uri_body(prof["token"]),
            action=f"{_SOAP_NS_MEDIA}/GetStreamUri", username=username, password=password,
            timeout=timeout, transport=transport, allow_loopback=allow_loopback,
        )
        raw_uri = parse_stream_uri(body) if 200 <= status < 300 else None
        if raw_uri:
            streams.append({
                "role": "main" if idx == 0 else "sub",
                "profile_token": prof["token"],
                "uri": redact_source_uri(raw_uri),
                "has_credentials": has_embedded_password(raw_uri),
            })
    return streams


def probe_onvif_device_details(
    xaddr: str, username: str = "", password: str = "", timeout: float = 3.0,
    transport: Optional[SoapTransport] = None, allow_loopback: bool = False,
) -> dict[str, Any]:
    """Probe ONVIF device info, media capabilities, profiles, and main/sub RTSP URIs."""
    safe_xaddr = redact_source_uri(xaddr)
    try:
        valid_xaddr = validate_onvif_url(xaddr, allow_loopback=allow_loopback)
        s_info, b_info, auth_method = _send_soap_request(
            valid_xaddr, "<tds:GetDeviceInformation/>",
            action=f"{_SOAP_NS_DEVICE}/GetDeviceInformation",
            username=username, password=password, timeout=timeout, transport=transport, allow_loopback=allow_loopback,
        )
        if s_info >= 400:
            return {"success": False, "xaddr": safe_xaddr, "auth_method": auth_method, "http_status": s_info, "device_info": {}, "profiles": [], "streams": [], "error": f"ONVIF device returned HTTP {s_info}"}
        device_info = parse_device_information(b_info)
        s_cap, b_cap, _ = _send_soap_request(
            valid_xaddr, "<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>",
            action=f"{_SOAP_NS_DEVICE}/GetCapabilities",
            username=username, password=password, timeout=timeout, transport=transport, allow_loopback=allow_loopback,
        )
        media_raw = (parse_media_xaddr(b_cap) if 200 <= s_cap < 300 else None) or valid_xaddr
        media_valid = validate_onvif_url(media_raw, allow_loopback=allow_loopback)
        s_prof, b_prof, _ = _send_soap_request(
            media_valid, "<trt:GetProfiles/>",
            action=f"{_SOAP_NS_MEDIA}/GetProfiles",
            username=username, password=password, timeout=timeout, transport=transport, allow_loopback=allow_loopback,
        )
        profiles = parse_profiles(b_prof) if 200 <= s_prof < 300 else []
        streams = _fetch_streams(
            media_valid, profiles,
            username=username, password=password, timeout=timeout, transport=transport, allow_loopback=allow_loopback,
        )
        return {
            "success": True, "xaddr": safe_xaddr, "media_xaddr": redact_source_uri(media_valid),
            "auth_method": auth_method, "device_info": device_info, "profiles": profiles,
            "streams": streams, "error": None,
        }
    except Exception as exc:
        return {"success": False, "xaddr": safe_xaddr, "device_info": {}, "profiles": [], "streams": [], "error": _scrub_error(exc, password=password)}
