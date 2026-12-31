from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tree_sitter import Parser

from app.schemas.ai import PlanStepDraft
from app.services.analysis.consumer_trace import consume, identity, ok_schema
from app.services.analysis.framework_flow import bind, methods, sites
from app.services.analysis.lifecycle import PHP
from app.services.planning.framework_review import Task, read_context
from app.services.repair.candidate import digest
from app.services.repair.framework import guard
from tests.fixtures_typed import required
from tests.unit.test_curl_repairs import contract

PATH = "app/Services/Catalog.php"
SOURCE = r"""<?php
namespace App\Services;
use Illuminate\Support\Facades\Http as Web;
class Catalog {
 private const TARGET = 'https://catalog.example.org/books';
 public function latest() {
    $req = Web::acceptJson()->get(self::TARGET);
    $decoded = $req->throw()->json();
    return $decoded['reference'];
 }
}
"""
GUZZLE = (
    SOURCE.replace(r"Illuminate\Support\Facades\Http as Web", r"GuzzleHttp\ClientInterface")
    .replace("latest()", "latest(ClientInterface $client)")
    .replace("Web::acceptJson()->get(self::TARGET)", "$client->request('GET', self::TARGET)")
    .replace("$req->throw()->json()", "json_decode((string) $req->getBody(), true)")
)


def analyze(code: str) -> tuple[Task, dict[str, Any]] | None:
    spec = contract()
    ep = spec.endpoints[0]
    ep.responses[0].schemas_by_content_type["application/json"] = {
        "type": "object",
        "required": ["reference"],
        "properties": {"reference": {"type": "string"}},
    }
    funcs = {m.name: m for m in methods(PATH, code.encode())}
    for m in funcs.values():
        for site in sites(m):
            binding = bind(site, spec, {})
            if binding and (proof := consume(binding, ep, funcs)):
                step = PlanStepDraft(
                    step_id="STEP-01",
                    step_order=1,
                    title="test",
                    description="guard fields",
                    target_requirement_ids=["example"],
                    affected_files=[PATH],
                    acceptance_criteria=["reject bad shapes"],
                )
                return Task(step, binding, proof, (), (), ()), ok_schema(ep)
    return None


@pytest.mark.parametrize("code", [SOURCE, GUZZLE])
def test_real_shapes_and_reanalysis(code: str) -> None:
    task, shape = required(analyze(code))
    h = guard(task, shape, code.encode())
    changed = code.replace(h.search_block, h.replace_block)
    assert "is_string" in changed and "!== 200" in changed
    assert not Parser(PHP).parse(changed.encode()).root_node.has_error
    assert analyze(changed) is None


@pytest.mark.parametrize(
    "code",
    [
        SOURCE.replace("catalog.example.org", "unrelated.example.org"),
        SOURCE.replace("self::TARGET", "$unresolved"),
        SOURCE.replace("Web::acceptJson()", "Web::fake()"),
        SOURCE.replace("Web::acceptJson()", "Web::withoutVerifying()"),
        SOURCE.replace("Illuminate", "Unrelated"),
        SOURCE.replace("return $decoded['reference'];", "return $decoded['reference'] ?? '';"),
        SOURCE.replace("return $decoded", "if (!$decoded) throw new Exception(); return $decoded"),
        SOURCE.replace("$req->throw()", "$unrelated->throw()"),
        SOURCE.replace("$decoded =", "$req = $fallback; $decoded ="),
        SOURCE.replace("return $decoded", "return $other"),
        SOURCE.replace("['reference']", "['optional']"),
        GUZZLE.replace("GuzzleHttp", "Another"),
        GUZZLE.replace("$req =", "$client = other(); $req ="),
        GUZZLE.replace("'GET'", "'POST'"),
    ],
)
def test_no_edits_for_unresolved_or_guarded_calls(code: str) -> None:
    assert analyze(code) is None


@pytest.mark.parametrize(
    "path",
    [
        "tests/Unit/Caller.php",
        "src/Fake.php",
        "app/Fixtures/Reader.php",
        "tests/Feature/FooTest.php",
    ],
)
def test_nonproduction_files_excluded(path: str) -> None:
    assert not methods(path, SOURCE.encode())


def test_ambiguous_origin_and_configuration() -> None:
    spec = contract()
    spec.endpoints[0].path = "/shops/{company}/{location}/books"
    code = SOURCE.replace(
        "self::TARGET", "'https://catalog.example.org/shops/'.config('desk.store').'/books'"
    )
    (s,) = sites(methods(PATH, code.encode())[0])
    assert bind(s, spec, {}) is None
    files = {"config/desk.php": b"<?php return ['store'=>env('SHOP', 'uk/one')];"}
    assert required(bind(s, spec, files)).certainty == "configured"
    spec.endpoints.append(spec.endpoints[0].model_copy())
    assert bind(s, spec, files) is None


@pytest.mark.parametrize("different", [True, False])
def test_follow_local_identity_only_through_exact_queue_arguments(different: bool) -> None:
    code = r"""<?php
namespace App\Jobs;
use Illuminate\Support\Facades\Http;
class Push {
 public function __construct($details) { $this->details = $details; }
 public function handle() {
 Http::patch(env('STORE').'/books/'.$this->details['id'], $this->details); }
}"""
    caller = r"""<?php
namespace App\Actions;
use App\Jobs\Push;
use App\Models\Stock;
class Sync {
 public function submit(Stock $stock) {
 $payload=['id'=>$stock->id];
 Push::dispatch($payload);
 }
}"""
    if different:
        caller = caller.replace("$stock->id", "$stock->remote_number")
    model = r"<?php namespace App\Models; class Stock { public function name(){} }"
    funcs = {
        m.name: m
        for i, t in enumerate((code, caller, model))
        for m in methods(f"app/S{i}.php", t.encode())
    }
    (site,) = sites(funcs[r"App\Jobs\Push::handle"])
    spec = contract()
    ep = spec.endpoints[0]
    ep.method = "PATCH"
    ep.path = "/shops/{shop}/books/{book_number}"
    ob = required(bind(site, spec, {}))
    assert ob.certainty == "candidate"
    assert required(consume(ob, ep, funcs)).kind == "discarded_write"
    assert (identity(ob, funcs) is None) == different


def test_context_allows_pinned_read_only_metadata_but_not_drift(tmp_path: Path) -> None:
    (tmp_path / "composer.lock").write_bytes(b"{}")
    original = {"composer.lock": digest(b"{}")}
    assert read_context(tmp_path, original) == {"composer.lock": b"{}"}
    (tmp_path / "composer.lock").write_bytes(b"changed")
    with pytest.raises(ValueError):
        read_context(tmp_path, original)
    (tmp_path / ".env").write_bytes(b"")
    with pytest.raises(ValueError):
        read_context(tmp_path, {".env": digest(b""), "composer.lock": digest(b"changed")})
