"""Offline Laravel receiver and callback integration controls."""
from __future__ import annotations

import hashlib
import io
import zipfile
from typing import Any, NoReturn
from uuid import uuid4

import pytest
from tree_sitter import Node, Parser

from app.core.config import Settings
from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.services.ai.base import AIRequest
from app.services.ai.operation_packets import SectionStore, package_operations
from app.services.analysis import (
    inspect_composer_manifest,
    select_framework_adapter,
)
from app.services.analysis.batches import scan_repository
from app.services.analysis.lifecycle import PHP as LANGUAGE
from app.services.analysis.lifecycle import src, walk
from app.services.analysis.repository_index import attach_index
from app.services.analysis.request_lineage import fields, nested_fields, option_fields, origin
from app.services.planning.plan_review import PlanFacts
from app.services.planning.request_evidence import condition, destination
from app.services.repository.zip_security import inspect_repo_zip_bytes
from evaluation.enterprise.measure import mounted
from tests.fixtures_typed import required, sparse

PHP = r"""<?php
namespace Depot;
use Illuminate\Support\Facades\Http;
final class Board {
    public function load(){
        $params=['limit'=>(int)config('settings.limit'), 'pick'=>implode(',', ['sku','weight'])];
        return Http::get('https://stock.example.org/v1/catalog',$params);
    }
    public function wrong(){
        return Http::get('https://alt.example.org/v1/catalog',['region'=>'us']);
    }
    public function inbound(){
        return Http::post('https://stock.example.org/v1/catalog',['site'=>['code'=>'x']]);
    }
    public function job(){
        Event::listen(Booked::class, Send::class);
        Update::dispatch()->afterCommit();
    }
    public function overwritten(){
        $data=['limit'=>5];
        $data[$key]=6;
        return Http::get('https://stock.example.org/elsewhere',$data);
    }
}
"""


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> tuple[PhpAstScannerResult, CapabilityMap]:
    root = tmp_path_factory.mktemp("lineage")
    s = Settings(_env_file=None)
    repo = str(uuid4())
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as w:
        w.writestr("app/Transport.php", PHP)
        w.writestr(
            "tests/FakeTest.php", PHP.replace("Depot", "Fake").replace("rates.test", "fake.test")
        )
        w.writestr("composer.json", '{"require":{"laravel/framework":"^11.0"}}')
    ins = inspect_repo_zip_bytes(
        stream.getvalue(),
        max_archive_bytes=s.max_repo_upload_bytes,
        max_archive_entries=s.max_repo_archive_entries,
        max_extracted_files=s.max_repo_extracted_files,
        max_single_file_bytes=s.max_repo_single_file_bytes,
        max_total_uncompressed_bytes=s.max_repo_total_uncompressed_bytes,
        max_dir_depth=s.max_repo_dir_depth,
        extract_dir=root,
    )
    comp = inspect_composer_manifest(root, repo_source_id=repo, evidence_prefix=".")
    with mounted(root, s) as r:
        ast = scan_repository(
            r,
            s,
            case_id=uuid4(),
            root=root,
            manifest={i.relative_path: i.sha256 for i in ins.included_files},
            target="8.4",
            job_id=uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *a: None,
        )

    ad = select_framework_adapter(ast_result=ast, composer=comp, config_result=None)
    cap = ad.build_capability_map(
        ast_result=ast,
        composer=comp,
        config_result=None,
        repo_source_id=repo,
        snapshot_hash=hashlib.sha256(stream.getvalue()).hexdigest(),
        total_files_in_archive=3,
        excluded_files_count=len(ins.excluded_files),
    )
    attach_index(cap, ast, ins)

    return ast, cap


def test_scoped_query_and_payload(data: tuple[PhpAstScannerResult, CapabilityMap]) -> None:
    _, cap = data
    traces = {
        required(c.caller_symbol).split("::")[-1]: required(c.request_trace)
        for c in cap.external_http_clients
    }
    a = traces["load"]
    assert a.digest == a.compute_digest()
    assert [(s.name, s.location) for s in a.slots] == [("limit", "query"), ("pick", "query")]
    assert a.slots[1].values == ["sku", "weight"]
    assert a.slots[0].config_key == "settings.limit"
    assert [s.name for s in traces["wrong"].slots] == ["region"]
    assert ("site.code", "json") in [(s.name, s.location) for s in traces["inbound"].slots]
    assert not traces["overwritten"].slots
    changed = a.model_copy(deep=True)
    changed.slots[0].name = "other"
    assert changed.digest != changed.compute_digest()


def test_async_not_synchronous(data: tuple[PhpAstScannerResult, CapabilityMap]) -> None:
    index = required(data[1].repository_index)
    assert any("after-commit" in x for x in index.scheduling_sites)
    assert any("listener registration" in x for x in index.scheduling_sites)
    assert not any(e.target.endswith("::handle") for e in index.edges)


