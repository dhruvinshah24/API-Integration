"""Retrieve immutable public GitHub source archives over pinned TLS connections."""

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.core.errors import ValidationDomainError
from app.services.ingestion.url_fetcher import PinnedHttpsTransport, resolve_and_validate_host

_REPOSITORY = re.compile(
    r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})/?"
)


@dataclass(frozen=True)
class GitHubSnapshot:
    archive: bytes
    metadata: dict[str, str]


def repository_name(url: str) -> str:
    match = _REPOSITORY.fullmatch(url.strip())
    if not match:
        raise ValidationDomainError("Enter a public HTTPS GitHub repository URL.")
    owner, repo = match.groups()
    repo = repo.removesuffix(".git")
    if not repo or repo in {".", ".."}:
        raise ValidationDomainError("Invalid repository name.")
    return f"{owner}/{repo}"


def _download(host: str, path: str, accept: str, limit: int, deadline: float) -> bytes:
    ip = resolve_and_validate_host(host, 443)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValidationDomainError("Repository retrieval timed out.")
    timeout = min(remaining, 8.0)
    transport = PinnedHttpsTransport({host: ip}, connect_timeout=timeout)
    try:
        with (
            httpx.Client(transport=transport, trust_env=False, timeout=timeout) as client,
            client.stream(
                "GET",
                f"https://{host}{path}",
                headers={
                    "Accept": accept,
                    "Accept-Encoding": "identity",
                    "User-Agent": "IAP-Repository",
                },
                follow_redirects=False,
            ) as response,
        ):
            if response.status_code != 200:
                raise ValidationDomainError(
                    f"GitHub returned HTTP {response.status_code}. Check repository access."
                )
            data = bytearray()
            for block in response.iter_raw():
                if len(data) + len(block) > limit:
                    raise ValidationDomainError("Repository download exceeds the size limit.")
                if time.monotonic() >= deadline:
                    raise ValidationDomainError("Repository retrieval timed out.")
                data.extend(block)
            if time.monotonic() >= deadline:
                raise ValidationDomainError("Repository retrieval timed out.")
            return bytes(data)
    except httpx.HTTPError as exc:
        raise ValidationDomainError("Could not retrieve the public GitHub repository.") from exc


def fetch_github_snapshot(url: str, max_bytes: int) -> GitHubSnapshot:
    name = repository_name(url)
    deadline = time.monotonic() + 35
    sha = _download(
        "api.github.com",
        f"/repos/{name}/commits/HEAD",
        "application/vnd.github.sha",
        1024,
        deadline,
    ).strip()
    if not re.fullmatch(rb"[0-9a-f]{40}", sha):
        raise ValidationDomainError("GitHub did not return an identifiable commit.")
    commit = sha.decode("ascii")
    archive = _download(
        "codeload.github.com", f"/{name}/zip/{commit}", "application/zip", max_bytes, deadline
    )
    return GitHubSnapshot(
        archive,
        {
            "provider": "github",
            "repository": name,
            "url": url.strip(),
            "reference": "HEAD",
            "commit": commit,
            "retrieved_at": datetime.now(UTC).isoformat(),
        },
    )
