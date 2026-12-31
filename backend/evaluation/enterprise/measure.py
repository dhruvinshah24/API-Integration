"""Run the offline multi-module scale and checkpoint-recovery probes with Docker."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator, Set
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import PhpAstScannerResult, RepositoryIndex
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai.base import AIRequest, AIResponse
from app.services.planning.plan_review import PlanFacts

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import contextlib
import tarfile
import tracemalloc
from time import perf_counter
from zipfile import ZipFile, ZipInfo

from app.core.config import Settings
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import REVIEWED_PLAN_PROMPT_VERSION, build_default_prompt_registry
from app.services.ai.review_coordinator import coordinate_plan_review
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.analysis.batches import scan_repository
from app.services.analysis.repository_index import attach_index
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.developer_guide import read_planning_sources, with_developer_guidance
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.test_candidates import existing_payload_tests
from app.services.repository.zip_security import inspect_repo_zip_bytes
from app.services.spec.normalizer import build_service_spec_bundle
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_plan_self_review import MemoryLedger


@contextlib.contextmanager
def mounted(root: Path, conf: Settings) -> Iterator[DockerPhpAstRunner]:
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker is required")
    loader = "iap-offline-" + uuid.uuid4().hex[:10]

    class ProbeRunner(DockerPhpAstRunner):
        def build_docker_command(self, **kw: Any) -> list[str]:
            cmd = super().build_docker_command(**kw)
            i = cmd.index("--mount")
            cmd[i : i + 2] = ["--volumes-from", loader + ":ro"]
            return cmd

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for f in root.rglob("*"):
            if f.is_file() and f.suffix.lower() in [".php", ".phtml", ".inc"]:
                info = tarfile.TarInfo(f.relative_to(root).as_posix())
                info.size = f.stat().st_size
                with f.open("rb") as h:
                    tar.addfile(info, h)
    subprocess.run(  # noqa: S603 - fixed argv, local Docker, random container name
        [
            docker,
            "run",
            "--pull=never",
            "-d",
            "--rm",
            "--name",
            loader,
            "--network=none",
            "--user=0:0",
            "--entrypoint",
            "sh",
            "--mount",
            "type=volume,dst=/repo,volume-nocopy",
            conf.php_ast_image,
            "-c",
            "sleep 600",
        ],
        check=True,
    )
    try:
        subprocess.run([docker, "cp", "-", loader + ":/repo/"], input=buf.getvalue(), check=True)  # noqa: S603
        yield ProbeRunner(conf)
    finally:
        subprocess.run([docker, "stop", "-t", "1", loader], check=True)  # noqa: S603


def fixture(size: int, operations: int=1) -> bytes:
    """Two provider URLs, shared client, deep callers, tests and an unbound dynamic call."""
    files = {
        "app/Modules/Dispatch/CarrierClient.php": r"""<?php
namespace App\Modules\Dispatch;
use Illuminate\Support\Facades\Http;
final class CarrierClient {
    public function book(string $reference, string $priority) {
        return Http::asJson()->post('https://carrier.test/v1/bookings', [
            'reference' => $reference,
        ]);
    }
    public function notify(string $reference) {
        return Http::post('https://alerts.test/v1/events', ['reference' => $reference]);
    }
}
""",
        "app/Modules/Orders/BookingService.php": r"""<?php
namespace App\Modules\Orders;
use App\Modules\Dispatch\CarrierClient;
final class BookingService {
    public function __construct(private CarrierClient $carrier) {}
    public function submit(string $reference, string $priority) {
        return $this->carrier->book($reference, $priority);
    }
}
""",
        "app/Modules/Orders/OrderController.php": r"""<?php
namespace App\Modules\Orders;
use Illuminate\Http\Request;
final class OrderController {
    public function store(Request $request, BookingService $service) {
        $data = $request->validate([
            'reference'=>'required|string', 'priority'=>'required|in:rush,normal'
        ]);
        $result = $service->submit($data['reference'], $data['priority']);
        if ($result->status() !== 201) { abort(502); }
        return $result->json();
    }
}
""",
        "app/Modules/Returns/Jobs/ReturnJob.php": r"""<?php
