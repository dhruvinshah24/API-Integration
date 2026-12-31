"""Adversarial controls for the offline review path. No network or target scripts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.services.planning.curl_repairs import ENCODING, RESPONSE
from app.services.repair.candidate import digest
from app.services.repair.gates import Checks, score
from app.services.repair.generate import render
from app.services.repair.isolation import materialize, read_snapshot
from tests.unit.test_curl_repairs import FILE, PHP, contract, inspect, match, repairs


def test_contract_to_alternate_method() -> None:
    cap = inspect()
    spec = contract()
    found = repairs(match(spec, cap))
    assert set(found) == {RESPONSE, ENCODING}
    assert cap.repository_index
    (method,) = cap.repository_index.symbols
    (site,) = cap.repository_index.observations
    schema = spec.endpoints[0].responses[0].schemas_by_content_type["application/json"]
    hunks = render(
        PHP,
        method.start,
        method.end,
        site,
        "books",
        schema,
        encode=True,
        observed=frozenset({"query", "response"}),
    )
    text = PHP.decode()
    for h in hunks:
        text = text.replace(h.search_block, h.replace_block, 1)
    assert "rawurlencode($term)" in text
    assert text.index("curl_getinfo(") < text.index("curl_close(")
    assert text.index("is_array($result->books)") < text.index("$entries =")
    for limited in [frozenset({"query"}), frozenset({"response"}), frozenset()]:
        with pytest.raises(ValueError):
            render(
                PHP, method.start, method.end, site, "books", schema, encode=True, observed=limited
            )


@pytest.mark.parametrize("issue", ["stale", "changed", "duplicate", "truncated", "second"])
def test_no_recipe_on_ambiguous_sources(issue: str) -> None:
    assert not inspect(issue=issue).external_http_clients


@pytest.mark.parametrize(
    "code",
    [
        PHP.replace(b"https://catalog.example.org", b"https://$host"),
        PHP.replace(
            b"$result = curl_exec",
            b"if ($user) curl_setopt($h,CURLOPT_USERPWD,$user);\n    $result = curl_exec",
        ),
        PHP.replace(b"CURLOPT_RETURNTRANSFER", b"CURLOPT_FOLLOWLOCATION=>1,CURLOPT_RETURNTRANSFER"),
        PHP.replace(b"curl_exec($h)", b"null"),
        PHP.replace(b"public function", b"private function"),
        PHP.replace(b"curl_init($target)", b"curl_init($alternate)"),
    ],
)
def test_unknown_branch_or_absent_dispatch_cannot_authorize_edit(code: bytes) -> None:
    assert not inspect(code).external_http_clients


def test_no_invented_reachability_or_unrelated_implementation() -> None:
    assert not inspect(method=b"other").external_http_clients
    assert set(repairs(match(contract(required=False), inspect()))) == {RESPONSE}
    assert set(repairs(match(contract(key="libraries"), inspect()))) == {ENCODING}
    assert not repairs(match(contract(host="different.example.net"), inspect()))
    with_write = inspect(
        PHP.replace(b"return $entries;", b"$unrelated->save();\n    return $entries;")
    )
    assert all("unrelated" not in str(c.caller_symbol) for c in with_write.external_http_clients)


@pytest.mark.parametrize(
    "path",
    [
        "../escape.php",
        "C:/c.php",
        "tests/.env",
        "file.txt",
        "/outside/p.php",
        "x/../../a.php",
        "vendor/config.php",
        "bad\\outer.php",
        "NUL.php",
        "X:/composer.json",
    ],
)
def test_never_write_outside_private_snapshot(tmp_path: Path, path: str) -> None:
    with pytest.raises(ValueError):
        materialize({path: PHP}, tmp_path)
    assert not list(tmp_path.iterdir())


def test_stale_and_conflicting_snapshot(tmp_path: Path) -> None:
    local = materialize({FILE: PHP}, tmp_path)
    hashes = {FILE: digest(PHP)}
    assert read_snapshot(local, hashes) == {FILE: PHP}
    (local / FILE).write_bytes(PHP + b"\n")
    with pytest.raises(ValueError, match="changed"):
        read_snapshot(local, hashes)
    (local / "extra.php").write_bytes(PHP)
    with pytest.raises(ValueError):
        read_snapshot(local, {FILE: digest(PHP + b"\n")})


def test_verdict_precedence() -> None:
    c = Checks(
        integrity=True,
        lint=True,
        security=True,
        static=True,
        reproduction={"dispatch": True},
        behaviour={"dispatch": True},
        regression={"existing": True},
        contract={"schema": True},
        rollback=True,
    )
    assert c.verdict == "VALIDATED"
    assert replace(c, regression={"existing": False}).verdict == "FAILED"
    assert replace(c, regression=None).verdict == "VALIDATED WITH LIMITATIONS"
    assert replace(c, behaviour={"unexpected_status": False}).verdict == "FAILED"
    assert replace(c, contract={"malformed": False}).verdict == "FAILED"
    assert replace(c, behaviour={"write_failure": False}).verdict == "FAILED"
    assert replace(c, security=False).verdict == "REJECTED"
    assert replace(c, integrity=False).verdict == "REJECTED"
    assert replace(c, reproduction={"dispatch": False}).verdict == "INCONCLUSIVE"
    assert replace(c, security=None).verdict == "INCONCLUSIVE"
    assert replace(c, static=False).verdict == "FAILED"
    assert replace(c, rollback=False).verdict == "FAILED"
    assert replace(c, contract={}).verdict == "INCONCLUSIVE"


def test_undefined_metrics_and_missing_predictions() -> None:
    assert score({"a": True, "b": False, "c": None}, {"a": False, "b": False, "c": True}) == {
        "tp": 0,
        "fp": 0,
        "fn": 1,
        "tn": 1,
        "precision": None,
        "recall": 0,
        "f1": 0,
        "accuracy": 0.5,
        "unknown": 1,
    }
    with pytest.raises(ValueError):
        score({"a": True}, {})


@pytest.mark.parametrize(
    "line",
    [
        "DB::statement($input);",
        "$db->delete();",
        "$app->withoutMiddleware();",
        "log($password);",
        "$a=unserialize($b);",
        "system($args);",
        "retry($request);",
        "curl_setopt($c, CURLOPT_SSL_VERIFYPEER, false);",
        "$user->save();",
        "include $file;",
        "$x = 'https://another.invalid';",
    ],
)
def test_new_sinks_are_blocking(line: str) -> None:
    from app.services.repair.security import audit

    assert audit(PHP, PHP + b"\n" + line.encode())
    assert audit(PHP + b"\n$this->authorize();", PHP)
