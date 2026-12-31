"""Never open an original file for writing. All working trees are new and private."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path, PureWindowsPath

from tree_sitter import Parser

from app.schemas.structured_patch import ModifyFile, StructuredPatchRequest
from app.services.analysis.lifecycle import PHP
from app.services.execution_patch import safe_php_path
from app.services.repair.candidate import Bundle, Candidate, digest, generate
from app.services.repair.generate import require


def _safe(key: str) -> bool:
    return (safe_php_path(key) or key.split("/")[-1] == "composer.json") and all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_. -]*", p)
        and not p.endswith((".", " "))
        and not PureWindowsPath(p).is_reserved()
        and p.casefold() not in {"vendor", "node_modules"}
        for p in key.split("/")
    )


def read_snapshot(root: Path, manifest: dict[str, str]) -> dict[str, bytes]:
    require(root.is_dir() and not root.is_symlink() and not root.is_junction(), "Unsafe root")
    require(
        bool(manifest)
        and len(manifest) <= 10000
        and all(_safe(k) for k in manifest)
        and len({k.casefold() for k in manifest}) == len(manifest),
        "Unsafe or colliding paths",
    )
    files = {}
    total = 0
    for path in root.rglob("*"):
        require(not path.is_symlink() and not path.is_junction(), "Linked path")
        if path.is_dir():
            continue
        key = path.relative_to(root).as_posix()
        require(
            key in manifest and path.is_file() and path.stat().st_nlink == 1, "Unexpected entry"
        )
        total += path.stat().st_size
        require(total <= 100_000_000 and path.stat().st_size <= 2_000_000, "Oversized snapshot")
        data = path.read_bytes()
        require(digest(data) == manifest[key], "Snapshot changed. Reanalyse before generating.")
        files[key] = data
    require(files.keys() == manifest.keys(), "Missing files")
    return files


def materialize(files: dict[str, bytes], parent: Path) -> Path:
    """parent must be a trusted, private scratch directory, never the target."""
    require(all(_safe(k) for k in files), "Unsafe path")
    dest = Path(tempfile.mkdtemp(prefix="review-", dir=parent))
    for key, data in files.items():
        path = dest / key
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as handle:
            handle.write(data)
    require(read_snapshot(dest, {k: digest(v) for k, v in files.items()}) == files, "Copy mismatch")
    return dest


def rehearse(
    bundle: Bundle,
    root: Path,
    scratch: Path,
    candidate: Candidate,
    *,
    trusted_pin: str,
    reviewed_fingerprint: str,
    observed: frozenset[str],
    probe_hash: str,
) -> Path:
    """A rehearsal is not an execution receipt. Re-derive the entire allowed diff."""
    require(not scratch.resolve().is_relative_to(root.resolve()), "Nested output")
    files = read_snapshot(root, bundle.manifest)
    expected = generate(bundle, files, pin=trusted_pin, observed=observed, probe_hash=probe_hash)
    require(
        candidate == expected and expected.fingerprint() == reviewed_fingerprint,
        "Rejected changed patch or evidence",
    )
    (patch,) = StructuredPatchRequest.model_validate_json(expected.request).patches
    require(isinstance(patch, ModifyFile), "Only existing files")
    if not isinstance(patch, ModifyFile):
        raise ValueError("Unknown action")
    path = patch.file_path
    original = files[path].decode()
    revised = original
    start, end = json.loads(expected.proof)["lines"]
    prefix = "".join(original.splitlines(keepends=True)[: start - 1])
    suffix = "".join(original.splitlines(keepends=True)[end:])
    for hunk in patch.hunks:
        require(revised.count(hunk.search_block) == 1, "Ambiguous hunk")
        revised = revised.replace(hunk.search_block, hunk.replace_block, 1)
    encoded = revised.encode()
    require(
        revised.startswith(prefix)
        and revised.endswith(suffix)
        and digest(encoded) == candidate.after_hash
        and not Parser(PHP).parse(encoded).root_node.has_error,
        "Unrelated edit, syntax error or content mismatch",
    )
    require(read_snapshot(root, bundle.manifest) == files, "Source changed")
    return materialize({**files, path: encoded}, scratch)


def rollback(
    original: Path, patched: Path, scratch: Path, bundle: Bundle, candidate: Candidate
) -> Path:
    require(
        bundle.binding() == candidate.binding
        and not any(scratch.resolve().is_relative_to(d.resolve()) for d in (original, patched)),
        "Unsafe restore",
    )
    (path,) = json.loads(candidate.proof)["files"]
    read_snapshot(patched, {**bundle.manifest, path: candidate.after_hash})
    return materialize(read_snapshot(original, bundle.manifest), scratch)
