"""SSRF-protected, connection-pinned HTTPS documentation URL fetcher."""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.schemas.documentation import DocSourceType
from app.services.ingestion.html_parser import (
    detect_and_validate_html_bytes,
)
from app.services.ingestion.markdown_parser import (
    detect_and_validate_markdown_bytes,
    looks_like_html_document,
)
from app.services.ingestion.openapi_parser import detect_and_validate_openapi_bytes
from app.services.ingestion.postman_parser import (
    detect_and_validate_postman_bytes,
    looks_like_postman_dict,
)
from app.services.storage import sanitize_filename

DnsResolver = Callable[..., list[tuple[Any, ...]]]
TransportFactory = Callable[[dict[str, str], float, float], httpx.BaseTransport]

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_AWS_V6_METADATA_NET = ipaddress.ip_network("fd00:ec2::/32")
_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain")

_ALLOWED_TEXT_MEDIA_TYPES = frozenset(
    {
        "text/markdown",
        "text/x-markdown",
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/json",
        "application/yaml",
        "application/x-yaml",
        "text/yaml",
        "text/x-yaml",
    }
)


@dataclass(frozen=True, slots=True)
class FetchedDocumentation:
    """Validated remote documentation payload ready for content-addressed storage."""

    source_type: DocSourceType
    raw_bytes: bytes
    final_url: str
    suggested_filename: str
    content_type: str
    pinned_ip: str


def assert_public_ip_address(raw_ip: str) -> str:
    """Validate that an IP string is strictly globally routable (no private/metadata/loopback)."""
    cleaned = raw_ip.strip().strip("[]")
    if "%" in cleaned:
        raise ValidationDomainError("Scoped IPv6 zone identifiers are not permitted.")
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValidationDomainError(f"Invalid resolved IP address: {raw_ip!r}.") from exc

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        assert_public_ip_address(str(ip_obj.ipv4_mapped))

    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        raise ValidationDomainError("Blocked reserved carrier-grade NAT address.")
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _AWS_V6_METADATA_NET:
        raise ValidationDomainError("Blocked cloud metadata IPv6 address.")

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        raise ValidationDomainError(
            f"Blocked non-public target IP address ({ip_obj.compressed})."
        )
    return ip_obj.compressed


def validate_https_url_syntax(raw_url: str) -> tuple[str, str, int]:
    """Validate URL is HTTPS, credential-free, non-local, and uses an allowed port."""
    trimmed = raw_url.strip()
    if not trimmed:
        raise ValidationDomainError("Documentation URL cannot be empty.")

    parts = urlsplit(trimmed)
    if parts.scheme.lower() != "https":
        raise ValidationDomainError("Only HTTPS documentation URLs are permitted.")
    if parts.username is not None or parts.password is not None:
        raise ValidationDomainError("Credentials inside documentation URLs are not permitted.")

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValidationDomainError("Documentation URL must specify a valid hostname.")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise ValidationDomainError(f"Blocked local or internal hostname: {hostname!r}.")

    try:
        port = parts.port or 443
    except ValueError as exc:
        raise ValidationDomainError("Documentation URL specifies an invalid port.") from exc

    if port not in {443, 8443} and port < 1024:
        raise ValidationDomainError(f"Blocked non-HTTPS destination port: {port}.")

    # Normalize fragment away; preserve clean HTTPS origin + path + query
    clean_url = parts._replace(fragment="").geturl()
    return clean_url, hostname, port


