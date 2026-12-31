"""Unit tests for SSRF-guarded, DNS-rebinding-resistant HTTPS documentation fetcher."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpcore
import httpx
import pytest

from app.core.errors import ValidationDomainError
from app.services.ingestion.url_fetcher import (
    _PinnedDnsSyncBackend,
    fetch_documentation_url,
    resolve_and_validate_host,
)


def _mock_dns(ip: str) -> Any:
    def _resolver(_host: str, _port: int, **_kwargs: Any) -> list[tuple[Any, ...]]:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 0, "", (ip, 443))]

    return _resolver


def test_url_fetcher_rejects_http_credentials_localhost_private_loopback_metadata() -> None:
    # HTTP forbidden
    with pytest.raises(ValidationDomainError, match="Only HTTPS"):
        fetch_documentation_url("http://docs.example.com/api.md")

    # Credentials in URL forbidden
    with pytest.raises(ValidationDomainError, match="Credentials"):
        fetch_documentation_url("https://user:pass@docs.example.com/api.md")

    # Localhost & internal suffixes forbidden
    for bad_host in (
        "https://localhost/docs.md",
        "https://api.localhost/docs.md",
        "https://service.internal/docs.md",
        "https://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValidationDomainError, match="Blocked local or internal"):
            fetch_documentation_url(bad_host)

    # Literal & DNS-resolved non-public IPs forbidden
    for bad_ip in (
        "127.0.0.1",
        "10.0.0.8",
        "172.16.4.12",
        "192.168.1.50",
        "169.254.169.254",
        "100.100.100.200",
        "::1",
        "fe80::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ):
        with pytest.raises(ValidationDomainError, match="Blocked"):
            resolve_and_validate_host("docs.example.com", 443, resolver=_mock_dns(bad_ip))

    # Direct IPv6 loopback URL rejected
    with pytest.raises(ValidationDomainError, match="Blocked"):
        fetch_documentation_url("https://[::1]/docs.md")

    # Direct metadata IP URL rejected
    with pytest.raises(ValidationDomainError, match="Blocked"):
        fetch_documentation_url("https://169.254.169.254/latest/meta-data/")


def test_url_fetcher_public_https_success_and_no_credentials_forwarded() -> None:
    captured_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/markdown; charset=utf-8"},
            content=b"# Partner API\n\nGET /v1/orders returns order details.\n",
        )

    res = fetch_documentation_url(
        "https://docs.partner.example/reference/orders.md#top",
        resolver=_mock_dns("93.184.216.34"),
        transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_handler),
    )
    assert res.source_type == "markdown"
    assert res.suggested_filename == "orders.md"
    assert res.final_url == "https://docs.partner.example/reference/orders.md"
    assert res.pinned_ip == "93.184.216.34"
    lowered = {k.lower() for k in captured_headers}
    assert "authorization" not in lowered
    assert "cookie" not in lowered


def test_url_fetcher_redirect_validation_blocks_ssrf_and_excessive_hops() -> None:
    # Redirect target pointing to private/metadata IP is blocked before second hop connects
    def _ssrf_redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})

    with pytest.raises(ValidationDomainError, match="Blocked"):
        fetch_documentation_url(
            "https://docs.partner.example/start",
            resolver=_mock_dns("93.184.216.34"),
            transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_ssrf_redirect),
        )

    # Redirect downgrade to HTTP is blocked
    def _http_redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"Location": "http://docs.partner.example/plain"})

    with pytest.raises(ValidationDomainError, match="Only HTTPS"):
        fetch_documentation_url(
            "https://docs.partner.example/start",
            resolver=_mock_dns("93.184.216.34"),
            transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_http_redirect),
        )

    # More than 3 redirects rejected
    hop = {"count": 0}

    def _too_many_redirects(request: httpx.Request) -> httpx.Response:
        hop["count"] += 1
        return httpx.Response(
            302,
            headers={"Location": f"https://docs.partner.example/step/{hop['count']}"},
        )

    with pytest.raises(ValidationDomainError, match="maximum redirects"):
        fetch_documentation_url(
            "https://docs.partner.example/step/0",
            max_redirects=3,
            resolver=_mock_dns("93.184.216.34"),
            transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_too_many_redirects),
        )


def test_dns_rebinding_defense_connects_strictly_to_pinned_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove backend ignores OS DNS changes after pre-validation & rejects unpinned hosts."""
    connected_targets: list[tuple[str, int]] = []

    class _FakeStream(httpcore.NetworkStream):
        def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            return b""

        def write(self, buffer: bytes, timeout: float | None = None) -> None:
            return None

        def close(self) -> None:
            return None

        def get_extra_info(self, info: str) -> Any:
            return None

    def _fake_super_connect(
        _self: httpcore.SyncBackend,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        connected_targets.append((host, port))
        return _FakeStream()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", _fake_super_connect)

    # Resolver flips from public IP (1st call) to 127.0.0.1 (if ever called again)
    calls = {"n": 0}

    def _rebinding_resolver(_h: str, _p: int, **_kw: Any) -> list[tuple[Any, ...]]:
        calls["n"] += 1
        ip = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 443))]

    pinned_ip = resolve_and_validate_host("rebind.example", 443, resolver=_rebinding_resolver)
    assert pinned_ip == "93.184.216.34"

    backend = _PinnedDnsSyncBackend({"rebind.example": pinned_ip})
    backend.connect_tcp("rebind.example", 443)
    # Even though second resolver call would return 127.0.0.1, backend connected to pinned IP!
    assert connected_targets == [("93.184.216.34", 443)]
    assert calls["n"] == 1

    # Unpinned hostname is rejected outright
    with pytest.raises(ValidationDomainError, match="unpinned host"):
        backend.connect_tcp("localhost", 443)


def test_url_fetcher_oversized_timeout_and_binary_content_type_guards() -> None:
    # 1. Oversized streamed body without Content-Length
    class _ChunkedStream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"# Doc\n" + (b"a" * 300)
            yield b"b" * 300

    def _large_stream(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/markdown"},
            stream=_ChunkedStream(),
        )

    with pytest.raises(ValidationDomainError, match="exceeds max size"):
        fetch_documentation_url(
            "https://docs.partner.example/big.md",
            max_bytes=400,
            resolver=_mock_dns("93.184.216.34"),
            transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_large_stream),
        )

    # 2. Timeout mapped cleanly
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with pytest.raises(ValidationDomainError, match="timed out"):
        fetch_documentation_url(
            "https://docs.partner.example/slow.md",
            resolver=_mock_dns("93.184.216.34"),
            transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_timeout),
        )

    # 3. Binary / unsupported Content-Type rejected
    for bad_ct in ("application/octet-stream", "image/png", "application/zip", "application/pdf"):
        def _binary(_req: httpx.Request, ct: str = bad_ct) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Type": ct}, content=b"%PDF-1.4")

        with pytest.raises(ValidationDomainError, match="Unsupported or binary"):
            fetch_documentation_url(
                "https://docs.partner.example/blob.bin",
                resolver=_mock_dns("93.184.216.34"),
                transport_factory=lambda _pins, _c, _r: httpx.MockTransport(_binary),
            )