namespace App\Modules\Returns\Jobs;
use App\Modules\Dispatch\CarrierClient;
class ReturnJob implements \Illuminate\Contracts\Queue\ShouldQueue {
    public function handle(CarrierClient $carrier) {
        return $carrier->book('return', 'normal');
    }
}
""",
        "routes/web.php": r"""<?php
use Illuminate\Support\Facades\Route;
use App\Modules\Orders\OrderController;
Route::post('/orders', [OrderController::class, 'store'])->middleware('auth');
""",
        "tests/Feature/ZZCarrierTest.php": r"""<?php
namespace Tests\Feature;
use Tests\TestCase;
use App\Modules\Dispatch\CarrierClient;
use Illuminate\Support\Facades\Http;
use Illuminate\Http\Client\Request;
final class ZZCarrierTest extends TestCase {
    public function test_sends_booking(): void {
        Http::preventStrayRequests();
        Http::fake(['https://carrier.test/v1/bookings' => Http::response([], 201)]);
        (new CarrierClient())->book('example', 'rush');
        Http::assertSent(fn (Request $request): bool => $request->method() === 'POST'
            && $request->url() === 'https://carrier.test/v1/bookings'
            && $request['reference'] === 'example');
    }
}
""",
        "app/Listeners/OrderListener.php": r"""<?php
namespace App\Listeners;
trait Tracks { public function emit(array $event) { return ['meta'=>['id'=>$event['id']]]; } }
enum Tier: string { case Rush = 'rush'; }
abstract class Handler { use Tracks; }
class OrderListener extends Handler {
    const TOPIC = 'orders';
    public function handle(object $event) {
        $action=$event->method; return $this->$action($event->data);
    }
}
""",
    }
    for n in range(operations - 1):
        files[f"app/Modules/Booking{n}/BookingClient.php"] = rf"""<?php
namespace App\Modules\Booking{n};
use Illuminate\Support\Facades\Http;
final class BookingClient {{
    public function submit(string $reference, string $priority) {{
        return Http::post('https://carrier.test/v1/bookings{n}', [
            'reference' => $reference,
        ]);
    }}
}}
"""
    for i in range(size - len(files)):
        if i % 4 == 0:
            files[f"tests/Feature/Area{i}Test.php"] = f"""<?php
namespace Tests\\Feature;
use Illuminate\\Support\\Facades\\Http;
final class Area{i}Test extends \\Tests\\TestCase {{
    public function test_notification(): void {{
        Http::preventStrayRequests();
        Http::fake(['https://alerts.test/v1/events'=>Http::response([],201)]);
        (new \\App\\Modules\\Dispatch\\CarrierClient())->notify('ref');
        Http::assertSent(fn($r)=> $r->method()==='POST' && $r->url()==='https://alerts.test/v1/events');
    }}
}}
"""
        else:
            prev = f"Layer{i - 1}" if i % 4 != 1 else r"\App\Modules\Orders\BookingService"
            files[f"app/Modules/Area{i // 100}/Layer{i}.php"] = f"""<?php
