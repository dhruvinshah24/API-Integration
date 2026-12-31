"""Regression from the Payments case, including its original archive wrapper."""

import hashlib
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.schemas.capability_map import CapabilityMap
from app.schemas.planning import GapMatrix
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.repository.zip_security import inspect_repo_zip_bytes
from app.services.spec.normalizer import build_service_spec_bundle


@pytest.mark.integration
def test_payments_archive_to_gap_matrix(tmp_path: Path) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "payments"
    archive = (fixtures / "sample-php-app.zip").read_bytes()
    yaml = (fixtures / "payments-api.yaml").read_bytes()
    snap_hash = hashlib.sha256(archive).hexdigest()
    doc_hash = hashlib.sha256(yaml).hexdigest()
    source_id = str(uuid.uuid4())
    settings = Settings()
    snapshot = tmp_path / "source"
    manifest = inspect_repo_zip_bytes(
        archive,
        extract_dir=snapshot,
        max_archive_bytes=settings.max_repo_upload_bytes,
        max_archive_entries=settings.max_repo_archive_entries,
        max_extracted_files=settings.max_repo_extracted_files,
        max_single_file_bytes=settings.max_repo_single_file_bytes,
        max_total_uncompressed_bytes=settings.max_repo_total_uncompressed_bytes,
        max_dir_depth=settings.max_repo_dir_depth,
    )
    paths = {f.relative_path for f in manifest.included_files}
    assert any(p.endswith("/PaymentClient.php") for p in paths)
    composer = inspect_composer_manifest(snapshot, repo_source_id=source_id)
    ast = DockerPhpAstRunner(settings).run_scan(
        snapshot_dir=snapshot,
        allowed_relative_paths=paths,
        target_php_version=composer.parser_target_version,
        job_id=uuid.uuid4(),
        attempt=1,
    )
    cap = select_framework_adapter(ast_result=ast, composer=composer).build_capability_map(
        repo_source_id=source_id,
        snapshot_hash=snap_hash,
        total_files_in_archive=manifest.total_archive_entries,
        excluded_files_count=len(manifest.excluded_files),
        ast_result=ast,
        composer=composer,
    )
    assert cap.framework_detection.primary_framework == "generic_php"
    (client,) = cap.external_http_clients
    assert client.http_method == "POST" and client.bearer_token
    assert client.is_dynamic_target and (client.target_url_or_expr or "").endswith("/payments")
    assert client.payload_fields == ["amount", "currency"]
    assert client.payload_evidence[0].file_path.endswith("PaymentController.php")
    assert client.json_response_evidence[0].line_start == 13
    _, parsed = extract_openapi_document(yaml, source_id=source_id, filename="payments-api.yaml")
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=doc_hash)

    def compare() -> GapMatrix:
        return GapMatcher().build_gap_matrix(
            service_spec_id=source_id,
            service_spec_version=1,
            capability_map_id=source_id,
            capability_map_version=1,
            snapshot_hash=snap_hash,
            capability_map=CapabilityMap.model_validate_json(cap.model_dump_json()),
            spec=spec,
            doc_bundle_hash=doc_hash,
        )

    matrix = compare()
    rows = {item.service_spec_fact.fact_key: item for item in matrix.items}
    assert rows["POST /payments"].status == "partially_implemented"
    assert rows["GET /payments"].status == rows["GET /payments/{payment_id}"].status == "missing"
    base = rows["https://api.acme.test/v1"]
    assert base.status == "partially_implemented"
    assert base.matching_rule_id == "RULE-CFG-KEY-ONLY"
    assert any(ref.symbol_or_path == "services.acme.url" for ref in base.matched_capabilities)
    assert rows["POST /payments auth"].status == "already_implemented"
    assert rows["POST /payments request"].service_spec_fact.details_json["all_fields"] == [
        "amount",
        "currency",
    ]
    header = rows["POST /payments Idempotency-Key"]
    assert header.status == "missing" and header.category == "http_header"
    assert header.doc_evidence[0].schema_path == "paths./payments.post.parameters[0]"
    assert rows["POST /payments responses"].status == "partially_implemented"
    assert matrix.items == compare().items
    print(matrix.summary.model_dump(), [(key, item.status) for key, item in rows.items()])
