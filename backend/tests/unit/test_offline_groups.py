"""Bounded file and method coverage, dependent scope and failure checks."""

from pathlib import Path
from types import SimpleNamespace as Obj
from typing import Any

import pytest

from app.services.analysis.sharded_scan import callback_pages, shards
from app.services.repair.candidate import digest
from app.services.repair.coordinated import Replacement, closure


def page(names: set[str], truncated: bool = False) -> Any:
    files = [
        Obj(
            relative_path=k,
            parse_errors=[],
            version_compatibility_mismatch=False,
            callback_limit=False,
        )
        for k in names
    ]
    return Obj(
        files=files,
        scanned_files_count=len(files),
        total_records_count=len(files),
        truncated=truncated,
        truncation_reasons=[],
        ast_schema_version="1",
        php_runtime_version="8.3",
        nikic_version="5",
        target_php_version="8.4",
    )


def test_recover_source_pages(tmp_path: Path) -> None:
    manifest = {}
    for k in ("A.php", "B.php"):
        (tmp_path / k).write_bytes(b"<?php")
        manifest[k] = digest(b"<?php")

    def scan(names: set[str], single: bool) -> Any:
        return page(names, "A.php" in names and not single)

    assert [
        x.files[0].relative_path for x in shards(tmp_path, manifest, scan, "8.4", lambda: None)
    ] == ["A.php", "B.php"]


@pytest.mark.parametrize(
    "kind", ["drop", "add", "oversize", "drift", "version", "duplicate", "budget"]
)
def test_no_partial_authority(tmp_path: Path, kind: str) -> None:
    f = tmp_path / "A.php"
    f.write_bytes(b"<?php")

    def scan(names: set[str], single: bool) -> Any:
        x = page(names, kind == "oversize")
        if kind == "drop":
            return page(set())
        if kind == "add":
            return page({"B.php"})
        if kind == "drift":
            f.write_bytes(b"new")
        if kind == "version":
            x.target_php_version = "8.1"
        if kind == "duplicate":
            x.files *= 2
        if kind == "budget":
            x.total_records_count = 50001
        return x

    with pytest.raises(ValueError):
        list(shards(tmp_path, {"A.php": digest(b"<?php")}, scan, "8.4", lambda: None))


def test_callback_recovery_preserves_coordinates() -> None:
    data = b"<?php class A {\nfunction a(){ echo 1; }\nfunction b(){ echo 2; }\n}"

    def scan(raw: bytes) -> Any:
        assert len(raw) == len(data) and raw.count(b"\n") == 3
        x = page({"A.php"})
        x.files[0].callback_limit = raw.count(b"echo") == 2
        return x

    assert [x[0] for x in callback_pages("A.php", data, scan)] == [[2], [3]]


def test_incomplete_method_cannot_be_hidden() -> None:
    with pytest.raises(ValueError, match="Single method"):
        callback_pages("A.php", b"<?php class A {function f(){}}", lambda _: page({"A.php"}, True))


def task(path: str, sid: str, prereqs: list[str]) -> Any:
    return Obj(
        plan=Obj(step_id=sid, affected_files=[path], depends_on=prereqs),
        binding=Obj(site=Obj(transport=Obj(path=path, name="process"))),
    )


@pytest.mark.parametrize(
    "kind", ["good", "order", "duplicate", "wrong", "unknown", "missing", "subset"]
)
def test_dependency_group(kind: str) -> None:
    tasks = (task("One.php", "a", []), task("Two.php", "b", ["a"]), task("Two.php", "c", ["b"]))
    edits = (
        Replacement("One.php", "process", ("a",), b"{}"),
        Replacement("Two.php", "process", ("b", "c"), b"{}"),
    )
    if kind == "good":
        assert closure(tasks, edits) == list(tasks)
        return
    if kind == "order":
        edits = edits[::-1]
    elif kind == "duplicate":
        edits = (edits[0], edits[0])
    elif kind == "subset":
        with pytest.raises(ValueError):
            closure(tasks, edits[:1])
        return
    else:
        edits = (
            edits[0],
            Replacement(
                "Two.php",
                "unknown" if kind == "wrong" else "process",
                ("c",) if kind == "missing" else ("unknown",) if kind == "unknown" else ("b", "c"),
                b"{}",
            ),
        )
    with pytest.raises(ValueError):
        closure(tasks, edits)
