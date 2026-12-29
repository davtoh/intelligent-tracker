"""SSRF, DNS rebinding, redirect-blocking, and bounded-read tests for ONVIF HTTP transport."""

from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from intelligent_tracker.discovery.onvif_http import default_soap_transport
from intelligent_tracker.discovery.onvif_soap import validate_onvif_url


def _make_redirect_headers(location: str) -> Message:
    msg = Message()
    msg["Location"] = location
    return msg


def _make_ssrf_handler(target_hits: list[str], port_box: list[int]) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            routes = {
                "/target": (200, None, b"should-not-hit"),
                "/redir-meta": (302, "http://169.254.169.254/latest", b""),
                "/redir-local": (302, f"http://127.0.0.1:{port_box[0]}/target", b""),
                "/big": (200, None, b"X" * 128),
            }
            if self.path == "/target":
                target_hits.append(self.path)
            code, loc, body = routes.get(self.path, (200, None, b"ok"))
            self.send_response(code)
            if loc:
                self.send_header("Location", loc)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, _fmt: str, *_args: object) -> None:
            return

    return _Handler


class TestOnvifSsrfHardening(unittest.TestCase):
    def test_ssrf_blocks_non_canonical_ips_and_ipv6_variants(self) -> None:
        bad_urls = (
            "http://2130706433/onvif",
            "http://2852039166/latest",
            "http://0x7f000001/onvif",
            "http://0xa9.0xfe.0xa9.0xfe/",
            "http://0177.0.0.1/onvif",
            "http://017700000001/",
            "http://127.1/onvif",
            "http://169.254.43518/",
            "http://[::ffff:127.0.0.1]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[2002:a9fe:a9fe::]/",
            "http://[fd00:ec2::254]/",
            "http://[fe80::1%25eth0]/",
            "http://0.1.2.3/onvif",
            "http://metadata.goog./",
            "http://localhost./onvif",
            "http://cam.localhost/onvif",
        )
        for bad in bad_urls:
            with self.subTest(url=bad), self.assertRaises(ValueError):
                validate_onvif_url(bad)

    def test_ssrf_validates_dns_resolutions_and_fails_closed(self) -> None:
        ok_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 80))]
        mixed_info = ok_info + [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        meta_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
        with patch("intelligent_tracker.discovery.onvif_http.socket.getaddrinfo", return_value=ok_info):
            self.assertEqual(validate_onvif_url("http://cam.lan/onvif"), "http://cam.lan/onvif")
        for label, infos in (("mixed", mixed_info), ("meta", meta_info)):
            with self.subTest(dns=label):
                with patch("intelligent_tracker.discovery.onvif_http.socket.getaddrinfo", return_value=infos):
                    with self.assertRaises(ValueError):
                        validate_onvif_url("http://cam.lan/onvif")
        with patch("intelligent_tracker.discovery.onvif_http.socket.getaddrinfo", side_effect=socket.gaierror("nope")):
            with self.assertRaises(ValueError):
                validate_onvif_url("http://missing.invalid/onvif")

    def test_default_transport_blocks_redirects_and_bounds_body_size(self) -> None:
        target_hits: list[str] = []
        port_box: list[int] = [0]
        srv = HTTPServer(("127.0.0.1", 0), _make_ssrf_handler(target_hits, port_box))
        port_box[0] = srv.server_port
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{srv.server_port}"
            with self.assertRaisesRegex(ValueError, "SSRF"):
                default_soap_transport(f"{base}/redir-meta", b"", {}, 2.0, allow_loopback=True)
            status, _hdrs, _body = default_soap_transport(f"{base}/redir-local", b"", {}, 2.0, allow_loopback=True)
            self.assertEqual((status, target_hits), (302, []))
            with self.assertRaisesRegex(ValueError, "maximum size"):
                default_soap_transport(f"{base}/big", b"", {}, 2.0, allow_loopback=True, max_bytes=32)
            status_ok, _hdrs, body_ok = default_soap_transport(f"{base}/ok", b"", {}, 2.0, allow_loopback=True, max_bytes=32)
            self.assertEqual((status_ok, body_ok), (200, b"ok"))
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2.0)

    def test_default_transport_blocks_loopback_redirect_when_disallowed(self) -> None:
        err_302 = urllib.error.HTTPError(
            "http://192.168.1.50/onvif",
            302,
            "Found",
            _make_redirect_headers("http://127.0.0.1/admin"),
            io.BytesIO(b""),
        )
        fake_opener = MagicMock()
        fake_opener.open.side_effect = err_302
        with patch("intelligent_tracker.discovery.onvif_http.urllib.request.build_opener", return_value=fake_opener):
            with self.assertRaisesRegex(ValueError, "Loopback"):
                default_soap_transport("http://192.168.1.50/onvif", b"", {}, 2.0)

    def test_default_transport_bounds_http_error_body(self) -> None:
        err_500 = urllib.error.HTTPError(
            "http://192.168.1.50/onvif",
            500,
            "Server Error",
            Message(),
            io.BytesIO(b"E" * 64),
        )
        fake_opener = MagicMock()
        fake_opener.open.side_effect = err_500
        with patch("intelligent_tracker.discovery.onvif_http.urllib.request.build_opener", return_value=fake_opener):
            with self.assertRaisesRegex(ValueError, "maximum size"):
                default_soap_transport("http://192.168.1.50/onvif", b"", {}, 2.0, max_bytes=16)


if __name__ == "__main__":
    unittest.main()
