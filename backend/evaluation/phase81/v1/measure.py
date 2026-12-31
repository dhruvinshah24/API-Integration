import argparse
import json
import shutil
import subprocess
import uuid
from hashlib import sha256
from pathlib import Path

from app.core.config import Settings
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.spec.normalizer import build_service_spec_bundle

cli = argparse.ArgumentParser(description="Replay the frozen Phase 8.1 PHP corpus.")
cli.add_argument("--output", required=True, type=Path)
cli.add_argument("--record-cap", type=int, default=80)
args = cli.parse_args()
root = Path(__file__).resolve().parent


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


gold = json.loads((root / "gold.json").read_bytes())
for path, hash_ in gold["input_hashes"].items():
    assert digest((root / path).read_bytes()) == hash_
git = shutil.which("git")
if git is None:
    cli.error("Git is required to record the current checkout.")
head = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()  # noqa: S603
contract = (root / "contract.json").read_bytes()
_, parsed = extract_openapi_document(contract, source_id="contract", filename="contract.json")
spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=digest(contract))
settings = Settings(
    _env_file=None, max_ast_records_per_file=args.record_cap, repo_parse_timeout_seconds=75
)
matcher = GapMatcher(
    engine_version=settings.gap_engine_version, rules_version=settings.gap_rules_version
)
input_root = root / "inputs"
all_paths = {p.relative_to(input_root).as_posix() for p in input_root.rglob("*.php")}
ast = DockerPhpAstRunner(settings).run_scan(
    snapshot_dir=input_root,
    allowed_relative_paths=all_paths,
    target_php_version="8.3",
    job_id=uuid.uuid4(),
    attempt=1,
)
all_rows = []
for fixture in gold["cases"]:
    name, want = fixture["id"], fixture["expected"]
    prefix = name + "/"
    row_files = [
        x.model_copy(update={"relative_path": x.relative_path.removeprefix(prefix)})
        for x in ast.files
        if x.relative_path.startswith(prefix)
    ]
    croot = input_root / name
    repo = "eval-" + name
    files = {f.relative_path for f in row_files}
    reasons = [x for x in ast.truncation_reasons if prefix in x]
    partial = ast.model_copy(
        update={
            "files": row_files,
            "scanned_files_count": len(row_files),
            "truncated": bool(reasons),
            "truncation_reasons": reasons,
        }
    )
    cfg = inspect_static_config_files(croot, included_paths=sorted(files), repo_source_id=repo)
    composer = inspect_composer_manifest(croot, repo_source_id=repo)
    fprint = digest(
        json.dumps({f: digest((croot / f).read_bytes()) for f in sorted(files)}).encode()
    )
    cap = select_framework_adapter(
        ast_result=partial, composer=composer, config_result=cfg
    ).build_capability_map(
        repo_source_id=repo,
        snapshot_hash=fprint,
        total_files_in_archive=len(files),
        excluded_files_count=0,
        ast_result=partial,
        composer=composer,
        config_result=cfg,
    )
    matrix = matcher.build_gap_matrix(
        service_spec_id="contract-artifact",
        service_spec_version=1,
        doc_bundle_hash=digest(contract),
        spec=spec,
        capability_map_id="cap-" + name,
        capability_map_version=1,
        snapshot_hash=fprint,
        capability_map=cap,
    )
    validate_gap_matrix_provenance(
        matrix=matrix,
        expected_service_spec_id="contract-artifact",
        expected_doc_bundle_hash=digest(contract),
        expected_capability_map_id="cap-" + name,
        expected_snapshot_hash=fprint,
        expected_repo_source_id=repo,
        valid_doc_source_ids={"contract"},
        capability_map=cap,
        allowed_repo_files=files,
    )
    chosen = [
        c
        for c in cap.external_http_clients
        if (c.caller_symbol or "").lower() == (want.get("caller") or "").lower()
    ]
    hit = chosen[0] if len(chosen) == 1 else None
    target = next(
        x
        for x in matrix.items
        if x.service_spec_fact.spec_section == "endpoints"
        and "POST /v1/orders" in x.requirement_description
    )
    header = next(
        x
        for x in matrix.items
        if x.service_spec_fact.spec_section == "required_headers"
        and "X-Store-ID" in x.requirement_description
    )
    req = next(x for x in matrix.items if x.service_spec_fact.spec_section == "endpoints.request")
    edges = [x.model_dump(mode="json") for x in cap.relationships]
    exact_refs = [
        e
        for e in (hit.evidence if hit else [])
        if e.file_path == want["path"]
        and (e.symbol_name or "").lower() == want["caller"].lower()
        and e.line_start <= want["outbound_line"] <= e.line_end
    ]
    row = {
        "case": name,
        "expected": want,
        "actual": {
            "outbound": len(cap.external_http_clients),
            "outbound_facts": [x.model_dump(mode="json") for x in cap.external_http_clients],
            "main_method": hit.http_method if hit else None,
            "main_target": hit.target_url_or_expr if hit else None,
            "main_headers": hit.auth_header_hints if hit else [],
            "main_payload": hit.payload_fields if hit else [],
            "main_config": hit.target_config_key if hit else None,
            "main_client": hit.client_library if hit else None,
            "inbound": len(cap.routes),
            "config": [x.model_dump(mode="json") for x in cap.config_references],
            "validation": [x.model_dump(mode="json") for x in cap.validation_rules],
            "relationships": edges,
            "truncated": cap.coverage.truncated,
            "truncation_reasons": reasons,
            "endpoint_status": target.status,
            "endpoint_rule": target.matching_rule_id,
            "header_status": header.status,
            "header_rule": header.matching_rule_id,
            "payload_status": req.status,
            "payload_rule": req.matching_rule_id,
            "exact_anchor": bool(exact_refs),
            "provenance": "passed",
        },
    }
    all_rows.append(row)
    print(
        name,
        "calls",
        row["actual"]["outbound"],
        "target",
        row["actual"]["main_target"],
        "headers",
        row["actual"]["main_headers"],
        "payload",
        row["actual"]["main_payload"],
        "endpoint",
        target.status,
        "header",
        header.status,
        "truncated",
        cap.coverage.truncated,
        flush=True,
    )
with args.output.open("x", encoding="utf-8") as stream:
    json.dump(
        {
            "commit": head,
            "parser_image": settings.php_ast_image,
            "rules": settings.gap_rules_version,
            "gold_sha256": digest((root / "gold.json").read_bytes()),
            "cases": all_rows,
        },
        stream,
        indent=2,
    )
