"""Public GitHub retrieval validates destinations and bounds untrusted responses."""

import time

import httpx
import pytest

from app.core.errors import ValidationDomainError
from app.services.repository import github


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/owner/repo",
        "https://github.com:8443/owner/repo",
        "https://github.com@invalid.test/owner/repo",
        "https://github.com/owner/..",
        "https://github.com/owner/repo/tree/main",
        "https://github.com/owner/repo?token=value",
    ],
)
def test_rejects_unsupported_github_links(url: str) -> None:
    with pytest.raises(ValidationDomainError):
        github.repository_name(url)


def test_archive_fetch_rejects_redirect_and_excess_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def resolve(host: str, port: int) -> str:
        assert port == 443
        return "8.8.8.8"

    monkeypatch.setattr(github, "resolve_and_validate_host", resolve)

    for response, error in (
        (httpx.Response(302, headers={"Location": "https://invalid.test/metadata"}), "HTTP 302"),
        (httpx.Response(200, stream=httpx.ByteStream(b"too long")), "size limit"),
    ):

        def respond(request: httpx.Request, reply: httpx.Response = response) -> httpx.Response:
            seen.append(str(request.url))
            return reply

        monkeypatch.setattr(
            github, "PinnedHttpsTransport", lambda *_a, **_kw: httpx.MockTransport(respond)
        )
        with pytest.raises(ValidationDomainError, match=error):
            github._download(
                "codeload.github.com",
                "/owner/repo/zip/commit",
                "application/zip",
                4,
                time.monotonic() + 5,
            )
    assert seen == ["https://codeload.github.com/owner/repo/zip/commit"] * 2
