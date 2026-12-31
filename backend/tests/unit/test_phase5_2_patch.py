"""Real local Git baseline and structured patch guard tests."""

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.ai import PlanStepDraft, ProposedFileChangeDraft
from app.schemas.capability_map import ConfigReferenceCapability
from app.schemas.planning import GapItem
from app.schemas.structured_patch import ReuseFinding, StructuredPatchRequest
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, open_execution_git
from app.services.execution_patch import validate_patches
from app.services.execution_reuse import _symbol_exists, analyze_reuse
from tests.unit.test_phase4_1_gap_matrix import _code_ev, _make_base_cap

SOURCE = (
    b"<?php\r\nnamespace Demo;\r\nclass Client { public function send() { return 'aaa'; } }\r\n"
)


def test_baseline_is_byte_exact_and_patch_publication_is_atomic(tmp_path: Path) -> None:
    storage = tmp_path / "run"
    storage.mkdir()
    packed = io.BytesIO()
    attributes = b"*.php text eol=lf\n"
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("Client.php", SOURCE)
        archive.writestr(".gitattributes", attributes)
    git = open_execution_git(Settings(), storage, packed.getvalue(), ["Client.php"])
    baseline = git.ref(BASELINE_REF)
    assert baseline and git.ref(EXECUTION_REF) == baseline
    tree = git.tree(baseline)
    assert git.blob(tree["Client.php"]) == SOURCE
    assert ".gitattributes" not in tree
    step = PlanStepDraft(
        step_id="step",
        step_order=1,
        title="Update",
        description="Update client",
        target_requirement_ids=["req", "helper-req"],
        affected_files=["Client.php"],
        acceptance_criteria=["Use the existing client"],
    )
    proposal = ProposedFileChangeDraft(
        action="create",
        file_path="Second.php",
        component_role="client",
        summary="Alternative client",
        requirement_ids=["req"],
    )
    reuse = [
        ReuseFinding(
            action="extend_existing",
            file_path="Client.php",
            symbol="Client::send",
            requirement_id="req",
        )
    ]
    create = StructuredPatchRequest.model_validate(
        {"patches": [{"operation": "create", "file_path": "Second.php", "content": "<?php"}]}
    )
    with pytest.raises(ValidationDomainError, match="Extend the existing"):
        validate_patches(git, tree, step, [proposal], create, reuse)
    helper = proposal.model_copy(
        update={"file_path": "Formatter.php", "requirement_ids": ["helper-req"]}
    )
    helper_patch = StructuredPatchRequest.model_validate(
        {"patches": [{"operation": "create", "file_path": "Formatter.php", "content": "<?php"}]}
    )
    assert validate_patches(git, tree, step, [proposal, helper], helper_patch, reuse) == {
        "Formatter.php": b"<?php"
    }
    with pytest.raises(ValidationDomainError, match="Extend the existing"):
        validate_patches(
            git,
            tree,
            step,
            [helper, helper.model_copy(update={"requirement_ids": ["req"]})],
            helper_patch,
            reuse,
        )
    assert validate_patches(git, tree, step, [proposal], create, []) == {"Second.php": b"<?php"}

    def modify(
        search: str,
        path: str = "Client.php",
        replacement: str = "abc",
        digest: str = hashlib.sha256(SOURCE).hexdigest(),
    ) -> StructuredPatchRequest:
        return StructuredPatchRequest.model_validate(
            {
                "patches": [
                    {
                        "operation": "modify",
                        "file_path": path,
                        "expected_before_sha256": digest,
                        "hunks": [{"search_block": search, "replace_block": replacement}],
                    }
                ]
            }
        )

    for invalid, error in (
        (modify("aa"), "exactly once"),
        (modify("zzz"), "exactly once"),
        (modify("aaa", "../Client.php"), "approved PHP file scope"),
        (modify("aaa", "Client.php:hidden"), "approved PHP file scope"),
        (modify("aaa", digest="0" * 64), "precondition"),
        (modify("aaa", replacement="Bearer literal-secret-token-123456"), "potential credentials"),
    ):
        with pytest.raises(ValidationDomainError, match=error):
            validate_patches(git, tree, step, [], invalid, reuse)
        assert git.ref(EXECUTION_REF) == baseline

    changes = validate_patches(git, tree, step, [], modify("aaa"), reuse)
    commit = git.commit(changes, parent=baseline, message=b"Step\n")
    assert git.ref(EXECUTION_REF) == baseline
    git.publish_step("refs/iap/steps/first", baseline, commit)
    assert git.ref(BASELINE_REF) == baseline
    assert git.ref(EXECUTION_REF) == commit
    assert git.blob(git.tree(commit)["Client.php"]) == SOURCE.replace(b"aaa", b"abc")
    assert git.blob(tree["Client.php"]) == SOURCE
    assert not (storage / "Client.php").exists()


