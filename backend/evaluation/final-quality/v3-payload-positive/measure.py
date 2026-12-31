"""Score source-authored payload shapes on non-executed PHP call sites."""

import copy
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.core.config import Settings
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.spec.normalizer import build_service_spec_bundle

ROOT = Path(__file__).resolve().parent
FILE = "Case.php"


def digest(blob):
    return sha256(blob).hexdigest()


def load():
    pins = json.loads((ROOT / "manifest.json").read_bytes())
    if set(pins) != {"README.md", "cases.json", "oracle.json", "contract.json", "measure.py"}:
        raise ValueError("Unexpected frozen inventory")
    for name, expected in pins.items():
        if digest((ROOT / name).read_bytes()) != expected:
            raise ValueError(f"Frozen hash differs: {name}")
    cases, oracle, contract = [
        json.loads((ROOT / name).read_bytes())
        for name in ("cases.json", "oracle.json", "contract.json")
    ]
    if len(cases) != len(oracle) or {case["id"] for case in cases} != set(oracle):
        raise ValueError("Case identities differ")
    return cases, oracle, contract


def operation_fields(schema, prefix=""):
    """Separate required paths from optional ones, respecting optional parents."""
    required, optional = set(), set()
    for name, child in schema.get("properties", {}).items():
        path = f"{prefix}.{name}" if prefix else name
        child_required, child_optional = operation_fields(child, path)
        if name in schema.get("required", []):
            required |= {path} | child_required
            optional |= child_optional
        else:
            optional |= {path} | child_required | child_optional
    return required, optional


def matches(labels, observed):
    return {"tp": len(labels & observed), "fp": len(observed - labels), "fn": len(labels - observed)}


def field_inventory(rows):
    return {
        (tuple(row[:4]), path, line)
        for row in rows for path, lines in row[4].items() for line in lines
    }


def observe(root, case, oracle, contract, ast, settings):
    cid = case["id"]
    document = copy.deepcopy(contract["document"])
    if cid in contract["overrides"]:
        operation = document["paths"]["/orders"]["post"]
        operation["requestBody"]["content"]["application/json"]["schema"] = contract["overrides"][cid]
    raw = json.dumps(document).encode()
    contract_hash = digest(raw)
    _, parsed = extract_openapi_document(raw, source_id="contract", filename="orders.json")
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=contract_hash)
    (endpoint,) = spec.endpoints
    required, optional = operation_fields(
        endpoint.request_body.schemas_by_content_type["application/json"],
    )
    (source,) = [record for record in ast.files if record.relative_path == f"{cid}/{FILE}"]
    if source.parse_errors:
        raise ValueError(f"{cid} PHP is invalid: {source.parse_errors}")
    partial_ast = ast.model_copy(update={
        "files": [source.model_copy(update={"relative_path": FILE})], "scanned_files_count": 1,
    })
    case_root = root / cid
    snapshot = digest((case_root / FILE).read_bytes())
    composer = inspect_composer_manifest(case_root, repo_source_id=cid)
    config = inspect_static_config_files(case_root, included_paths=[FILE], repo_source_id=cid)
    capability = select_framework_adapter(
        ast_result=partial_ast, composer=composer, config_result=config,
    ).build_capability_map(
        repo_source_id=cid, snapshot_hash=snapshot, total_files_in_archive=1,
        excluded_files_count=0, ast_result=partial_ast, composer=composer, config_result=config,
    )
    matrix = GapMatcher(rules_version=settings.gap_rules_version).build_gap_matrix(
        service_spec_id="contract", service_spec_version=1, doc_bundle_hash=contract_hash, spec=spec,
        capability_map_id=cid, capability_map_version=1, snapshot_hash=snapshot,
        capability_map=capability,
    )
    validate_gap_matrix_provenance(
        matrix=matrix, expected_service_spec_id="contract", expected_doc_bundle_hash=contract_hash,
        expected_capability_map_id=cid, expected_snapshot_hash=snapshot, expected_repo_source_id=cid,
        valid_doc_source_ids={"contract"}, capability_map=capability, allowed_repo_files={FILE},
    )
    (item,) = [item for item in matrix.items if item.category == "request_payload"]
    facts = build_plan_facts(spec, matrix, capability, {FILE})
    evidence = facts.operation_evidence[item.requirement_id]
    calls = []
    for call in capability.external_http_clients:
        (source,) = call.evidence[:1]
        flow = call.outbound_flow
        if source.file_path != FILE:
            raise ValueError(f"Unexpected PHP file {source.file_path}")
        fields = {
            path: sorted({anchor.line_start for anchor in anchors})
            for path, anchors in (flow.payload_sources if flow else {}).items()
        }
        calls.append({
            "key": (source.line_end, source.symbol_name, call.http_method, call.target_url_or_expr),
            "id": call.call_site_id, "receiver": call.receiver_identity, "fields": fields,
            "expressions_at_anchors": {
                path: [case["php"][line - 1].strip() for line in lines]
                for path, lines in fields.items()
            },
            "invocations": [ref.line_start for ref in call.invocation_evidence],
            "guards": [
                (guard.path, guard.rule, ref.line_start)
                for guard in (flow.payload_guards if flow else []) for ref in guard.anchors
            ],
        })
    expected = oracle["calls"]
    observed = [(*row["key"], row["fields"]) for row in calls]
    eligible = [call for call in evidence.calls if call.mapping == "verified"]
    mapped = {path for call in eligible for path in call.payload_paths}
    return {
        "id": cid, "split": case["split"], "operation": evidence.operation,
        "operation_id_exact": (
            evidence.operation_id == "createOrder" and evidence.operation == "POST /orders"
        ),
        "requirement_id": item.requirement_id, "doc_pointer": item.doc_evidence[0].schema_path,
        "expected_status": oracle["status"], "status": item.status, "rule": item.matching_rule_id,
        "uncertainty": item.uncertainty_notes, "required": sorted(required), "optional": sorted(optional),
        "eligible_call_lines": sorted(call.call_source.line_end for call in eligible),
        "eligible_call_lines_exact": sorted(call.call_source.line_end for call in eligible)
        == oracle["eligible"],
        "invocations_exact": sorted({line for call in calls for line in call["invocations"]})
        == sorted(oracle.get("invocations", [])),
        "guards_exact": sorted({guard for call in calls for guard in call["guards"]})
        == sorted(tuple(guard) for guard in oracle.get("guards", [])),
        "calls": calls, "mapped": sorted(mapped), "expected_mapped": oracle["mapped"],
        "call_match": matches({tuple(row[:4]) for row in expected}, {row[:4] for row in observed}),
        "parser_field_attribution": matches(
            {(call, path) for call, path, _ in field_inventory(expected)},
            {(call, path) for call, path, _ in field_inventory(observed)},
        ),
        "parser_source_anchors": matches(field_inventory(expected), field_inventory(observed)),
        "operation_field_attribution": matches(set(oracle["mapped"]), mapped),
        "false_full_validation": item.status == "already_implemented",
    }


