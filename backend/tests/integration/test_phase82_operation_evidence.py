"""Replay the immutable operation controls and inspect adjudicated evidence directly."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.schemas.planning import GapMatrix
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.spec.normalizer import build_service_spec_bundle
from evaluation.phase82.v1.measure import ROOT as FROZEN_CORPUS
from evaluation.phase82.v1.measure import main
from tests.fixtures_typed import required


@pytest.fixture(scope="module")
def replay(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]]:
    reports = defaultdict(list)
    build = GapMatcher.build_gap_matrix
    output = tmp_path_factory.mktemp("phase82") / "report.json"

    def capture(self: GapMatcher, **kwargs: Any) -> GapMatrix:
        matrix = build(self, **kwargs)
        reports[kwargs["capability_map_id"]].append((kwargs["capability_map"], matrix))
        return matrix

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["measure", "--output", str(output)])
        patch.setattr(GapMatcher, "build_gap_matrix", capture)
        main()
    return json.loads(output.read_bytes()), reports


def test_frozen_operation_evidence_gates(
    replay: tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]],
) -> None:
    report, _ = replay
    metrics = report["metrics"]
    assert report["fixture_count"] == metrics["provenance_passed"] == 44
    for metric in (
        "endpoint_false_covered", "header_false_covered", "payload_false_covered",
        "ambiguous_or_unsupported_endpoint_promoted", "nonqualifying_associations",
        "extra_outbound_claims", "header_links_without_that_header",
        "guard_extra", "payload_extra", "endpoint_missed_coverage", "header_missed_coverage",
    ):
        assert metrics.get(metric, 0) == 0, metric
    assert metrics["budget_cases_flagged"] == 1


@pytest.mark.parametrize(
    "case",
    [
        "12-public-no-verified-caller",
        "17-two-local-helpers",
        "22-operation-in-one-branch",
    ],
)
def test_unverified_call_path_keeps_call_and_header_unresolved(
    replay: tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]], case: str
) -> None:
    _, reports = replay
    [(cap, matrix)] = reports[case]
    [call] = cap.external_http_clients
    assert call.call_site_id and call.callable_reachability
    endpoint = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "endpoints"
    )
    header = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "required_headers"
    )
    assert endpoint.status == header.status == "requires_investigation"
    [operation] = endpoint.outbound_operations
    assert operation.call_site_id == call.call_site_id
    assert operation.mapping == "unresolved"
    assert operation.call_source.symbol_name == call.caller_symbol
    assert not header.outbound_operations
    assert "private" not in endpoint.recommended_next_action
    assert endpoint.matching_rule_id == "RULE-EP-CALL-PATH-UNVERIFIED"
    assert endpoint.matched_capabilities[0].match_signals == ["outbound_call_path_unverified"]


def test_guzzle_verb_and_local_wrapper_adjudications(
    replay: tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]],
) -> None:
    _, reports = replay
    [(local, _)] = reports["04-local-wrapper"]
    assert not local.external_http_clients
    assert any(
        edge.relation == "calls" and edge.target_symbol.endswith(r"\Wrapper::post")
        for edge in local.relationships
    )
    [(guzzle, matrix)] = reports["05-guzzle-transport"]
    [call] = guzzle.external_http_clients
    assert (call.receiver_identity, call.php_method, call.http_method) == (
        r"GuzzleHttp\Client", "request", "POST"
    )
    endpoint = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "endpoints"
    )
    payload = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "endpoints.request"
    )
    [operation] = endpoint.outbound_operations
    assert endpoint.status == "already_implemented"
    assert payload.status == "partially_implemented"
    assert operation.mapping == "verified"
    assert operation.behavioral_verification == "unverified"
    assert operation.payload_paths == ["item", "item.quantity", "item.sku"]
    assert not operation.validation_guards
    legacy = matrix.model_dump(mode="json")
    for item in legacy["items"]:
        del item["outbound_operations"]
    loaded = type(matrix).model_validate(legacy)
    assert all(not item.outbound_operations for item in loaded.items)


@pytest.mark.parametrize(
    ("first", "second", "same_origin"),
    [
        pytest.param("orders", "other", False, id="documented-host-first"),
        pytest.param("other", "orders", False, id="documented-host-second"),
        pytest.param("orders", "orders", True, id="same-host-on-both-branches"),
    ],
)
def test_guzzle_branch_merge_resolves_only_a_shared_base_uri(
    tmp_path: Path, first: str, second: str, same_origin: bool
) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    source = tmp_path / "Checkout.php"
    source.write_text(
        "<?php\nuse GuzzleHttp\\Client;\n"
        "final class Checkout {\n"
        "    public function send(bool $branch) {\n"
        "        if ($branch) {\n"
        f"            $client = new Client(['base_uri' => 'https://{first}.example.test']);\n"
        "        } else {\n"
        f"            $client = new Client(['base_uri' => 'https://{second}.example.test']);\n"
        "        }\n"
        "        return $client->request('POST', '/v2/orders', [\n"
        "            'headers' => ['X-Store-ID' => 'demo'],\n"
        "            'json' => ['item' => ['sku' => 'sku-1', 'quantity' => 2]],\n"
        "        ]);\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=None)
    ast = DockerPhpAstRunner(settings).run_scan(
        snapshot_dir=tmp_path, allowed_relative_paths={source.name}, target_php_version="8.3",
        job_id=uuid4(), attempt=1,
    )
    composer = inspect_composer_manifest(tmp_path, repo_source_id="branch-merge")
    adapter = select_framework_adapter(ast_result=ast, composer=composer, config_result=None)
    cap = adapter.build_capability_map(
        repo_source_id="branch-merge", snapshot_hash=sha256(source.read_bytes()).hexdigest(),
        total_files_in_archive=1, excluded_files_count=0,
        ast_result=ast, composer=composer, config_result=None,
    )
    contract = (FROZEN_CORPUS / "contract.json").read_bytes()
    contract_hash = sha256(contract).hexdigest()
    _, parsed = extract_openapi_document(contract, source_id="contract", filename="contract.json")
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=contract_hash)
    matrix = GapMatcher(
        engine_version=settings.gap_engine_version, rules_version=settings.gap_rules_version,
    ).build_gap_matrix(
        service_spec_id="contract", service_spec_version=1, doc_bundle_hash=contract_hash,
        spec=spec, capability_map_id="branch-merge", capability_map_version=1,
        snapshot_hash=cap.snapshot_hash, capability_map=cap,
    )
    [call] = cap.external_http_clients
    assert call.client_library == "guzzle" and call.http_method == "POST"
    assert call.outbound_flow is not None
    statuses = {row.service_spec_fact.spec_section: row.status for row in matrix.items}
    if same_origin:
        assert call.outbound_flow.origin_certainty == "definite"
        assert call.target_url_or_expr == "https://orders.example.test/v2/orders"
        assert statuses["endpoints"] == statuses["required_headers"] == "already_implemented"
    else:
        assert call.outbound_flow.origin_certainty != "definite"
        assert call.outbound_flow.target is None
        assert all("example.test" not in item.value for item in call.outbound_flow.alternatives)
        assert statuses["endpoints"] == statuses["required_headers"] == "requires_investigation"
        assert statuses["endpoints.request"] == "requires_investigation"


def test_payload_and_guard_stay_with_exact_request(
    replay: tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]],
) -> None:
    _, reports = replay
    [(cap, matrix)] = reports["33-payload-on-wrong-method"]
    calls = {call.http_method: call for call in cap.external_http_clients}
    assert calls["POST"].call_site_id != calls["PUT"].call_site_id
    assert calls["PUT"].payload_fields == ["item"]
    assert calls["POST"].payload_fields == []
    payload = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "endpoints.request"
    )
    assert payload.status == "requires_investigation"
    [operation] = payload.outbound_operations
    assert operation.call_site_id == calls["POST"].call_site_id
    assert operation.payload_paths == []
    [(cap, matrix)] = reports["35-guard-on-other-request"]
    assert any(
        call.outbound_flow and call.outbound_flow.payload_guards
        for call in cap.external_http_clients
    )
    payload = next(
        row for row in matrix.items if row.service_spec_fact.spec_section == "endpoints.request"
    )
    [operation] = payload.outbound_operations
    assert operation.target and operation.target.endswith("/v2/orders")
    assert operation.validation_guards == []


def test_helper_path_contains_exact_caller_witnesses(
    replay: tuple[dict[str, Any], dict[str, list[tuple[CapabilityMap, GapMatrix]]]],
) -> None:
    _, reports = replay
    [(cap, _)] = reports["11-helper-chain"]
    [call] = cap.external_http_clients
    assert [required(ref.symbol_name).rsplit("::", 1)[-1] for ref in call.invocation_evidence] == [
        "run", "forward",
    ]
    assert all(ref.file_path == "Case.php" for ref in call.invocation_evidence)


def test_same_line_ids_are_stable_and_unverified_curl_is_not_an_operation(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    source = tmp_path / "SameLine.php"
    source.write_text(
        "<?php\nuse Illuminate\\Support\\Facades\\Http;\n"
        "function send() { Http::post('https://example.test/one'); "
        "Http::post('https://example.test/two'); }\n"
        "function setup() { $a = curl_init('https://example.test/one'); "
        "$b = curl_init('https://example.test/two'); "
        "curl_setopt($a, CURLOPT_CUSTOMREQUEST, 'POST'); curl_exec($b); }\n",
        encoding="utf-8",
    )
    runner = DockerPhpAstRunner(Settings(_env_file=None))
    composer = inspect_composer_manifest(tmp_path, repo_source_id="fixture")
    identities = []
    for _ in range(2):
        ast = runner.run_scan(
            snapshot_dir=Path(tmp_path), allowed_relative_paths={source.name},
            target_php_version="8.3", job_id=uuid4(), attempt=1,
        )
        adapter = select_framework_adapter(ast_result=ast, composer=composer, config_result=None)
        cap = adapter.build_capability_map(
            repo_source_id="fixture", snapshot_hash="a" * 64, total_files_in_archive=1,
            excluded_files_count=0, ast_result=ast, composer=composer, config_result=None,
        )
        ids = [call.call_site_id for call in cap.external_http_clients]
        assert len(ids) == len(set(ids)) == 2
        assert all(ids)
        assert all(call.client_library == "laravel_http" for call in cap.external_http_clients)
        assert any(
            "cURL handle identity" in row.reason
            for row in cap.coverage.unresolved_dynamic_constructs
        )
        identities.append(ids)
    assert identities[0] == identities[1]
    legacy = cap.model_dump(mode="json")
    for call in legacy["external_http_clients"]:
        for key in ("call_site_id", "receiver_identity", "php_method", "invocation_evidence"):
            del call[key]
    loaded = type(cap).model_validate(legacy)
    assert all(call.call_site_id is None for call in loaded.external_http_clients)


def test_typed_response_tracking_crosses_bookkeeping_but_stops_at_alias() -> None:
    source = (
        "<?php\nnamespace Fixture;\n"
        "class Client {}\nclass Controller {\n"
        "public function ship(Client $client) {\n"
        "$response = $client->send();\n"
        "[$outbound] = capture()->sole();\n"
        "$preview = ['status'=>$response->status(), 'data'=>$response->json()];\n"
        "$redirect = redirect()->with('preview', $preview);\n"
        "if ($response->status() !== 201) { return $redirect; }\n"
        "}\npublic function aliased(Client $client) {\n"
        "$response = $client->send();\n"
        "$alias = &$response;\n"
        "$alias = otherResponse();\n"
        "if ($response->status() !== 202) { return null; }\n"
        "}\n}\n"
    )
    # Keep this parser-only fixture independent of Docker Desktop host-folder sharing.
    docker = shutil.which("docker")
    assert docker is not None
    fixture_mount = "/tmp:rw,noexec,nosuid,mode=1777,size=16m"  # noqa: S108 - container tmpfs
    result = subprocess.run(  # noqa: S603 - fixed Docker arguments and test PHP on stdin
        [
            docker, "run", "--rm", "-i", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges:true", "--memory=256m",
            "--tmpfs", fixture_mount, "--entrypoint", "sh",
            Settings(_env_file=None).php_ast_image, "-ec",
            "mkdir /tmp/repo; cat > /tmp/repo/Shipment.php; "
            "exec php -d open_basedir=/tmp:/app /app/bin/parse_repo.php "
            "--repo=/tmp/repo --target-php=8.3",
        ],
        input=source.encode(), capture_output=True, timeout=45, check=True,
    )
    ast = PhpAstScannerResult.model_validate_json(result.stdout)
    (check,) = [call.upstream_status_check for call in ast.files[0].method_calls
                if call.upstream_status_check is not None]
    # The parameter resolves in the controller's namespace. Never attach
    # this check to a global class with the same short name.
    assert check.target_symbol == r"Fixture\Client::send"
    assert check.status_code == 201
