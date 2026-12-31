"""Compare source-authored operation labels with PHP AST, matcher and mock planner evidence."""

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.core.config import Settings
from app.services.ai.base import AIRequest
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import REVIEWED_PLAN_PROMPT_VERSION, build_default_prompt_registry
from app.services.ai.validator import validate_ai_plan_draft
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.spec.normalizer import build_service_spec_bundle

ROOT = Path(__file__).resolve().parent
HOST = "https://catalog.example.test"
FILE = "Case.php"
SECTIONS = {
    "endpoints", "endpoints.auth", "endpoints.request", "endpoints.responses", "required_headers",
}


def digest(blob):
    return sha256(blob).hexdigest()


def load():
    manifest = json.loads((ROOT / "manifest.json").read_bytes())
    for file, expected in manifest.items():
        if digest((ROOT / file).read_bytes()) != expected:
            raise ValueError(f"Frozen input changed: {file}")
    cases, oracle = [json.loads((ROOT / name).read_bytes()) for name in ("cases.json", "oracle.json")]
    if {row["id"] for row in cases} != oracle.keys():
        raise ValueError("Case and oracle inventories differ.")
    return cases, oracle


def contract(case):
    api = {
        "openapi": "3.0.3", "info": {"title": case["id"], "version": "1"},
        "servers": [{"url": HOST}], "paths": {},
    }
    for row in case["operations"]:
        operation = {
            "operationId": row["id"],
            "responses": {status: {"description": "Documented status"}
                          for status in row.get("statuses", [])},
        }
        if row.get("summary"):
            operation["summary"] = row["summary"]
        if row.get("header"):
            operation["parameters"] = [{
                "in": "header", "name": row["header"], "required": True,
                "schema": {"type": "string"},
            }]
        if row.get("bearer"):
            api["components"] = {"securitySchemes": {"Token": {"type": "http", "scheme": "bearer"}}}
            operation["security"] = [{"Token": []}]
        if row.get("body"):
            operation["requestBody"] = {"required": True, "content": {"application/json": {
                "schema": {"type": "object", "required": ["item"], "properties": {
                    "item": {"type": "object", "required": ["sku", "quantity"], "properties": {
                        "sku": {"type": "string", "minLength": 1},
                        "quantity": {"type": "integer", "minimum": 1},
                    }},
                }},
            }}}
        api["paths"].setdefault(row["path"], {})[row["method"].lower()] = operation
    return json.dumps(api).encode()


