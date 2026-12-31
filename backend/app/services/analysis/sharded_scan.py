"""Offline detailed index. Batches keep separate bounds and confer no patch scope."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis.ast_runner import AstOutputLimitExceededError
from app.services.analysis.batches import PHP_SUFFIXES
from app.services.repair.candidate import digest
from app.services.repair.generate import require

Reader = Callable[[set[str], bool], PhpAstScannerResult]


def shards(
    root: Path, manifest: dict[str, str], scan: Reader, target: str, check: Callable[[], None]
) -> Iterator[PhpAstScannerResult]:
    """Retry an oversized shard only in isolation. Nothing can drop a path or hide a diagnostic."""
    names = sorted(manifest)
    require(
        0 < len(names) <= 6000
        and len(set(x.casefold() for x in names)) == len(names)
        and not root.is_symlink()
        and not root.is_junction(),
        "Invalid inventory",
    )
    total = 0
    groups: list[list[str]] = []
    batch: list[str] = []
    size = 0

    def verify(k: str) -> int:
        parts = k.split("/")
        require(
            k.lower().endswith(PHP_SUFFIXES)
            and "\\" not in k
            and ":" not in k
            and all(p and not p.endswith((".", " ")) for p in parts),
            "Invalid source",
        )
        f = root
        for part in parts:
            f /= part
            require(not f.is_symlink() and not f.is_junction(), "Link in source")
        require(
            f.resolve().is_relative_to(root.resolve())
            and f.is_file()
            and f.stat().st_nlink == 1
            and f.stat().st_size <= 2097152,
            "Unsafe file",
        )
        raw = f.read_bytes()
        require(digest(raw) == manifest[k], "Source drift")
        return len(raw)

    for name in names:
        check()
        length = verify(name)
        total += length
        require(total <= 52428800, "Scan inventory exceeds bound")
        if batch and (len(batch) >= 120 or size + length > 650000):
            groups.append(batch)
            batch = []
            size = 0
        batch.append(name)
        size += length
    groups.append(batch)
    attempts = 0
    records = 0
    version = None
    pending = [(g, False) for g in reversed(groups)]
    while pending:
        check()
        group, isolated = pending.pop()
        attempts += 1
        require(attempts <= 512, "Shard budget exhausted")
        for k in group:
            verify(k)
        try:
            page = scan(set(group), isolated)
        except AstOutputLimitExceededError:
            if len(group) == 1:
                raise
            page = None
        if page is not None:
            identity = (page.ast_schema_version, page.php_runtime_version, page.nikic_version)
            version = version or identity
            observed = [f.relative_path for f in page.files]
            require(
                identity == version
                and page.target_php_version == target
                and len(set(observed)) == len(observed) == page.scanned_files_count
                and set(observed) <= set(group),
                "Shard substitution",
            )
        if page is None or page.truncated:
            if len(group) == 1:
                require(not isolated, "Incomplete isolated file")
                pending.append((group, True))
            else:
                mid = len(group) // 2
                pending.extend([(group[mid:], False), (group[:mid], False)])
            continue
        require(
            sorted(f.relative_path for f in page.files) == group
            and not page.truncation_reasons
            and 0 <= page.total_records_count <= 50000,
            "Incomplete page",
        )
        records += page.total_records_count
        require(records <= 1000000, "Offline index limit")
        for k in group:
            verify(k)
        yield page
    for k in names:
        verify(k)


def callback_pages(
    name: str, data: bytes, scan: Callable[[bytes], PhpAstScannerResult]
) -> list[tuple[list[int], PhpAstScannerResult]]:
    """Preserve class context and coordinates. These pages cannot authorize changes."""
    from tree_sitter import Parser

    from app.services.analysis.lifecycle import PHP, walk

    root = Parser(PHP).parse(data).root_node
    require(not root.has_error and len(data) <= 2097152, "Unsupported source")
    bodies = [
        body
        for m in walk(root, "method_declaration")
        if (body := m.child_by_field_name("body")) is not None
    ]
    require(
        0 < len(bodies) <= 1000
        and all(a.end_byte <= b.start_byte for a, b in zip(bodies, bodies[1:], strict=False)),
        "Ambiguous methods",
    )
    pending = [(0, len(bodies))]
    chunks = []
    attempts = 0
    while pending:
        start, end = pending.pop()
        attempts += 1
        require(attempts <= 96, "Callback budget exhausted")
        page = bytearray(data)
        for ix, body in enumerate(bodies):
            if start <= ix < end:
                continue
            for i in range(body.start_byte + 1, body.end_byte - 1):
                if page[i] not in (10, 13):
                    page[i] = 32
        result = scan(bytes(page))
        require(
            len(result.files) == result.scanned_files_count == 1
            and result.files[0].relative_path == name
            and not result.files[0].parse_errors
            and not result.files[0].version_compatibility_mismatch,
            "Invalid callback shard",
        )
        if result.truncated or result.files[0].callback_limit or result.truncation_reasons:
            require(end - start > 1, "Single method exceeds callback budget")
            mid = (start + end) // 2
            pending.extend([(mid, end), (start, mid)])
        else:
            chunks.append(([b.start_point.row + 1 for b in bodies[start:end]], result))
    return chunks