def expr(code: str) -> Node:
    tree = Parser(LANGUAGE).parse(("<?php " + code + ";").encode())
    return tree.root_node.named_children[-1].named_children[0]


@pytest.mark.parametrize("lib", ["symfony_http_client", "guzzle"])
def test_options(lib: str) -> None:
    options = expr(
        "['query'=>['part'=>1],'headers'=>['part'=>2,'Authorization'=>'secret'],'json'=>['part'=>3],'multipart'=>[['name'=>'scan','contents'=>$file]]]"
    )
    facts = option_fields(options, lib)
    assert {p for p, n, _ in facts if n == "part"} == {"query", "header", "json"}
    assert not any(name == "Authorization" for _, name, _ in facts)
    assert any(p == "multipart" for p, _, _ in facts) == (lib == "guzzle")
    assert not option_fields(expr("['base_uri'=>'override','query'=>['part'=>1]]"), lib)


@pytest.mark.parametrize(
    "code,value", [("['a'=>1]+['a'=>2]", "1"), ("array_merge(['a'=>1],['a'=>2])", "2")]
)
def test_precedence(code: str, value: str) -> None:
    assert src(fields(expr(code))["a"]) == value
    assert not fields(expr("['a'=>1,...$unknown]"))
    assert "a.b" in nested_fields(expr("['a'=>['b'=>1]]"))


@pytest.mark.parametrize("a,b", [(1, 2), (2, 1), (2, 2)])
def test_alternatives(a: str, b: str) -> None:
    text = "<?php class Desk {function send(){" + (
        f"if ($x) {{$q=['a'=>{a}];}} else {{$q=['a'=>{b}];}} return fetch($q);}}}}"
    )
    root = Parser(LANGUAGE).parse(text.encode()).root_node
    method = next(walk(root, "method_declaration"))
    var = list(walk(method, "variable_name"))[-1]
    values = origin(var, method, var.start_byte)
    assert [src(fields(v)["a"]) for v in values] == [str(a), str(b)]


@pytest.mark.parametrize(
    "bad",
    [
        "http://p.org/a",
        "https://p.org:8443/a",
        "https://p.org/b",
        "https://evil.org/a",
        "https://user:pass@p.org/a",
        "https://p.org/../a",
    ],
)
def test_origin_isolation(bad: str) -> None:
    assert destination("https://p.org/a") != destination(bad)


def test_conditions_and_packet_integrity() -> None:
    assert "commercial" in condition("Only required for commercial subscriptions.")
    assert "Confirm" in condition("Required if configured.")
    assert not condition("This is optional.")

    class Stale(SectionStore):
        def __init__(self) -> None:
            pass

        def load(self, key: str, limit: int) -> dict[str, Any]:
            return {"rows": [{"requirement_id": "r", "status": "missing"}], "catalog": {}}

    with pytest.raises(ValueError, match="checkpoint"):
        package_operations(
            [{"requirement_id": "r", "status": "requires_investigation"}], 1024, Stale()
        )


def test_no_unsafe_retry_and_budget_at_boundary() -> None:

    from app.services.ai.base import AITimeoutError
    from app.services.ai.context_builder import BuiltPlanningContext
    from app.services.ai.mock_provider import MockAIProvider
    from app.services.ai.prompts import REVIEWED_PLAN_PROMPT_VERSION, build_default_prompt_registry
    from app.services.ai.review_coordinator import ReviewStoppedError, coordinate_plan_review
    from tests.unit.test_plan_self_review import MemoryLedger

    class OfflineTimeout(MockAIProvider):
        attempts = 0

        def generate_structured_json(self, request: AIRequest) -> NoReturn:
            self.attempts += 1
            raise AITimeoutError("synthetic timeout")

    def attempt(length: int) -> tuple[int, int]:
        provider = OfflineTimeout()
        provider.provider_name = "offline-test"
        context = BuiltPlanningContext(
            user_content="x" * length,
            char_count=length,
            estimated_input_tokens=length // 4,
            truncated=False,
            omitted_fields=(),
            truncation_reasons=(),
            valid_requirement_ids=frozenset({"A"}),
            expected_gap_statuses={"A": "requires_investigation"},
            valid_doc_source_ids=frozenset(),
            valid_repo_files=frozenset(),
            expected_repo_source_id="r",
            evidence_manifest=("A",),
        )
        ledger = MemoryLedger()
        with pytest.raises((AITimeoutError, ReviewStoppedError)):
            coordinate_plan_review(
                provider=provider,
                settings=Settings(_env_file=None, ai_max_context_chars=32000),
                facts=sparse(PlanFacts, guidance={}),
                compile_plan=lambda d: d,
                template=build_default_prompt_registry().get(
                    "integration_plan_draft", version=REVIEWED_PLAN_PROMPT_VERSION
                ),
                context=context,
                check_abort=lambda: None,
                ledger=ledger,
            )
        return provider.attempts, len(ledger.calls)

    assert attempt(32000) == (1, 1)
    assert attempt(32001) == (0, 0)