def summary(rows):
    dimensions = (
        "call_match", "parser_field_attribution", "parser_source_anchors", "operation_field_attribution",
    )
    scores = {
        dimension: {key: sum(row[dimension][key] for row in rows) for key in ("tp", "fp", "fn")}
        for dimension in dimensions
    }
    return {
        **scores, "cases": len(rows),
        "classification_agreement": sum(row["status"] == row["expected_status"] for row in rows),
        "positive_cases": sum(bool(row["expected_mapped"]) for row in rows),
        "exact_positive_mappings": sum(
            bool(row["expected_mapped"]) and row["mapped"] == sorted(row["expected_mapped"])
            for row in rows
        ),
        "negative_cases": sum(not row["expected_mapped"] for row in rows),
        "negative_cases_with_attribution": sum(
            not row["expected_mapped"] and bool(row["mapped"]) for row in rows
        ),
        "false_full_validation": sum(row["false_full_validation"] for row in rows),
        "operation_ids_exact": sum(row["operation_id_exact"] for row in rows),
        "eligible_call_lines_exact": sum(row["eligible_call_lines_exact"] for row in rows),
    }


def main():
    settings = Settings()
    cases, oracle, contract = load()
    with TemporaryDirectory(prefix="iap-payload-positive-") as folder:
        root = Path(folder)
        root.chmod(0o755)
        for case in cases:
            target = root / case["id"] / FILE
            target.parent.mkdir()
            target.write_bytes(("\n".join(case["php"]) + "\n").encode())
        ast = DockerPhpAstRunner(settings).run_scan(
            snapshot_dir=root, allowed_relative_paths={f"{case['id']}/{FILE}" for case in cases},
            target_php_version="8.3", job_id=uuid4(), attempt=1,
        )
        if ast.truncated or len(ast.files) != len(cases):
            raise ValueError("The parser did not return the complete corpus.")
        rows = [observe(root, case, oracle[case["id"]], contract, ast, settings) for case in cases]
    print(json.dumps({
        "parser": settings.php_ast_image, "matcher": settings.gap_rules_version,
        "metrics": summary(rows),
        "splits": {key: summary([row for row in rows if row["split"] == key])
                   for key in ("development", "holdout")},
        "cases": rows,
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
