"""Regression tests for DisplayCAL.worker.http_request."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
import urllib.request

import pytest

from DisplayCAL import worker


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.startswith("/step1"):
            self.send_response(301)
            self.send_header("Location", "/step2?x=1")
            self.end_headers()
        elif self.path.startswith("/step2"):
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
        elif self.path == "/final":
            payload = json.dumps([{"ok": True}]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path.startswith("/loop"):
            self.send_response(302)
            self.send_header("Location", "/loop")
            self.end_headers()
        elif self.path == "/post302-done":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"GET_AFTER_302")
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"<script>bad()</script>not found")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if self.path == "/post302":
            self.send_response(302)
            self.send_header("Location", "/post302-done")
            self.end_headers()
        elif self.path in ("/post307", "/post308"):
            self.send_response(307 if self.path == "/post307" else 308)
            self.send_header("Location", "/post307-target")
            self.end_headers()
        elif self.path == "/post307-target":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"POST:" + body)


@pytest.mark.parametrize(
    ("domain", "expected_url"),
    [
        ("example.test", "http://example.test/VERSION"),
        ("https://example.test", "https://example.test/VERSION"),
    ],
    ids=["plain-http", "explicit-https"],
)
def test_http_request_preserves_http_default_and_accepts_https(
    monkeypatch: pytest.MonkeyPatch, domain: str, expected_url: str
) -> None:
    """Plain hosts use HTTP while explicit https:// URLs use HTTPS."""
    seen: list[urllib.request.Request] = []

    class _DummyResponse:
        status = 200
        reason = "OK"

        def read(self) -> bytes:
            return b"ok"

    def fake_open(req: urllib.request.Request) -> _DummyResponse:
        seen.append(req)
        return _DummyResponse()

    monkeypatch.setattr(worker._HTTP_OPENER, "open", fake_open)
    resp = worker.http_request(None, domain, "GET", "/VERSION", silent=True)
    assert resp is not False
    assert resp.read() == b"ok"
    assert len(seen) == 1
    assert seen[0].full_url == expected_url
    assert seen[0].get_method() == "GET"


def test_http_request_rejects_unsupported_scheme() -> None:
    """Non-HTTP(S) schemes fail cleanly instead of opening local files."""
    assert (
        worker.http_request(None, "file:///etc", "GET", "/passwd", silent=True) is False
    )


def test_http_request_follows_redirects_and_decodes_error_html() -> None:
    """http_request follows 301/302/307 redirects and handles 4xx bodies cleanly."""
    with socketserver.TCPServer(("127.0.0.1", 0), _RedirectHandler) as srv:
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            domain = f"http://127.0.0.1:{port}"
            resp = worker.http_request(
                None, domain, "GET", "/step1", {"foo": "bar"}, silent=True
            )
            assert resp is not False
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == [{"ok": True}]

            resp_302 = worker.http_request(
                None, domain, "POST", "/post302", {"a": "1"}, silent=True
            )
            assert resp_302 is not False
            assert resp_302.read() == b"GET_AFTER_302"

            resp_307 = worker.http_request(
                None, domain, "POST", "/post307", {"a": "1"}, silent=True
            )
            assert resp_307 is not False
            assert resp_307.read() == b"POST:a=1"

            resp_308 = worker.http_request(
                None, domain, "POST", "/post308", {"a": "1"}, silent=True
            )
            assert resp_308 is not False
            assert resp_308.read() == b"POST:a=1"

            assert (
                worker.http_request(None, domain, "GET", "/loop", silent=True) is False
            )
            assert (
                worker.http_request(None, domain, "GET", "/missing", silent=True)
                is False
            )
        finally:
            srv.shutdown()
