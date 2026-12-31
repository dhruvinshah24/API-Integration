"""Real Docker sandbox checks and PostgreSQL-backed validation and repair workflow."""

import hashlib
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationDomainError
from app.db.models import IntegrationPlan, RepositorySource
from app.schemas.ai import SupportingTestScope
from app.schemas.execution_validation import ExecutionValidationResult, ValidationCheck
from app.services.execution_git import ExecutionGit
from app.services.execution_validation_record import (
    get_validation,
    list_validations,
    record_validation,
)
from app.services.php_validation_sandbox import SCOPED_VALIDATION_POLICY, PhpValidationSandbox
from app.services.supporting_test_source import verify_supporting_test_source
from tests.integration.test_phase4_4_plan_approval_integration import (
    p44_world as p44_world,
)
from tests.integration.test_phase5_1_execution import _approve, _prepare

pytestmark = pytest.mark.integration


def test_supporting_test_source_scope_and_phpunit_discovery(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    scope = SupportingTestScope(
        requirement_id="REQ-001",
        file_path="tests/Feature/ApprovedTest.php",
        action="create",
        test_class=r"Tests\Feature\ApprovedTest",
        test_methods=["testRuns"],
        acceptance_by_method={"testRuns": "Run the approved test method."},
        reason="Verify the change in the full offline suite.",
    )
    settings = Settings()
    source = br"""<?php
namespace Tests\Feature;
final class ApprovedTest extends \PHPUnit\Framework\TestCase {
    public function testRuns(): void { self::assertTrue(true); }
}
"""
    verify_supporting_test_source(settings, scope, None, source)
    altered = source.replace(b"true); }", b"false); }")
    verify_supporting_test_source(
        settings, scope.model_copy(update={"action": "modify"}), source, altered
    )
    with pytest.raises(ValidationDomainError, match="differ from approved"):
        verify_supporting_test_source(settings, scope, None, source.replace(
            b"testRuns", b"testUnapproved",
        ))
    with pytest.raises(ValidationDomainError, match="differ from approved"):
        verify_supporting_test_source(settings, scope, source, source.replace(
            b"final class", b"class",
        ))
    test_file = tmp_path / scope.file_path
    test_file.parent.mkdir(parents=True)
    test_file.write_bytes(source)
    sandbox = PhpValidationSandbox(settings)
    reference = f"{scope.test_class}::"
    static = sandbox.check(
        tmp_path, "static", [scope.file_path], test_symbols=[reference + "testRuns"]
    )
    assert static.status == "passed", static
    assert static.exit_code == 0 and static.tool_version == "2.4.0"
    assert static.peak_memory_mb and static.peak_memory_mb < SCOPED_VALIDATION_POLICY.php_memory_mib
    verified = sandbox.check(tmp_path, "tests", [], test_symbols=[reference + "testRuns"])
    assert (verified.status, verified.tool_version) == ("passed", "11.5.57")
    assert (verified.exit_code, verified.tests_run, verified.assertions) == (0, 1, 1)
    unavailable = sandbox.check(tmp_path, "tests", [], test_symbols=[reference + "testMissing"])
    assert (unavailable.status, unavailable.code) == ("failed", "approved_tests_not_passed")


def test_real_sandbox_lints_analyzes_and_runs_offline_mock(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    source = tmp_path / "Example.php"
    source.write_text("<?php function sample_result(): int { return 4; }")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "IsolationTest.php").write_text(r"""<?php
require_once '/workspace/Example.php';
final class IsolationTest extends \PHPUnit\Framework\TestCase {
    public function testRuntimeUsesOnlyScratch(): void {
        self::assertSame(4, sample_result());
        self::assertFalse(is_writable('/workspace/Example.php'));
        self::assertTrue(is_writable('/tmp'));
        self::assertFalse(function_exists('proc_open'));
        self::assertFalse(@file_exists('/var/run/docker.sock'));
    }
}
""")
    runner = PhpValidationSandbox(Settings())
    assert runner.check(tmp_path, "lint", ["Example.php"]).status == "passed"
    assert runner.check(tmp_path, "static", ["Example.php"]).status == "passed"
    result = runner.check(tmp_path, "tests", [])
    assert (result.status, result.tool_version) == ("passed", "11.5.57")
    assert source.read_text() == "<?php function sample_result(): int { return 4; }"
    source.write_text("<?php function sample_result(): int { return unknown_iap_function(); }")
    result = runner.check(tmp_path, "static", ["Example.php"])
    assert (result.status, result.code) == ("failed", "static_failed")
    (tests / "IsolationTest.php").write_text(r"""<?php
final class IsolationTest extends \PHPUnit\Framework\TestCase {
    public function testBound(): void { sleep(12); self::assertTrue(true); }
}
""")
    timeout = PhpValidationSandbox(Settings(php_validation_timeout_seconds=2))
    result = timeout.check(tmp_path, "tests", [])
    assert (result.status, result.code) == ("error", "timeout")


def test_phpunit_launcher_requires_normal_completion(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    sandbox = PhpValidationSandbox(Settings())
    docker = sandbox.docker()
    for callback, expected in (
        ("static fn () => 0", 0),
        ("static fn () => 1", 1),
        ("static fn () => exit(0)", 65),
    ):
        name = f"iap-validate-completion-{uuid.uuid4().hex}"
        command = sandbox.command(docker, tmp_path, name, "tests", [])
        image = command[-2]
        # Drive the trusted completion wrapper only, with no uploaded test files.
        script = (
            f'require "/opt/iap/phpunit-runner.php"; \\Iap\\Sandbox\\run_to_completion({callback});'
        )
        try:
            result = subprocess.run(  # noqa: S603
                [*command[:-2], "--entrypoint=php", image, "-c", "/opt/iap/php.ini", "-r", script],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except subprocess.TimeoutExpired:
            sandbox._remove(docker, name)
            raise
        assert result.returncode == expected, result.stderr.decode(errors="replace")


def test_laravel_uses_locked_offline_dependencies(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    manifest = tmp_path / "composer.json"
    manifest.write_text(
        '{"require":{"php":"^8.3","laravel/framework":"^13.17"},'
        '"require-dev":{"phpunit/phpunit":"^12.5.12"},'
        '"autoload":{"files":["forbidden.php"]},"scripts":{"post-autoload-dump":"exit 1"}}'
    )
    (tmp_path / "forbidden.php").write_text("<?php exit(1);")
    app = tmp_path / "app"
    app.mkdir()
    source = app / "InventoryClient.php"
    source.write_text(r"""<?php
namespace App;
use Illuminate\Http\Client\Response;
use Illuminate\Support\Facades\Http;
final class InventoryClient {
    public function request(string $warehouse): Response {
        return Http::withHeaders(['X-Warehouse-ID' => $warehouse])
            ->post('https://northstar.test/v1/items');
    }
}
""")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "InventoryClientTest.php").write_text(r"""<?php
use App\InventoryClient;
use Illuminate\Container\Container;
use Illuminate\Http\Client\Factory;
use Illuminate\Support\Facades\Http;
final class InventoryClientTest extends \PHPUnit\Framework\TestCase {
    public function testRequestUsesRealLaravelHttpFake(): void {
        $app = new Container();
        $app->instance(Factory::class, new Factory());
        Http::setFacadeApplication($app);
        Http::fake(['https://northstar.test/*' => Http::response([], 201)]);
        self::assertSame(201, (new InventoryClient())->request('WH-DEMO')->status());
        Http::assertSent(fn ($request) => $request->hasHeader('X-Warehouse-ID', 'WH-DEMO'));
        self::assertFalse(is_writable('/workspace/app/InventoryClient.php'));
        self::assertFalse(function_exists('curl_exec'));
        $this->expectException(\GuzzleHttp\Exception\ConnectException::class);
        (new \GuzzleHttp\Client())->get('http://127.0.0.1:8010');
    }
}
""")
    runner = PhpValidationSandbox(Settings())
    assert runner.check(tmp_path, "static", ["app/InventoryClient.php"]).status == "passed"
    result = runner.check(tmp_path, "tests", [])
    assert (result.status, result.tool_version) == ("passed", "12.5.47")
    symbols = ["InventoryClientTest::testRequestUsesRealLaravelHttpFake"]
    scoped = runner.check(
        tmp_path, "static", ["app/InventoryClient.php", "tests/InventoryClientTest.php"],
        test_symbols=symbols,
    )
    assert scoped.status == "passed", scoped
    (tests / "ScopedDatabaseTest.php").write_text(r"""<?php
final class ScopedDatabaseTest extends \PHPUnit\Framework\TestCase {
    public function testEphemeralDatabase(): void {
        self::assertSame('sqlite', \Illuminate\Support\Env::get('DB_CONNECTION'));
        $database = \Illuminate\Support\Env::get('DB_DATABASE');
        self::assertSame(':memory:', $database);
        $pdo = new \PDO('sqlite:'.$database);
        $pdo->exec('CREATE TABLE isolated_check (id INTEGER)');
        $statement = $pdo->query('SELECT count(*) FROM isolated_check');
        self::assertSame(0, $statement->fetchColumn());
    }
}
""")
    symbols.append("ScopedDatabaseTest::testEphemeralDatabase")
    result = runner.check(tmp_path, "tests", [], test_symbols=symbols)
    assert (result.status, result.tool_version) == ("passed", "12.5.47")
    manifest.write_text(
        '{"require":{"laravel/framework":"^13.17"},"require-dev":{"phpunit/phpunit":"^13.0"}}'
    )
    result = runner.check(tmp_path, "tests", [])
    assert (result.status, result.code) == ("error", "unsupported_dependency_profile")
    source.write_text(
        source.read_text().replace("return Http::", "unknown_function(); return Http::")
    )
    assert runner.check(tmp_path, "static", ["app/InventoryClient.php"]).code == "static_failed"
    manifest.write_text('{"require":{"laravel/framework":"^11.0"}}')
    result = runner.check(tmp_path, "static", ["app/InventoryClient.php"])
    assert (result.status, result.code) == ("error", "unsupported_dependency_profile")


@pytest.mark.parametrize("scoped_tests", [False, True])
def test_revalidation_preserves_prior_receipt_for_same_commit(
    tmp_path: Path, scoped_tests: bool
) -> None:
    git = ExecutionGit(tmp_path)
    git.run("init", "--bare", "--template=", "--object-format=sha1")
    commit = git.commit({"example.php": b"<?php"}, message=b"Test step")
    prior = ExecutionValidationResult(
        step_id="STEP-01",
        step_commit=commit,
        status="failed",
        repair_attempt=0,
        checks=[ValidationCheck(kind="tests", status="failed", code="tests_failed")],
    )
    legacy_ref = f"refs/iap/validation/{'v4' if scoped_tests else 'v2'}/{commit}"
    prior_oid = git.oid(
        git.run("hash-object", "-w", "--stdin", data=prior.model_dump_json().encode())
    )
    git.run("update-ref", legacy_ref, prior_oid)
    assert get_validation(git, commit) == prior
    assert get_validation(git, commit, current_only=True, scoped_tests=scoped_tests) is None

    updated = prior.model_copy(
        update={
            "status": "passed",
            "policy": SCOPED_VALIDATION_POLICY if scoped_tests else None,
            "checks": [
                ValidationCheck(kind="tests", status="passed", code="ok", tool_version="12.5.47")
            ],
        }
    )
    record_validation(git, updated, scoped_tests=scoped_tests)
    assert get_validation(git, commit, current_only=True, scoped_tests=scoped_tests) == updated
    assert get_validation(git, commit) == updated
    assert git.ref(legacy_ref) == prior_oid
    with pytest.raises(ConflictError, match="Isolated Git operation was rejected"):
        record_validation(git, prior, scoped_tests=scoped_tests)
    assert get_validation(git, commit) == updated
    assert list_validations(git) == [prior, updated]


def test_validation_receipts_and_bounded_repairs(p44_world: dict[str, Any]) -> None:
    world = p44_world
    client, headers = world["client"], world["dev_headers"]
    prefix = _prepare(world)
    path = "routes/api.php"
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        steps = plan.plan_json["api_integration_steps"]
        dependency = {**steps[0], "affected_files": [path], "depends_on": []}
        step = {**steps[1], "affected_files": [path], "depends_on": [dependency["step_id"]]}
        plan.plan_json = {**plan.plan_json, "api_integration_steps": [dependency, step, *steps[2:]]}
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        original_zip = archive.read_bytes()
        db.commit()
    _approve(world, prefix)
    started = client.post(
        f"{prefix}/executions",
        headers={**headers, "Idempotency-Key": "validate-run"},
        json={"plan_version": 1},
    )
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    workspace = archive.parent.parent / "executions" / run_id / "source"
    original = (workspace / path).read_bytes()
    url = f"{prefix}/executions/{run_id}/steps/{step['step_id']}"
    dependency_url = f"{prefix}/executions/{run_id}/steps/{dependency['step_id']}"

    def patch(
        before: bytes, after: bytes, repair_of: str | None = None, *, target: str = url
    ) -> Any:
        body: dict[str, Any] = {
            "patches": [
                {
                    "operation": "modify",
                    "file_path": path,
                    "expected_before_sha256": hashlib.sha256(before).hexdigest(),
                    "hunks": [{"search_block": before.decode(), "replace_block": after.decode()}],
                }
            ]
        }
        if repair_of:
            body["repair_of"] = repair_of
        return client.post(f"{target}/patch", headers=headers, json=body)

    def validate(target: str = url) -> dict[str, Any]:
        response = client.post(f"{target}/validate", headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert isinstance(result, dict)
        return result

    assert client.post(f"{url}/validate", headers=headers).status_code == 409
    good = b"<?php function check_fixture(): int { return 7; }"
    broken = b"<?php function check_fixture( {"
    parent = patch(original, broken, target=dependency_url)
    assert parent.status_code == 200, parent.text
    blocked = patch(broken, good)
    assert blocked.status_code == 409 and "dependencies" in blocked.json()["detail"]
    failed_parent = validate(dependency_url)
    assert failed_parent["status"] == "failed"
    assert patch(broken, good).status_code == 409
    repaired = patch(broken, good, failed_parent["step_commit"], target=dependency_url)
    assert repaired.status_code == 200, repaired.text
    assert patch(good, broken).status_code == 409
    recorded_parent = validate(dependency_url)
    assert recorded_parent["status"] == "passed"
    assert recorded_parent["step_commit"] == repaired.json()["step_commit"]
    assert recorded_parent["checks"][-1]["code"] == "no_offline_tests"
    first = patch(good, broken)
    assert first.status_code == 200, first.text
    assert client.post(f"{url}/validate", headers=world["outsider_headers"]).status_code == 404
    assert client.post(f"{url}/validate", headers=world["viewer_headers"]).status_code == 403
    assert patch(broken, b"<?php", first.json()["step_commit"]).status_code == 409
    receipt = validate()
    assert receipt["status"] == "failed"
    assert receipt["checks"][-1]["code"] == "lint_failed"
    assert validate() == {**receipt, "replayed": True}

    unknown = b"<?php function check_fixture(): int { return iap_unknown_function(); }"
    second = patch(broken, unknown, receipt["step_commit"])
    assert second.status_code == 200, second.text
    receipt = validate()
    assert receipt["repair_attempt"] == 1 and receipt["checks"][-1]["code"] == "static_failed"
    unsafe = b"<?php function check_fixture(): string { return 'https://other.invalid'; }"
    third = patch(unknown, unsafe, receipt["step_commit"])
    assert third.status_code == 200, third.text
    receipt = validate()
    assert receipt["repair_attempt"] == 2 and receipt["checks"][-1]["code"] == "unsafe_diff"
    refused = patch(
        unsafe, b"<?php function check_fixture(): int { return 7; }", receipt["step_commit"]
    )
    assert refused.status_code == 409 and "two-repair limit" in refused.json()["detail"]
    assert (workspace / path).read_bytes() == original
    assert archive.read_bytes() == original_zip
