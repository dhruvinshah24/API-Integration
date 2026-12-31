"""Offline assessment. The expected results are loaded only by the scorer."""
from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any
from zipfile import ZipFile, ZipInfo

from app.core.config import Settings
from app.schemas.ai import IntegrationPlanDraft
from app.services.ai.base import AIProvider, AIRequest, AIResponse
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import REVIEWED_PLAN_PROMPT_VERSION, build_default_prompt_registry
from app.services.ai.review_coordinator import coordinate_plan_review
from app.services.analysis import (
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
from evaluation.enterprise.measure import mounted
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_plan_self_review import MemoryLedger

ROOT = Path(__file__).parent


def replay(tmp: Path, provider: AIProvider, *, model: str | None=None, call_limit: int | None=None, token_limit: int | None=None, telemetry: dict[str, Any] | None=None) -> dict[str, Any]:
    """No live CLI. External adapters require explicit limits and caller-side spend approval."""
    from tests.unit.test_gap_matcher_audit_regressions import _assert_provenance

    if type(provider) is not MockAIProvider and not (
        model
        and isinstance(call_limit, int)
        and 1 <= call_limit <= 6
        and isinstance(token_limit, int)
        and token_limit > 0
    ):
        raise ValueError("External evaluation requires model, call and token limits")
    pins = json.loads((ROOT / "pins.json").read_bytes())
    actual = {
        p.relative_to(ROOT).as_posix() for p in (ROOT / "warehouse").rglob("*") if p.is_file()
    }
    if actual != {name for name in pins if name.startswith("warehouse/")}:
        raise ValueError("Unpinned repository files")
    for name, digest in pins.items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError(name)
    conf = Settings(_env_file=None, storage_root=tmp)
    if model:
        conf.ai_model = model
    if call_limit is not None:
        conf.ai_review_max_calls = min(conf.ai_review_max_calls, call_limit)
    if token_limit is not None:
        conf.ai_review_token_budget = min(conf.ai_review_token_budget, token_limit)
    path = "warehouse.zip"
    folder = ROOT / "warehouse"
    with ZipFile(tmp / path, "w") as archive:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                archive.writestr(ZipInfo(f.relative_to(folder).as_posix()), f.read_bytes())
    raw = (tmp / path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    repo = str(uuid.uuid5(uuid.NAMESPACE_URL, sha))
    data = (ROOT / "depot.json").read_bytes()
    _, document = extract_openapi_document(data, source_id="depot", filename="depot.json")
    spec = build_service_spec_bundle(
        parsed_results=[document], doc_bundle_hash=hashlib.sha256(data).hexdigest()
    )
    root = tmp / "src"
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
    config = inspect_static_config_files(
        root, included_paths=sorted(manifest), repo_source_id=repo
    )
    with mounted(root, conf) as runner:
        ast = scan_repository(
            runner,
            conf,
            case_id=uuid.uuid4(),
            root=root,
            manifest=manifest,
            target=composer.parser_target_version,
            job_id=uuid.uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *_: None,
        )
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
    attach_index(cap, ast, inspect)
    matrix = _match(spec, cap, rules_version=conf.gap_rules_version)
    _assert_provenance(matrix, spec, cap, {"depot"})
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
    ledger = MemoryLedger()
    from app.services.ai.review_coordinator import ReviewStoppedError

    compiled = []
    if telemetry is not None:
        telemetry.update(
            chars=context.char_count,
            scoped_preview="scoped_evidence_preview" in context.user_content,
            truncated=context.truncated,
            omitted=list(context.omitted_fields),
            calls=[],
        )

    class Measured:
        provider_name = provider.provider_name

        def generate_structured_json(self, request: AIRequest) -> AIResponse:
            from time import perf_counter

            entry: dict[str, Any] = {
                "provider": self.provider_name,
                "model": request.model,
                "version": request.metadata.get("prompt_template_version"),
            }
            start = perf_counter()
            try:
                response = provider.generate_structured_json(request)
                entry.update(model=response.model, usage=asdict(response.usage))
                return response
            except Exception as error:
                entry["error"] = type(error).__name__
                raise
            finally:
                entry["elapsed_ms"] = round((perf_counter() - start) * 1000)
                if telemetry is not None:
                    telemetry["calls"].append(entry)

    def compile_one(d: IntegrationPlanDraft) -> IntegrationPlanDraft:
        proposal = compile_reviewed_plan(d, facts, discovered_tests=auto)
        compiled.append(proposal)
        return proposal

    try:
        draft = coordinate_plan_review(
            provider=Measured(),
            settings=conf,
            facts=facts,
            compile_plan=compile_one,
            template=build_default_prompt_registry().get(
                "integration_plan_draft", version=REVIEWED_PLAN_PROMPT_VERSION
            ),
            context=context,
            check_abort=lambda: None,
            ledger=ledger,
        ).draft
    except ReviewStoppedError as exc:
        print(exc)
        return dict(
            matrix=matrix, cap=cap, spec=spec, **({"blocked": compiled[-1]} if compiled else {})
        )
    from app.services.planning import reports

    reports.verify_publication(
        draft, matrix, reports.ReportContext("Warehouse", "Procurement", "Depot", "warehouse")
    )
    return dict(matrix=matrix, cap=cap, draft=draft, spec=spec)


if __name__ == "__main__":
    import sys

    out = Path(sys.argv[1])
    out.mkdir()
    with tempfile.TemporaryDirectory() as d:
        telemetry: dict[str, Any] = {}
        try:
            result = replay(Path(d), MockAIProvider(), telemetry=telemetry)
        finally:
            (out / "telemetry.json").write_text(json.dumps(telemetry, indent=2), encoding="utf8")
        for name, value in result.items():
            (out / (name + ".json")).write_text(value.model_dump_json(indent=2), encoding="utf8")