def resolve_and_validate_host(
    hostname: str,
    port: int,
    *,
    resolver: DnsResolver | None = None,
) -> str:
    """Resolve DNS entries once, validate every returned IP, and return the pinned IP."""
    # Reject direct IP literals if non-public; allow public IP literal directly.
    try:
        return assert_public_ip_address(hostname)
    except ValidationDomainError as ip_exc:
        # If hostname itself parsed as a valid IP and failed public check, reject immediately.
        stripped_host = hostname.strip("[]")
        try:
            ipaddress.ip_address(stripped_host)
        except ValueError:
            pass
        else:
            raise ip_exc from None

    dns_fn = resolver or socket.getaddrinfo
    try:
        infos = dns_fn(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValidationDomainError(
            f"Could not resolve hostname {hostname!r}: {redact_string(str(exc))}"
        ) from exc

    if not infos:
        raise ValidationDomainError(f"DNS lookup returned no addresses for {hostname!r}.")

    validated_ips: list[str] = []
    for entry in infos:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        candidate_ip = str(sockaddr[0])
        validated_ips.append(assert_public_ip_address(candidate_ip))

    if not validated_ips:
        raise ValidationDomainError(f"No valid public IP addresses found for {hostname!r}.")

    return validated_ips[0]


class _PinnedDnsSyncBackend(httpcore.SyncBackend):
    """Socket backend that refuses OS DNS lookup and connects strictly to validated IPs."""

    def __init__(self, pinned_hosts: dict[str, str]) -> None:
        self._pinned_hosts = {k.lower(): v for k, v in pinned_hosts.items()}

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        pinned_ip = self._pinned_hosts.get(host.lower())
        if not pinned_ip:
            raise ValidationDomainError(f"Blocked connection to unpinned host {host!r}.")
        safe_ip = assert_public_ip_address(pinned_ip)

        stream = super().connect_tcp(
            safe_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        sock = stream.get_extra_info("socket")
        if sock is not None:
            peer_ip = str(sock.getpeername()[0])
            assert_public_ip_address(peer_ip)
        return stream


class PinnedHttpsTransport(httpx.HTTPTransport):
    """httpx Transport pinned directly to validated public IPs with TLS SNI intact."""

    def __init__(self, pinned_hosts: dict[str, str], *, connect_timeout: float) -> None:
        super().__init__(
            verify=True,
            trust_env=False,
            http1=True,
            http2=False,
            retries=0,
        )
        default_pool = self._pool
        ssl_context = ssl.create_default_context()
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=4,
            http1=True,
            http2=False,
            retries=0,
            network_backend=_PinnedDnsSyncBackend(pinned_hosts),
        )
        default_pool.close()
        self._connect_timeout = connect_timeout


def _validate_content_type(raw_header: str | None) -> str:
    """Validate Content-Type header and reject binary/executable media types."""
    if not raw_header or not raw_header.strip():
        raise ValidationDomainError("Remote server omitted Content-Type header.")
    media_type = raw_header.split(";", 1)[0].strip().lower()
    if (
        media_type in _ALLOWED_TEXT_MEDIA_TYPES
        or media_type.endswith("+json")
        or media_type.endswith("+yaml")
    ):
        return media_type
    raise ValidationDomainError(
        f"Unsupported or binary remote Content-Type: {media_type!r}."
    )


def _detect_fetched_doc_format(
    raw_bytes: bytes,
    *,
    media_type: str,
    final_url: str,
    max_markdown_chars: int,
    max_html_chars: int,
) -> tuple[DocSourceType, str]:
    """Inspect fetched content and return `(source_type, safe_suggested_filename)`."""
    if not raw_bytes:
        raise ValidationDomainError("Fetched documentation response body is empty.")
    if b"\x00" in raw_bytes:
        raise ValidationDomainError("Fetched response contains null bytes and appears binary.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("Fetched documentation must be valid UTF-8 text.") from exc

    if not text.strip():
        raise ValidationDomainError("Fetched documentation body contains only whitespace.")

    path_name = PurePosixPath(urlsplit(final_url).path).name
    lower_path = path_name.lower()

    is_json = (
        media_type == "application/json"
        or media_type.endswith("+json")
        or (media_type == "text/plain" and lower_path.endswith(".json"))
    )
    if is_json:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationDomainError(
                f"Fetched JSON is malformed: {redact_string(exc.msg)}"
            ) from exc
        if isinstance(parsed, dict) and looks_like_postman_dict(parsed):
            detect_and_validate_postman_bytes(raw_bytes)
            fname = sanitize_filename(path_name or "fetched.postman_collection.json")
            return "postman_collection", fname
        detect_and_validate_openapi_bytes(
            raw_bytes,
            filename=path_name or "fetched-openapi.json",
        )
        return "openapi_json", sanitize_filename(path_name or "fetched-openapi.json")

    if media_type in {"text/html", "application/xhtml+xml"} or looks_like_html_document(text):
        detect_and_validate_html_bytes(raw_bytes, max_chars=max_html_chars)
        fname = sanitize_filename(path_name or "fetched-docs.html", default="fetched-docs.html")
        return "html", fname

    is_yaml = media_type in {
        "application/yaml",
        "application/x-yaml",
        "text/yaml",
        "text/x-yaml",
    } or media_type.endswith("+yaml") or lower_path.endswith((".yaml", ".yml"))
    if is_yaml:
        detect_and_validate_openapi_bytes(
            raw_bytes,
            filename=path_name or "fetched-openapi.yaml",
        )
        return "openapi_yaml", sanitize_filename(path_name or "fetched-openapi.yaml")

    # Markdown or text/plain documentation
    detect_and_validate_markdown_bytes(raw_bytes, max_chars=max_markdown_chars)
    default_md = path_name if lower_path.endswith((".md", ".markdown")) else "fetched-docs.md"
    return "markdown", sanitize_filename(default_md, default="fetched-docs.md")


def _default_transport_factory(
    pinned_hosts: dict[str, str],
    connect_timeout: float,
    _read_timeout: float,
) -> httpx.BaseTransport:
    return PinnedHttpsTransport(pinned_hosts, connect_timeout=connect_timeout)


def fetch_documentation_url(
    raw_url: str,
    *,
    connect_timeout: float = 5.0,
    read_timeout: float = 15.0,
    max_bytes: int = 5_242_880,
    max_redirects: int = 3,
    max_markdown_chars: int = 1_000_000,
    max_html_chars: int = 2_000_000,
    resolver: DnsResolver | None = None,
    transport_factory: TransportFactory | None = None,
) -> FetchedDocumentation:
    """Safely fetch a public HTTPS documentation resource with anti-SSRF/DNS-rebinding guards."""
    current_url, hostname, port = validate_https_url_syntax(raw_url)
    mk_transport = transport_factory or _default_transport_factory

    safe_headers = {
        "User-Agent": "IntegrationAutomationPlatform-DocFetcher/1.0",
        "Accept": (
            "text/markdown, text/html, application/json, application/yaml, text/yaml, "
            "text/plain;q=0.9"
        ),
    }

    redirects_followed = 0
    while True:
        pinned_ip = resolve_and_validate_host(hostname, port, resolver=resolver)
        transport = mk_transport({hostname: pinned_ip}, connect_timeout, read_timeout)
        timeout_cfg = httpx.Timeout(
            connect=connect_timeout,
            read=read_timeout,
            write=connect_timeout,
            pool=connect_timeout,
        )

        try:
            with (
                httpx.Client(
                    transport=transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=timeout_cfg,
                    headers=safe_headers,
                ) as client,
                client.stream("GET", current_url) as resp,
            ):
                if 300 <= resp.status_code < 400:
                    location = resp.headers.get("location")
                    if not location:
                        raise ValidationDomainError(
                            "Remote server returned redirect without Location header."
                        )
                    redirects_followed += 1
                    if redirects_followed > max_redirects:
                        raise ValidationDomainError(
                            f"Documentation URL exceeded maximum redirects ({max_redirects})."
                        )
                    next_raw = urljoin(current_url, location)
                    current_url, hostname, port = validate_https_url_syntax(next_raw)
                    continue

                if resp.status_code < 200 or resp.status_code >= 300:
                    raise ValidationDomainError(
                        f"Remote server returned HTTP {resp.status_code}."
                    )

                media_type = _validate_content_type(resp.headers.get("content-type"))

                content_len_hdr = resp.headers.get("content-length")
                if content_len_hdr is not None:
                    try:
                        declared_len = int(content_len_hdr.strip())
                    except ValueError:
                        declared_len = -1
                    if declared_len > max_bytes:
                        raise ValidationDomainError(
                            f"Remote documentation exceeds maximum size of {max_bytes} bytes."
                        )

                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes(chunk_size=32_768):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValidationDomainError(
                            f"Remote documentation stream exceeds max size ({max_bytes} bytes)."
                        )
                    chunks.append(chunk)

                raw_bytes = b"".join(chunks)
                source_type, suggested_name = _detect_fetched_doc_format(
                    raw_bytes,
                    media_type=media_type,
                    final_url=current_url,
                    max_markdown_chars=max_markdown_chars,
                    max_html_chars=max_html_chars,
                )
                return FetchedDocumentation(
                    source_type=source_type,
                    raw_bytes=raw_bytes,
                    final_url=current_url,
                    suggested_filename=suggested_name,
                    content_type=media_type,
                    pinned_ip=pinned_ip,
                )
        except ValidationDomainError:
            raise
        except httpx.TimeoutException as exc:
            raise ValidationDomainError(
                f"Documentation fetch timed out for {hostname!r}."
            ) from exc
        except (httpx.HTTPError, ssl.SSLError, OSError) as exc:
            raise ValidationDomainError(
                f"Failed to fetch documentation from {hostname!r}: "
                f"{redact_string(str(exc))}"
            ) from exc
