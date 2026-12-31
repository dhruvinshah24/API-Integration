"""Replay source-authored operation labels against the real PHP parser and GapMatrix."""
import argparse
import json
import shutil
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from app.core.config import Settings
from app.schemas.capability_map import AstMethodCall, AstStaticCall, CapabilityMap, PhpParsedFileAst
from app.schemas.planning import GapMatrix
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import (
    build_capability_index,
    validate_gap_matrix_provenance,
)
from app.services.spec.normalizer import build_service_spec_bundle

ROOT = Path(__file__).resolve().parent
VERSION = "phase82-operation-replay-v1"
SECTIONS = {
    "endpoint": "endpoints",
    "header": "required_headers",
    "payload": "endpoints.request",
}


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def verified_corpus() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = json.loads((ROOT / "manifest.json").read_bytes())
    gold = json.loads((ROOT / "gold.json").read_bytes())
    expected_paths = {case["source"] for case in gold["cases"]}
    actual_paths = {path.relative_to(ROOT).as_posix() for path in (ROOT / "inputs").rglob("*.php")}
    if (
        manifest["evaluator_version"] != VERSION
        or len(expected_paths) != manifest["fixture_count"]
        or actual_paths != expected_paths
        or set(manifest["input_sha256"]) != expected_paths
    ):
        raise ValueError("Frozen fixture inventory does not match.")
    hashes = {
        **manifest["input_sha256"],
        "contract.json": manifest["contract_sha256"],
        "gold.json": manifest["expected_sha256"],
        "measure.py": manifest["evaluator_sha256"],
    }
    for path, expected in hashes.items():
        if digest((ROOT / path).read_bytes()) != expected:
            raise ValueError(f"Frozen hash mismatch for {path}")
    return manifest, gold


def receiver_identity(call: AstMethodCall | AstStaticCall | None) -> str | None:
    if call is None:
        return None
    if isinstance(call, AstMethodCall):
        receiver = (call.receiver_root_class or call.local_receiver_class or "").lower()
        if receiver == "illuminate\\http\\client\\factory":
            return "factory_property"
        if receiver == "guzzlehttp\\client":
            return "guzzle"
    if call.outbound:
        return "facade"
    return None


def dimension_diff(expected: set[Any], observed: set[Any], counts: Counter[str], name: str) -> None:
    counts[f"{name}_expected"] += len(expected)
    counts[f"{name}_correct"] += len(expected & observed)
    counts[f"{name}_missing"] += len(expected - observed)
    counts[f"{name}_extra"] += len(observed - expected)