namespace App\\Modules\\Area{i // 100};
final class Layer{i} {{
    public function __construct(private {prev} $service) {{}}
    public function submit(string $reference, string $priority) {{
        return $this->service->submit($reference, $priority);
    }}
}}
"""
    assert len(files) == size
    files["composer.json"] = json.dumps({"require": {"php": "^8.2", "laravel/framework": "^11.0"}})
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        for name, source in sorted(files.items()):
            archive.writestr(ZipInfo(name), source)
    return buf.getvalue()


def contract(operations: int=1) -> ServiceSpec:
    fields = {
        "reference": {"type": "string"},
        "priority": {"type": "string", "enum": ["rush", "normal"]},
    }
    raw = json.dumps(
        {
            "openapi": "3.0.3",
            "info": {"title": "Carrier", "version": "1.0"},
            "servers": [{"url": "https://carrier.test"}],
            "paths": {
                "/v1/bookings" + suffix: {
                    "post": {
                        "operationId": "book" + suffix,
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Booking"}
                                }
                            },
                        },
                        "responses": {"201": {"description": "Booking created"}},
                    }
                }
                for suffix in ["", *(str(i) for i in range(operations - 1))]
            },
            "components": {
                "schemas": {
                    "Booking": {"type": "object", "properties": fields, "required": list(fields)}
                }
            },
        }
    ).encode()
    _, doc = extract_openapi_document(raw, source_id="carrier", filename="carrier.json")
    return build_service_spec_bundle(
        parsed_results=[doc], doc_bundle_hash=hashlib.sha256(raw).hexdigest()
    )


def fixture_scores(operations: int, spec: ServiceSpec, idx: RepositoryIndex, matrix: GapMatrix, draft: IntegrationPlanDraft, facts: PlanFacts) -> dict[str, dict[str, int]]:
    """Raw counts for declared fixture targets only. Nothing is human-adjudicated."""
    targets = {"/v1/bookings": r"App\Modules\Dispatch\CarrierClient::book"}
    for n in range(operations - 1):
        targets[f"/v1/bookings{n}"] = rf"App\Modules\Booking{n}\BookingClient::submit"
    controller = r"App\Modules\Orders\OrderController::store"
    job = r"App\Modules\Returns\Jobs\ReturnJob::handle"
    service = r"App\Modules\Orders\BookingService::submit"
    root = targets["/v1/bookings"]
    nodes = {controller, service, job, *targets.values()}
    expected_edges = {
        ("POST /orders", controller),
        (controller, service),
        (service, root),
        (job, root),
    }
    edges = {
        (e.source, e.target)
        for e in idx.edges
        if e.source in nodes | {"POST /orders"} and e.kind in {"route", "typed_call"}
    }
    scores = {}

    def compare(metric: str, expected: Set[object], observed: Set[object]) -> None:
        scores[metric] = dict(
            correct=len(expected & observed), expected=len(expected), observed=len(observed)
        )

    compare("selected_production_edges", expected_edges, edges)
    compare(
        "selected_methods",
        nodes,
        {s.name for s in idx.symbols if s.kind == "method" and s.name in nodes},
    )
    modules = {s.split("\\")[2] for s in nodes}
    compare(
        "target_modules",
        modules,
        {
            f.module.split("/")[-1]
            for f in idx.files
            if f.module.startswith("app/Modules/") and f.module.split("/")[-1] in modules
        },
    )
    compare(
        "operations", {("POST", p) for p in targets}, {(e.method, e.path) for e in spec.endpoints}
    )
    compare(
        "required_fields",
        {(p, k) for p in targets for k in ("reference", "priority")},
        {
            (e.path, k)
            for e in spec.endpoints
            if e.request_body
            for k in e.request_body.schemas_by_content_type["application/json"].get("required", [])
        },
    )
    compare(
        "responses",
        {(p, "201", False) for p in targets},
        {
            (e.path, r.status_code, bool(r.schemas_by_content_type))
            for e in spec.endpoints
            for r in e.responses
        },
    )
    compare(
        "unspecified_auth_and_headers",
        set(targets),
        {e.path for e in spec.endpoints if not e.auth_scheme_names and not e.parameters},
    )
    expected = {
        "CFG": "already_implemented",
        "EP": "already_implemented",
        "REQ": "partially_implemented",
        "RESP": "requires_investigation",
    }
    from collections import Counter

    expected_rows = Counter({(k, v): 1 if k == "CFG" else operations for k, v in expected.items()})
    rows: Counter[tuple[str, str]] = Counter((i.requirement_id.split("-")[1], i.status) for i in matrix.items)
    scores["classification_by_category"] = dict(
        correct=(expected_rows & rows).total(),
        expected=expected_rows.total(),
        observed=rows.total(),
    )
    compare(
        "request_witness",
        {(p, s, ("reference",)) for p, s in targets.items()},
        {
            (
                facts.operation_keys[i.requirement_id][1],
                c.call_source.symbol_name,
                tuple(c.payload_paths),
            )
            for i in matrix.items
            if i.requirement_id.startswith("REQ-REQ-")
            for c in i.outbound_operations
        },
    )
    review = draft.plan_review
    assert review is not None
    compare(
        "step_scope",
        {
            (p, s.split("::")[0].replace("App\\", "app\\").replace("\\", "/") + ".php", s)
            for p, s in targets.items()
        },
        {
            (facts.operation_keys[rid][1], scope.file_path, scope.symbol)
            for r in review.steps
            for rid in r.guidance
            for scope in r.scope
        },
    )
    compare(
        "test_method",
        {("tests/Feature/ZZCarrierTest.php", "test_sends_booking")},
        {
            (t.file_path, m)
            for r in review.steps
            for t in r.supporting_tests
            for m in t.test_methods
        },
    )
    compare(
        "dispositions",
        {
            (p, key, kind)
            for p in targets
            for key, kind in (("REQ", "implementation"), ("RESP", "investigation"))
        },
        {
            (facts.operation_keys[d.requirement_id][1], d.requirement_id.split("-")[1], d.kind)
            for d in review.dispositions
        },
    )
    return scores


def measure(size: int, tmp: Path, operations: int=1) -> None:
    conf = Settings(_env_file=None, storage_root=tmp)
    path = "sample.zip"
    raw = fixture(size, operations)
    (tmp / path).write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    repo = str(uuid.uuid4())
    root = tmp / "src"
    times = {}
    tracemalloc.start()
    start = t0 = perf_counter()

    def tick(label: str) -> None:
        nonlocal t0
        t = perf_counter()
        times[label] = round(t - t0, 3)
        t0 = t

    spec = contract(operations)
    tick("contract")
    inspect = inspect_repo_zip_bytes(
        raw,
        max_archive_bytes=conf.max_repo_upload_bytes,
        max_archive_entries=conf.max_repo_archive_entries,
        max_extracted_files=conf.max_repo_extracted_files,
        max_single_file_bytes=conf.max_repo_single_file_bytes,
        max_total_uncompressed_bytes=conf.max_repo_total_uncompressed_bytes,
        max_dir_depth=conf.max_repo_dir_depth,
        extract_dir=root,
    )
    manifest = {f.relative_path: f.sha256 for f in inspect.included_files}
    composer = inspect_composer_manifest(root, repo_source_id=repo, evidence_prefix=".")
    config = inspect_static_config_files(root, included_paths=sorted(manifest), repo_source_id=repo)
    tick("inventory")
    with mounted(root, conf) as runner:
        tick("staging_for_parser")
        calls = []
        original = runner.scan_batch

        def count(**kw: Any) -> PhpAstScannerResult:
            calls.append(kw.get("start", 0))
            return original(**kw)

        case = uuid.uuid4()

        def progress(_: int, stage: str) -> None:
            if stage.startswith("php_batch_500_") and not times.get("interrupted"):
                tick("interrupted")
                raise InterruptedError

        def scan(attempt: int) -> PhpAstScannerResult:
            return scan_repository(
                runner,
                conf,
                case_id=case,
                root=root,
                manifest=manifest,
                target=composer.parser_target_version,
                job_id=uuid.uuid4(),
                attempt=attempt,
                check=lambda: None,
                progress=progress,
            )

        with patch.object(runner, "scan_batch", count):
            try:
                ast = scan(1)
            except InterruptedError:
                ast = scan(2)
        tick("ast")
        assert len(calls) == len(set(calls))
    tick("parser_cleanup")
    cap = select_framework_adapter(
        ast_result=ast, composer=composer, config_result=config
    ).build_capability_map(
        repo_source_id=repo,
        snapshot_hash=sha,
        total_files_in_archive=len(manifest),
        excluded_files_count=0,
        ast_result=ast,
        composer=composer,
        config_result=config,
    )
    tick("adapter")
    attach_index(cap, ast, inspect)
    tick("index_graph")
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    tick("matching")
    facts = build_plan_facts(spec, matrix, cap, set(manifest))
    sources = read_planning_sources(conf, path, cap, manifest)
    auto = existing_payload_tests(facts, cap, frozenset(), sources)
    facts = with_developer_guidance(facts, cap, spec, sources, auto)
    context = build_secure_planning_context(
        integration_title=spec.title,
        integration_goal="Match the provider contract",
        spec=spec,
        capability_map=cap,
        gap_matrix=matrix,
        repo_manifest_files=manifest,
        planning_facts=facts,
        operation_evidence=facts.operation_evidence,
        developer_guidance=facts.guidance,
        context_version="review-v3",
    )
    tick("retrieval")
    ledger = MemoryLedger()

    class TimedMock(MockAIProvider):
        def generate_structured_json(self, request: AIRequest) -> AIResponse:
            r = super().generate_structured_json(request)
            tick("through_call_" + str(len(ledger.calls)))
            return r

    draft = coordinate_plan_review(
        provider=TimedMock(),
        settings=conf,
        facts=facts,
        compile_plan=lambda d: compile_reviewed_plan(d, facts, discovered_tests=auto),
        template=build_default_prompt_registry().get(
            "integration_plan_draft", version=REVIEWED_PLAN_PROMPT_VERSION
        ),
        context=context,
        check_abort=lambda: None,
        ledger=ledger,
    ).draft
    tick("final_validate")
    total = perf_counter() - start
    idx = cap.repository_index
    assert idx is not None and draft.plan_review is not None and draft.ai_review is not None
    steps = draft.plan_review.steps
    metrics: dict[str, Any] = dict(
        operations=operations,
        php=size,
        parsed=sum(x.state == "parsed" for x in idx.files),
        files=len(idx.files),
        symbols=len(idx.symbols),
        edges=len(idx.edges),
        times=times,
        total_s=round(total, 3),
        peak_python_mib=round(tracemalloc.get_traced_memory()[1] / 2**20, 2),
        cap_bytes=len(cap.model_dump_json().encode()),
        cache_bytes=sum(p.stat().st_size for p in tmp.rglob("*.bin")),
        archive_bytes=len(raw),
        batches=calls,
        requirements=[(i.status, i.requirement_id) for i in matrix.items],
        dispositions=[d.kind for d in draft.plan_review.dispositions],
        scope=[s.symbol for r in steps for s in r.scope],
        tests=[t.file_path for r in steps for t in r.supporting_tests],
        raw=ledger.results[1]["raw_quality"],
        compiled=ledger.results[1]["compiled_quality"],
        calls=draft.ai_review.calls,
        refinements=draft.ai_review.refinements,
        context_chars=context.char_count,
    )
    metrics["test_candidates"] = len(cap.http_fake_tests)
    metrics["truncated"] = context.truncated
    metrics["omitted"] = list(context.omitted_fields)
    metrics["scorecard"] = fixture_scores(operations, spec, idx, matrix, draft, facts)
    print(json.dumps(metrics), flush=True)
    tracemalloc.stop()
    for metric, counts in metrics["scorecard"].items():
        assert counts["correct"] == counts["expected"] == counts["observed"], (metric, counts)
    assert metrics["parsed"] == size
    assert len(metrics["scope"]) == operations and set(metrics["scope"]) == {
        r"App\Modules\Dispatch\CarrierClient::book",
        *(rf"App\Modules\Booking{i}\BookingClient::submit" for i in range(operations - 1)),
    }
    assert len(matrix.items) == 1 + 3 * operations
    assert metrics["dispositions"].count("investigation") == operations
    assert metrics["dispositions"].count("implementation") == operations
    assert all("priority" in s.title for s in draft.api_integration_steps)
    assert metrics["refinements"] == 0 and metrics["calls"] == 2
    assert metrics["compiled"]["blocking_findings"] == 0
    assert any("POST /orders" in row for g in steps[0].guidance.values() for row in g.related)
    assert metrics["test_candidates"] > size // 5
    assert metrics["tests"] == ["tests/Feature/ZZCarrierTest.php"]
    assert len({d.requirement_id for d in draft.plan_review.dispositions}) == len(facts.actionable)
    assert any(
        "OrderController::store" in row for g in steps[0].guidance.values() for row in g.related
    )
    assert any("ReturnJob" in row for g in steps[0].guidance.values() for row in g.related)
    # Legacy relationship expansion must not duplicate the ranked graph in large reports.
    assert all(len(g.related) < 45 for g in steps[0].guidance.values())


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("sizes", type=int, nargs="*", default=[100, 500, 1500, 5000])
    parser.add_argument("--operations", type=int, choices=[1, 5], default=1)
    args = parser.parse_args()
    for n in args.sizes:
        if not 100 <= n <= 6000:
            parser.error("Select 100 to 6000 files.")
        with tempfile.TemporaryDirectory() as directory:
            measure(n, Path(directory), args.operations)
