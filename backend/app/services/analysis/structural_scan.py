"""Hash-checked structural survey when the detailed AST cannot cover the source set."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path

from tree_sitter import Parser

from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis.ast_runner import AstRunnerValidationError
from app.services.analysis.lifecycle import PHP
from app.services.analysis.site_evidence import _SKIP

_MAX_BYTES = 8_388_608
_MAX_FILES = 2000
_PRIORITY = re.compile(rb"\b(?:Http\s*::|curl_init\s*\(|baseUrl\s*\(|https?://|GuzzleHttp\\)", re.I)
_LOGIC = re.compile(rb"\b(?:function|dispatch|handle)\b")


def _bytes(root: Path, name: str, digest: str, max_size: int) -> bytes:
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > max_size:
        raise AstRunnerValidationError(
            "Structural scan source missing or outside inspected limits."
        )
    data = path.read_bytes()
    if len(data) > max_size or hashlib.sha256(data).hexdigest() != digest:
        raise AstRunnerValidationError("Structural scan snapshot hash mismatch.")
    return data


def survey(
    result: PhpAstScannerResult,
    root: Path,
    manifest: dict[str, str],
    names: list[str],
    single: int,
    total: int,
    check: Callable[[], None],
) -> None:
    """Parse all eligible files, retaining only bounded review bytes. No authority upgrade."""
    root = root.resolve()
    parser = Parser(PHP)
    choices = []
    guarded: set[str] = set()
    consumed = 0
    for pos, name in enumerate(names):
        if pos % 32 == 0:
            check()
        data = _bytes(root, name, manifest[name], min(single, total - consumed))
        consumed += len(data)
        tree = parser.parse(data)
        if tree.root_node.has_error:
            result._survey[name] = "syntax_unresolved"
            continue
        result._survey[name] = "structural"
        lower = name.lower()
        if set(lower.split("/")) & _SKIP or lower.endswith("test.php"):
            continue
        rank = (
            0
            if (
                b"::macro(" in data
                or b"::updated(" in data
                or b"->baseUrl(" in data
                or b"::dispatch(" in data
                or re.search(rb"(?m)^function\s+\w+\s*\(", data)
            )
            else (1 if _PRIORITY.search(data) else 2 if _LOGIC.search(data) else 3)
        )
        # Prefer the models checked by queued handlers over unrelated ordinary files.
        # This is a retention hint only. Actual references require an AST and exact import.
        if rank == 0:
            guarded.update(
                match.decode("ascii") + ".php"
                for match in re.findall(rb"\binstanceof\s+([A-Za-z_][A-Za-z0-9_]{0,80})\b", data)
            )
        choices.append((rank, name, len(data)))
    size = 0
    review: dict[str, bytes] = {}
    priority = sorted(choices, key=lambda v: (0 if Path(v[1]).name in guarded else v[0], v[1]))
    for pos, (_, name, length) in enumerate(priority):
        if pos % 32 == 0:
            check()
        if len(review) >= _MAX_FILES:
            break
        if size + length > _MAX_BYTES or length > 1_048_576:
            continue
        review[name] = _bytes(root, name, manifest[name], length)
        size += length
    result._snapshot = {}
    result._review_snapshot = review
    result.truncated = True
    errors = sum(v == "syntax_unresolved" for v in result._survey.values())
    result.truncation_reasons.append(
        f"Structural pass inspected {len(names)} PHP sources, {errors} syntax uncertainties. "
        f"Detailed AST returned {len(result.files)} file records. "
        f"Retained {len(review)} sources for bounded review. No completeness or absence claims."
    )
