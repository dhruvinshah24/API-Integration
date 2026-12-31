"""Source-independent regressions for large scans and shared Laravel builders."""
from __future__ import annotations

from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4

import pytest
from tree_sitter import Parser

from app.core.config import Settings
from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis.ast_runner import AstOutputLimitExceededError
from app.services.analysis.batches import scan_repository
from app.services.analysis.lifecycle import PHP, walk
from app.services.analysis.request_factories import factory
from tests.fixtures_typed import required


@pytest.mark.parametrize(("limit", "fails"), [(2, False), (0, True)])
def test_split_oversize_without_dropping_paths(tmp_path: Path, limit: int, fails: bool) -> None:
    names = [f"{i}.php" for i in range(5)]
    seen = []

    class Runner:
        def run_scan(self, **kwargs: Any) -> NoReturn:
            raise AstOutputLimitExceededError("large")

        def scan_batch(
            self, start: int, allowed_relative_paths: set[str], **kwargs: Any
        ) -> PhpAstScannerResult:
            paths = sorted(allowed_relative_paths)
            assert paths == names[start : start + len(paths)]
            if len(paths) > limit:
                raise AstOutputLimitExceededError("large")
            seen.extend(paths)
            return PhpAstScannerResult(
                ast_schema_version="1",
                php_runtime_version="8.3",
                nikic_version="5",
                target_php_version="8.3",
                scanned_files_count=len(paths),
                total_records_count=len(paths),
                files=[{"relative_path": p, "line_count": 1} for p in paths],
            )

    def scan() -> PhpAstScannerResult:
        return scan_repository(
            Runner(),
            Settings(_env_file=None, storage_root=tmp_path),
            case_id=uuid4(),
            root=tmp_path,
            manifest=dict.fromkeys(names, "a"),
            target="8.3",
            job_id=uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *_: None,
        )

    if fails:
        with pytest.raises(AstOutputLimitExceededError):
            scan()
    else:
        result = scan()
        assert seen == names
        assert result.scanned_files_count == result.total_records_count == 5


@pytest.mark.parametrize(
    "replacement",
    [
        "",
        "if ($x) return Http::baseUrl('https://else.example');",
        "return $this->other();",
        "$x = 1;",
    ],
)
def test_single_private_request_factory(replacement: str) -> None:
    source = r"""<?php
    namespace Example;
    use Illuminate\Support\Facades\Http;
    class Directory {
        const ORIGIN = 'https://directory.example';
        private function client(): PendingRequest {
            PREFIX
            return Http::baseUrl(self::ORIGIN)->withToken($this->key)
                ->withHeaders(['Accept'=>'application/json'])->timeout(4);
        }
    }
    """

    def read(code: str) -> tuple[str, bool, list[str]] | None:
        tree = Parser(PHP).parse(code.encode())
        assert not tree.root_node.has_error
        return factory(next(walk(tree.root_node, "method_declaration")))

    source = source.replace("PREFIX", replacement)
    if replacement:
        assert read(source) is None
    else:
        assert read(source) == ("https://directory.example", True, ["Accept"])
        assert read(source.replace("private", "public")) is None
        assert read(source.replace(r"Illuminate\Support\Facades\Http", r"Other\Http")) is None
        assert read(source.replace("self::ORIGIN", "$untrusted")) is None
        assert read(source.replace("timeout(4)", "withMiddleware($callback)")) is None


@pytest.mark.parametrize(
    "pipeline,expected",
    [
        ("collect([$text])->filter()->implode(',')", True),
        ("collect([$text])->filter($callback)->implode(',')", False),
        ("collect([$text])->implode(',')", False),
        ("collect([$text])->filter()->implode(','); $value = $text", False),
    ],
)
def test_filter_warning_traces_only_the_sent_variable(pipeline: str, expected: bool) -> None:
    from app.services.analysis.request_factories import filtered_input

    tree = Parser(PHP).parse(
        (
            "<?php class Sample { function go($text){$value = "
            + pipeline
            + "; return $this->send($value);}}"
        ).encode()
    )
    method = next(walk(tree.root_node, "method_declaration"))
    site = next(
        n
        for n in walk(method, "member_call_expression")
        if required(n.child_by_field_name("name")).text == b"send"
    )
    assert (filtered_input(method, "$value", site) is not None) == expected
    assert filtered_input(method, "$other", site) is None