def test_symbol_check_excludes_comments_and_strings() -> None:
    assert _symbol_exists(SOURCE, "Demo\\Client::send")
    assert not _symbol_exists(SOURCE, "Other\\Client::send")
    assert not _symbol_exists(b"<?php class Client { /* function send() {} */ }", "Client::send")
    assert not _symbol_exists(b'<?php $s = "class Client { function send() {} }";', "Client::send")


def test_reuse_analysis_checks_origin_family_and_live_symbol(tmp_path: Path) -> None:
    packed = io.BytesIO()
    client_source = SOURCE.replace(
        b"return 'aaa';", b"return Http::get('https://provider.example/v1/orders');"
    )
    config = b"<?php return ['provider' => ['url' => 'https://provider.example/v1']];"
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("Client.php", client_source)
        archive.writestr("config/services.php", config)
    git = open_execution_git(
        Settings(), tmp_path.resolve(), packed.getvalue(), ["Client.php", "config/services.php"]
    )
    baseline = git.ref(BASELINE_REF)
    assert baseline
    repo_id = "00000000-0000-0000-0000-000000000001"
    cap = _make_base_cap(
        repo_id,
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "target_url_or_expr": "https://provider.example/v1/orders",
                "caller_symbol": "Demo\\Client::send",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, "Client.php", symbol="Demo\\Client::send")],
            }
        ],
    )
    requirement = GapItem.model_validate(
        {
            "requirement_id": "req",
            "requirement_description": "Retrieve one order.",
            "category": "endpoint",
            "service_spec_fact": {
                "spec_section": "endpoints",
                "fact_key": "GET /orders/{id}",
                "details_json": {"path": "/orders/{id}"},
                "summary": "Retrieve one order.",
                "confidence": "documented",
            },
            "status": "missing",
            "confidence": "documented",
            "explanation": "No existing exact endpoint.",
            "risk_level": "medium",
            "risk_or_impact": "Missing operation.",
            "recommended_next_action": "Implement the operation.",
            "matching_rule_id": "test",
        }
    )
    origin = ["https://provider.example/v1"]
    tree = git.tree(baseline)

    def find_reuse(
        current_tree: dict[str, str], origins: list[str] | None = None
    ) -> list[ReuseFinding]:
        return analyze_reuse(
            git,
            current_tree,
            cap,
            [requirement],
            origin if origins is None else origins,
            baseline_tree=tree,
        )

    (finding,) = find_reuse(tree)
    assert finding.action == "extend_existing" and finding.file_path == "Client.php"
    assert find_reuse(tree, ["https://other.example"]) == []
    cap.external_http_clients[0].target_url_or_expr = "https://provider.example/v1/warehouses"
    assert find_reuse(tree) == []
    cap.external_http_clients[0].target_url_or_expr = "https://provider.example/v1/orders"
    retargeted = git.commit(
        {"Client.php": client_source.replace(b"/orders", b"/warehouses")},
        parent=baseline,
        message=b"Change endpoint without renaming the method\n",
    )
    assert find_reuse(git.tree(retargeted)) == []
    renamed = git.commit(
        {"Client.php": client_source.replace(b"function send", b"function removed")},
        parent=baseline,
        message=b"Rename method\n",
    )
    assert find_reuse(git.tree(renamed)) == []

    call = cap.external_http_clients[0]
    call.target_url_or_expr = "{dyn}/orders"
    call.target_config_key = "services.provider.url"
    cap.config_references = [
        ConfigReferenceCapability(
            config_key="services.provider.url",
            source_file="config/services.php",
            access_pattern="config()",
            declared_url_default=origin[0],
            implementation_status="explicitly_implemented",
            confidence="documented",
        )
    ]
    assert find_reuse(tree)
    with_helper = git.commit(
        {"Formatter.php": b"<?php"}, parent=baseline, message=b"Add unrelated helper\n"
    )
    assert find_reuse(git.tree(with_helper))
    new_host = git.commit(
        {"config/services.php": config.replace(b"provider.example", b"other.example")},
        parent=baseline,
        message=b"Change the configured host\n",
    )
    assert find_reuse(git.tree(new_host)) == []
    assert find_reuse(git.tree(new_host), ["https://other.example"]) == []