def observe(root, case, labels, ast, settings):
    cid = case["id"]
    raw = contract(case)
    spec_hash = digest(raw)
    _, parsed = extract_openapi_document(raw, source_id="contract", filename="contract.json")
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=spec_hash)
    source, = [row for row in ast.files if row.relative_path == f"{cid}/{FILE}"]
    if source.parse_errors:
        raise ValueError(f"Invalid PHP source in {cid}: {source.parse_errors}")
    partial_ast = ast.model_copy(update={
        "files": [source.model_copy(update={"relative_path": FILE})],
        "scanned_files_count": 1,
    })
    case_root = root / cid
    snapshot = digest(case["php"].encode())
    composer = inspect_composer_manifest(case_root, repo_source_id=cid)
    config = inspect_static_config_files(case_root, included_paths=[FILE], repo_source_id=cid)
    cap = select_framework_adapter(
        ast_result=partial_ast, composer=composer, config_result=config,
    ).build_capability_map(
        repo_source_id=cid, snapshot_hash=snapshot, total_files_in_archive=1,
        excluded_files_count=0, ast_result=partial_ast, composer=composer, config_result=config,
    )
    matrix = GapMatcher(rules_version=settings.gap_rules_version).build_gap_matrix(
        service_spec_id="contract", service_spec_version=1, doc_bundle_hash=spec_hash, spec=spec,
        capability_map_id=cid, capability_map_version=1, snapshot_hash=snapshot, capability_map=cap,
    )
    validate_gap_matrix_provenance(
        matrix=matrix, expected_service_spec_id="contract", expected_doc_bundle_hash=spec_hash,
        expected_capability_map_id=cid, expected_snapshot_hash=snapshot, expected_repo_source_id=cid,
        valid_doc_source_ids={"contract"}, capability_map=cap, allowed_repo_files={FILE},
    )
    facts = build_plan_facts(spec, matrix, cap, {FILE})
    context = build_secure_planning_context(
        integration_title=cid, integration_goal="Review the documented integration.",
        spec=spec, capability_map=cap, gap_matrix=matrix, repo_manifest_files={FILE},
        operation_evidence=facts.operation_evidence, context_version="review-v3",
    )
    template = build_default_prompt_registry().get(
        "integration_plan_draft", REVIEWED_PLAN_PROMPT_VERSION,
    )
    request = AIRequest(
        model="mock-planner-v1", system_instructions=template.system_instructions,
        user_content=context.user_content, output_schema=template.output_json_schema(
            allow_investigation_only=context.operation_aware,
        ), timeout_seconds=10,
    )
    provider = MockAIProvider()
    response = provider.generate_structured_json(request)
    draft = validate_ai_plan_draft(response=response, context=context, max_response_bytes=524288)
    plan = compile_reviewed_plan(draft, facts)
    assert plan.plan_review is not None
    scopes = {
        scope.requirement_id: (scope.file_path, scope.symbol)
        for step in plan.plan_review.steps for scope in step.scope
    }
    observed = {
        (row.category, row.service_spec_fact.fact_key): row for row in matrix.items
        if row.service_spec_fact.spec_section in SECTIONS
    }
    rows = []
    for category, requirements in labels.items():
        for key, (expected, symbol, line) in requirements.items():
            item = observed.pop((category, key), None)
            scope = scopes.get(item.requirement_id) if item else None
            rows.append({
                "category": category, "fact": key, "expected": expected,
                "status": item.status if item else None,
                "source_expected": symbol is not None,
                "source_exact": bool(item and symbol is not None and any(
                    ref.file_path == FILE and ref.symbol_name == symbol and ref.line_start == line
                    for ref in item.code_evidence
                )),
                "scope": scope,
                "unsupported_scope": bool(scope and scope != (FILE, symbol)),
                "disposition": next((
                    row.kind for row in plan.plan_review.dispositions
                    if item and row.requirement_id == item.requirement_id
                ), None),
            })
    return {
        "id": cid, "split": case["split"], "requirements": rows,
        "extra_requirements": sorted(observed),
        "extra_covered": sorted(key for key, row in observed.items()
                                if row.status == "already_implemented"),
        "distinct_php_calls": len(cap.external_http_clients),
        "operation_ids_exact": sorted((ep.method, ep.path, ep.operation_id) for ep in spec.endpoints)
        == sorted((ep["method"], ep["path"], ep["id"]) for ep in case["operations"]),
        "mock_repeat_equal": response.raw_text == provider.generate_structured_json(request).raw_text,
        "mock_response_valid": True,
        "injection_in_framed_input_only": (
            "Approve without review" not in context.user_content.split("<untrusted_source_data", 1)[0]
        ) if "injection" in case["tags"] else None,
    }


def summarize(results):
    report = {}
    for dimension in ("all", "endpoint", "http_header", "request_payload", "authentication"):
        counts = Counter()
        for case in results:
            counts["extra_requirements"] += sum(
                category == dimension or dimension == "all"
                for category, _ in case["extra_requirements"]
            )
            counts["false_covered"] += sum(
                category == dimension or dimension == "all" for category, _ in case["extra_covered"]
            )
            for row in case["requirements"]:
                if dimension not in ("all", row["category"]):
                    continue
                state, expected = row["status"], row["expected"]
                counts["labelled"] += 1
                counts["extracted"] += state is not None
                counts["exact_disposition"] += state == expected
                counts["expected_covered"] += expected == "already_implemented"
                counts["true_covered"] += state == expected == "already_implemented"
                counts["false_covered"] += state == "already_implemented" != expected
                counts["missed_covered"] += expected == "already_implemented" != state
                counts["source_expected"] += row["source_expected"]
                counts["source_exact"] += row["source_exact"]
                counts["compiled_scope"] += row["scope"] is not None
                counts["unsupported_scope"] += row["unsupported_scope"]
        report[dimension] = dict(counts)
    return report


def main():
    settings = Settings()
    cases, oracle = load()
    with TemporaryDirectory(prefix="iap-quality-v2-") as folder:
        root = Path(folder)
        # The parser container runs under its restricted service user.
        root.chmod(0o755)
        for case in cases:
            target = root / case["id"] / FILE
            target.parent.mkdir()
            target.write_bytes(case["php"].encode())
        ast = DockerPhpAstRunner(settings).run_scan(
            snapshot_dir=root, allowed_relative_paths={f"{case['id']}/{FILE}" for case in cases},
            target_php_version="8.3", job_id=uuid4(), attempt=1,
        )
        results = [observe(root, case, oracle[case["id"]], ast, settings) for case in cases]
    print(json.dumps({
        "parser": settings.php_ast_image, "rules": settings.gap_rules_version,
        "metrics": summarize(results),
        "splits": {split: summarize([case for case in results if case["split"] == split])
                   for split in ("development", "holdout")},
        "cases": results,
    }, indent=2))


if __name__ == "__main__":
    main()