def score_case(case: dict[str, Any], capability: CapabilityMap, source: PhpParsedFileAst, matrix: GapMatrix, counts: Counter[str]) -> dict[str, Any]:
    expected = case["expected"]
    by_line = {call["line"]: call for call in expected["calls"]}
    resolved: set[int] = set()
    ast_calls: list[AstMethodCall | AstStaticCall] = [*source.static_calls, *source.method_calls]
    rows = []
    actual_by_id = {}
    cap_ids = build_capability_index(capability).http_client_ids
    for cap_id, client in zip(cap_ids, capability.external_http_clients, strict=True):
        ref = next(iter(client.evidence), None)
        anchor = ref.line_end if ref else None
        label = by_line.get(anchor)
        ast_call = next(
            (
                call
                for call in ast_calls
                if ref
                and call.line_start == ref.line_start
                and call.line_end == ref.line_end
                and call.symbol_name == ref.symbol_name
                and call.method_name.upper() == client.http_method
            ),
            None,
        )
        flow = client.outbound_flow
        actual: dict[str, Any] = {
            "id": cap_id,
            "target": client.target_url_or_expr,
            "method": client.http_method,
            "library": client.client_library,
            "receiver": receiver_identity(ast_call),
            "origin": flow.origin_certainty if flow else None,
            "reachability": client.callable_reachability,
            "headers": sorted(h.lower() for h in client.auth_header_hints),
            "payload": sorted(
                set(client.payload_fields) | set(flow.payload_sources if flow else ())
            ),
            "guards": [
                [guard.path, guard.rule, source.line_start]
                for guard in (flow.payload_guards if flow else [])
                for source in guard.anchors
            ],
            "alternatives": sorted(item.value for item in flow.alternatives) if flow else [],
            "evidence": ref.model_dump(mode="json") if ref else None,
        }
        rows.append(actual)
        actual_by_id[cap_id] = label
        if label is None or anchor in resolved:
            counts["extra_outbound_claims"] += 1
            dimension_diff(set(), set(actual["headers"]), counts, "header")
            dimension_diff(set(), set(actual["payload"]), counts, "payload")
            dimension_diff(set(), {tuple(guard) for guard in actual["guards"]}, counts, "guard")
            continue
        assert anchor is not None
        resolved.add(anchor)
        counts["recovered_call_sites"] += 1
        counts["wrong_receiver"] += (
            actual["receiver"] != label["receiver"] or actual["library"] != label["transport"]
        )
        counts["wrong_method"] += actual["method"] != label["method"]
        target = actual["target"]
        if label["target"]:
            before = urlsplit(label["target"])
            after = urlsplit(target or "")
            counts["wrong_host"] += (before.scheme, before.netloc) != (after.scheme, after.netloc)
            counts["wrong_path"] += before.path != after.path
        if label["origin"] == "ambiguous":
            counts["ambiguous_origin_sites"] += 1
            counts["wrong_origin_alternatives"] += actual["alternatives"] != sorted(
                label["alternatives"]
            )
        counts["accurate_source_locations"] += bool(
            ref
            and ref.file_path == "Case.php"
            and ref.symbol_name == label["symbol"]
            and ref.line_start <= label["line"] == ref.line_end
        )
        dimension_diff(set(label["headers"]), set(actual["headers"]), counts, "header")
        dimension_diff(set(label["payload"]), set(actual["payload"]), counts, "payload")
        dimension_diff(
            {(guard["path"], guard["rule"], guard["line"]) for guard in label["guards"]},
            {tuple(guard) for guard in actual["guards"]},
            counts,
            "guard",
        )
    for line in by_line.keys() - resolved:
        label = by_line[line]
        dimension_diff(set(label["headers"]), set(), counts, "header")
        dimension_diff(set(label["payload"]), set(), counts, "payload")
        dimension_diff(
            {(guard["path"], guard["rule"], guard["line"]) for guard in label["guards"]},
            set(),
            counts,
            "guard",
        )
    counts["expected_call_sites"] += len(by_line)
    counts["missed_call_sites"] += len(by_line) - len(resolved)
    # Only grounded direct edges can be used as proof of reachability.
    verified_edges = {
        (edge.source_symbol, edge.target_symbol, evidence.line_end)
        for edge in capability.relationships
        if edge.relation == "calls" and edge.confidence == "documented"
        for evidence in edge.evidence
        if evidence.file_path == "Case.php"
    }
    dimension_diff(
        {(edge["source"], edge["target"], edge["line"]) for edge in expected["edges"]},
        verified_edges,
        counts,
        "helper_edge",
    )
    actual_inbound = {f"{route.method} {route.path}" for route in capability.routes}
    dimension_diff(set(expected["inbound"]), actual_inbound, counts, "inbound")

    statuses = {}
    false_covered = []
    wrong_association = []
    unsupported_header_links = []
    for key, section in SECTIONS.items():
        item = next(row for row in matrix.items if row.service_spec_fact.spec_section == section)
        statuses[key] = item.status
        wanted = expected["disposition"][key]
        counts[f"{key}_evaluated"] += 1
        counts[f"{key}_exact"] += item.status == wanted
        counts[f"{key}_expected_covered"] += wanted == "already_implemented"
        counts[f"{key}_correctly_covered"] += wanted == item.status == "already_implemented"
        counts[f"{key}_missed_coverage"] += (
            wanted == "already_implemented" and item.status != "already_implemented"
        )
        if item.status == "already_implemented" and wanted != "already_implemented":
            counts[f"{key}_false_covered"] += 1
            false_covered.append(key)
        if item.status not in {"already_implemented", "partially_implemented"}:
            continue
        for reference in item.matched_capabilities:
            if reference.capability_id not in actual_by_id:
                continue
            label = actual_by_id[reference.capability_id]
            if (
                key == "header"
                and "outbound_header_hint_match" in reference.match_signals
                and (label is None or "x-store-id" not in label["headers"])
            ):
                unsupported_header_links.append(reference.capability_id)
            if (
                label is None
                or label["reach"] != "verified"
                or (label["method"], label["target"])
                != ("POST", "https://orders.example.test/v2/orders")
            ):
                wrong_association.append([key, reference.capability_id])
    counts["nonqualifying_associations"] += len(wrong_association)
    counts["cases_with_nonqualifying_associations"] += bool(wrong_association)
    counts["header_links_without_that_header"] += len(unsupported_header_links)
    if expected["analysis"] == "unsupported_or_ambiguous":
        counts["ambiguous_or_unsupported_cases"] += 1
        counts["ambiguous_or_unsupported_endpoint_promoted"] += (
            expected["disposition"]["endpoint"] != "already_implemented"
            and statuses["endpoint"] == "already_implemented"
        )
    if expected["analysis"] == "budget_limited":
        counts["budget_cases"] += 1
        counts["budget_cases_flagged"] += capability.coverage.truncated
    return {
        "case": case["case"],
        "group": case["group"],
        "calls": rows,
        "helper_edges": sorted(verified_edges),
        "inbound": sorted(actual_inbound),
        "statuses": statuses,
        "expected_statuses": expected["disposition"],
        "false_covered": false_covered,
        "nonqualifying_associations": wrong_association,
        "header_links_without_that_header": unsupported_header_links,
        "coverage": capability.coverage.model_dump(mode="json"),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True, help="New JSON report path")
    cli.add_argument("--image", help="Override parser image for an explicit comparison")
    args = cli.parse_args()
    manifest, gold = verified_corpus()
    if args.output.exists():
        cli.error("The report path already exists.")
    settings = Settings(
        _env_file=None, max_ast_records_per_file=2000, repo_parse_timeout_seconds=75
    )
    if args.image:
        settings = settings.model_copy(update={"php_ast_image": args.image})
    git = shutil.which("git")
    if git is None:
        cli.error("Git is required to record the checkout.")
    head = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()  # noqa: S603
    contract_hash = manifest["contract_sha256"]
    _, parsed = extract_openapi_document(
        (ROOT / "contract.json").read_bytes(),
        source_id="contract",
        filename="contract.json",
    )
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=contract_hash)
    matcher = GapMatcher(
        engine_version=settings.gap_engine_version,
        rules_version=settings.gap_rules_version,
    )
    inputs = ROOT / "inputs"
    paths = {Path(p).relative_to("inputs").as_posix() for p in manifest["input_sha256"]}
    ast = DockerPhpAstRunner(settings).run_scan(
        snapshot_dir=inputs,
        allowed_relative_paths=paths,
        target_php_version="8.3",
        job_id=uuid4(),
        attempt=1,
    )
    if {file.relative_path for file in ast.files} != paths:
        raise ValueError("The parser did not return every frozen fixture.")
    sources = {file.relative_path: file for file in ast.files}
    counts: Counter[str] = Counter()
    rows = []
    for case in gold["cases"]:
        case_id = case["case"]
        path = f"{case_id}/Case.php"
        source = sources[path].model_copy(update={"relative_path": "Case.php"})
        if source.parse_errors:
            raise ValueError(f"Invalid PHP fixture {case_id}: {source.parse_errors}")
        limits = [reason for reason in ast.truncation_reasons if path in reason]
        partial = ast.model_copy(
            update={
                "files": [source],
                "scanned_files_count": 1,
                "truncated": bool(limits),
                "truncation_reasons": limits,
            }
        )
        case_root = inputs / case_id
        snapshot = manifest["input_sha256"][case["source"]]
        composer = inspect_composer_manifest(case_root, repo_source_id=case_id)
        config = inspect_static_config_files(
            case_root,
            included_paths=["Case.php"],
            repo_source_id=case_id,
        )
        capability = select_framework_adapter(
            ast_result=partial,
            composer=composer,
            config_result=config,
        ).build_capability_map(
            repo_source_id=case_id,
            snapshot_hash=snapshot,
            total_files_in_archive=1,
            excluded_files_count=0,
            ast_result=partial,
            composer=composer,
            config_result=config,
        )
        matrix = matcher.build_gap_matrix(
            service_spec_id="contract",
            service_spec_version=1,
            doc_bundle_hash=contract_hash,
            spec=spec,
            capability_map_id=case_id,
            capability_map_version=1,
            snapshot_hash=snapshot,
            capability_map=capability,
        )
        validate_gap_matrix_provenance(
            matrix=matrix,
            expected_service_spec_id="contract",
            expected_doc_bundle_hash=contract_hash,
            expected_capability_map_id=case_id,
            expected_snapshot_hash=snapshot,
            expected_repo_source_id=case_id,
            valid_doc_source_ids={"contract"},
            capability_map=capability,
            allowed_repo_files={"Case.php"},
        )
        counts["provenance_passed"] += 1
        rows.append(score_case(case, capability, source, matrix, counts))
    report = {
        "version": VERSION,
        "checkout": head,
        "parser_image": settings.php_ast_image,
        "matcher_rules": settings.gap_rules_version,
        "expected_sha256": manifest["expected_sha256"],
        "fixture_count": len(rows),
        "metrics": dict(sorted(counts.items())),
        "cases": rows,
    }
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
