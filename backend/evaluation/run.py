"""Run the frozen Phase 6.1 dataset entirely in process."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.schemas.capability_map import CapabilityMap
from app.services.ai.base import AIProviderError, AIRequest
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import build_default_prompt_registry
from app.services.ai.validator import validate_ai_plan_draft
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.spec.normalizer import build_service_spec_bundle, compute_doc_bundle_hash

ROOT = Path(__file__).resolve().parents[2]
REPLAY_TIME = datetime(2000, 1, 1, tzinfo=UTC)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def read_record(root: Path, record: dict[str, Any]) -> bytes:
    path: Path = root / record["path"]
    data = path.read_bytes()
    if "lf_sha256" in record:
        canonical = lf(data)
        if digest(canonical) == record["lf_sha256"]:
            return canonical
    if "lf_sha256" not in record and digest(data) == record["sha256"]:
        return data
    raise ValueError(f"Frozen input hash mismatch: {record['path']}")


def repo_inputs(root: Path, repository: dict[str, Any]) -> tuple[dict[str, bytes], str]:
    records = repository["files"]
    repo_root = root / repository["root"]
    if repo_root.is_file():
        if len(records) != 1 or root / records[0]["path"] != repo_root:
            raise ValueError(f"Archive does not match the manifest: {repo_root}")
        data = read_record(root, records[0])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            sources = {
                entry.filename: archive.read(entry)
                for entry in archive.infolist()
                if not entry.is_dir()
            }
        return sources, digest(data)

    sources = {
        (root / record["path"]).relative_to(repo_root).as_posix(): read_record(root, record)
        for record in records
    }
    inventory = {p.relative_to(repo_root).as_posix() for p in repo_root.rglob("*") if p.is_file()}
    if inventory != sources.keys():
        raise ValueError(f"Repository file inventory changed: {repo_root}")
    hashes = {name: digest(data) for name, data in sources.items()}
    return sources, digest(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


def verify_evidence(capability: CapabilityMap, sources: dict[str, bytes]) -> None:
    """Check frozen map line anchors, including evidence nested under a request."""

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if "extraction_method" in value:
                path = value["file_path"]
                data = sources.get(path)
                if (
                    data is None
                    or not 1 <= value["line_start"] <= value["line_end"] <= len(data.splitlines())
                    or value["repo_source_id"] != capability.repo_source_id
                ):
                    raise ValueError(f"Invalid frozen CapabilityMap evidence: {path}")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(capability.model_dump(mode="json"))


def replay_case(
    root: Path,
    case: dict[str, Any],
    capability_record: dict[str, Any],
    settings: Settings,
    provider: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    case_id = case["case"]
    doc = case["documentation"]
    raw_doc = read_record(root, doc)
    read_record(root, case["gold"])
    sources, snapshot = repo_inputs(root, case["repository"])
    historical = {}
    for artifact in case["observations"]:
        data = read_record(root, artifact)
        if artifact["path"].endswith(".json"):
            historical[Path(artifact["path"]).name] = json.loads(data)

    cap_data = read_record(root, capability_record)
    cap = CapabilityMap.model_validate_json(cap_data)
    if cap.snapshot_hash != snapshot or cap.repo_source_id != f"{case_id}:repository":
        raise ValueError(f"Frozen CapabilityMap has the wrong repository binding: {case_id}")
    verify_evidence(cap, sources)

    doc_id = f"{case_id}:documentation"
    spec_id = f"{case_id}:spec"
    cap_id = f"{case_id}:capability"
    doc_hash = compute_doc_bundle_hash([digest(raw_doc)])
    _, parsed = extract_openapi_document(raw_doc, source_id=doc_id, filename=Path(doc["path"]).name)
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash=doc_hash)
    matrix = GapMatcher(
        engine_version=settings.gap_engine_version, rules_version=settings.gap_rules_version
    ).build_gap_matrix(
        service_spec_id=spec_id,
        service_spec_version=1,
        doc_bundle_hash=doc_hash,
        spec=spec,
        capability_map_id=cap_id,
        capability_map_version=1,
        snapshot_hash=snapshot,
        capability_map=cap,
        generated_at=REPLAY_TIME,
    )
    validate_gap_matrix_provenance(
        matrix=matrix,
        expected_service_spec_id=spec_id,
        expected_doc_bundle_hash=doc_hash,
        expected_capability_map_id=cap_id,
        expected_snapshot_hash=snapshot,
        expected_repo_source_id=cap.repo_source_id,
        valid_doc_source_ids={doc_id},
        capability_map=cap,
        allowed_repo_files=set(sources),
    )
    result: dict[str, Any] = {
        "case": case_id,
        "split": case["split"],
        "documentation": {"mode": "fresh_openapi_extraction", "spec": spec.model_dump(mode="json")},
        "repository": {
            "mode": "curated_capability_map_replay",
            "php_parser_and_adapters": "unmeasured",
            "capability_map_sha256": digest(cap_data),
            "capability_map": cap.model_dump(mode="json"),
        },
        "gap_matrix": matrix.model_dump(mode="json"),
        "historical_observations": historical,
        "plan": {"status": "not_requested"},
    }
    if provider == "none":
        return result, None

    template = build_default_prompt_registry().get("integration_plan_draft")
    plan: dict[str, Any] = {
        "provider": "mock",
        "model": settings.ai_model,
        "prompt_id": template.template_id,
        "prompt_version": template.version,
        "mode": "single_structured_draft",
    }
    result["plan"] = plan
    runtime = None
    try:
        context = build_secure_planning_context(
            integration_title=case_id.replace("_", " "),
            integration_goal="Integrate the frozen API contract with the frozen PHP repository.",
            spec=spec,
            capability_map=cap,
            gap_matrix=matrix,
            repo_manifest_files=sources,
            valid_doc_source_ids={doc_id},
            max_context_chars=min(settings.ai_max_context_chars, template.max_context_chars),
            max_input_tokens=settings.ai_max_input_tokens,
        )
        plan["context"] = {
            "sha256": digest(context.user_content.encode("utf-8")),
            "truncated": context.truncated,
            "omitted_fields": list(context.omitted_fields),
            "truncation_reasons": list(context.truncation_reasons),
            "estimated_input_tokens": context.estimated_input_tokens,
        }
        response = MockAIProvider().generate_structured_json(
            AIRequest(
                model=settings.ai_model,
                system_instructions=template.system_instructions,
                user_content=context.user_content,
                output_schema=template.output_json_schema(),
                timeout_seconds=settings.ai_request_timeout_seconds,
                connect_timeout_seconds=settings.ai_connect_timeout_seconds,
                max_output_tokens=settings.ai_max_output_tokens,
                max_response_bytes=settings.ai_max_response_bytes,
            )
        )
        runtime = {"case": case_id, "latency_ms": response.latency_ms, **asdict(response.usage)}
        draft = validate_ai_plan_draft(
            response=response, context=context, max_response_bytes=settings.ai_max_response_bytes
        )
        plan.update(status="validated", draft=draft.model_dump(mode="json"))
    except AIProviderError as exc:
        plan.update(status="failed", error_category=exc.error_category, error=str(exc))
    return result, runtime


def replay(
    dataset: str, provider: str, *, root: Path = ROOT
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return reproducible observations and independently recorded runtime metadata."""
    if dataset != "v1" or provider not in {"none", "mock"}:
        raise ValueError("Expected dataset v1 and provider none or mock.")
    directory = root / "backend/evaluation" / dataset
    manifest_bytes = lf((directory / "manifest.json").read_bytes())
    manifest = json.loads(manifest_bytes)
    replay_manifest = json.loads((directory / "replay/manifest.json").read_bytes())
    if replay_manifest["dataset_manifest_lf_sha256"] != digest(manifest_bytes):
        raise ValueError("Replay inputs are bound to a different dataset manifest.")
    read_record(root, manifest["counterexamples"])
    # This replay uses the frozen CapabilityMaps and historical matching contract.
    # New parser and matcher behavior is measured by the separate comparison suites.
    settings = Settings.model_construct(gap_rules_version="gap-rules-1.9")
    cases = []
    runtime = []
    for case in manifest["cases"]:
        record = replay_manifest["cases"][case["case"]]
        obs, timing = replay_case(
            root, case, {**record, "lf_sha256": record["sha256"]}, settings, provider
        )
        cases.append(obs)
        if timing is not None:
            runtime.append(timing)
    return {
        "dataset": dataset,
        "dataset_manifest_sha256": digest(manifest_bytes),
        "dataset_source_commit": manifest["source_commit"],
        "provider": provider,
        "real_provider": "not_run",
        "versions": {
            "documentation_parser": settings.doc_parser_version,
            "repository_parser": "unmeasured",
            "gap_engine": settings.gap_engine_version,
            "gap_rules": settings.gap_rules_version,
        },
        "cases": cases,
    }, runtime


def markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Phase 6.1 offline replay ({report['provider']})",
        "",
        "OpenAPI extraction and GapMatrix ran in process. Each GapMatrix used a curated",
        "CapabilityMap. PHP extraction, sandbox execution and real providers were unmeasured.",
        "These are observed outputs awaiting scoring.",
        "",
        "| Case | Requirements | Gap statuses | Mock draft | Steps | Truncated |",
        "| --- | ---: | --- | --- | ---: | --- |",
    ]
    for case in report["cases"]:
        summary = case["gap_matrix"]["summary"]
        statuses = ", ".join(
            f"{key} {summary[key]}"
            for key in (
                "already_implemented",
                "partially_implemented",
                "missing",
                "conflicting_implementation",
                "requires_investigation",
                "undetermined",
            )
            if summary[key]
        )
        plan = case["plan"]
        draft = plan.get("draft")
        steps = len(draft["api_integration_steps"]) if draft is not None else "–"
        truncated = plan.get("context", {}).get("truncated", "–")
        lines.append(
            f"| {case['case']} | {summary['total_requirements']} | {statuses} | "
            f"{plan['status']} | {steps} | {truncated} |"
        )

    lines.extend(
        [
            "",
            "The original Northstar 9/13 scope claim remains unverified. The report includes",
            "archived execution receipts and the completed Northstar plan export.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["v1"], default="v1")
    parser.add_argument("--provider", choices=["none", "mock"], default="mock")
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    args = parser.parse_args()
    try:
        report, runtime = replay(args.dataset, args.provider)
        args.output.mkdir(parents=True, exist_ok=False)
        for name, data in (("replay.json", report), ("runtime.json", runtime)):
            (args.output / name).write_bytes(
                (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()
            )
        (args.output / "replay.md").write_bytes(markdown(report).encode())
    except ValueError as exc:
        parser.exit(2, f"Replay failed: {exc}\n")
    except OSError as exc:
        parser.exit(2, f"Replay I/O failed: {exc}\n")
    return int(any(case["plan"]["status"] == "failed" for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
