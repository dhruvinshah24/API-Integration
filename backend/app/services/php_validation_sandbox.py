"""Fixed local Docker commands for lint, analysis and offline mock tests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

from app.core.config import Settings
from app.schemas.execution_validation import ScopedValidationPolicy, ValidationCheck
from app.services.analysis.ast_runner import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    run_bounded_subprocess,
)

_IMAGE = "iap-php-exec-sandbox:1.1.1"
_DOCKER_MEMORY_MIB = 256
SCOPED_VALIDATION_POLICY = ScopedValidationPolicy(
    version="v5",
    sandbox_image="iap-php-exec-sandbox:1.1.4",
    phpstan_version="2.4.0",
    php_ini="/opt/iap/php.ini",
    configuration="/opt/iap/phpstan-tests.neon",
    bootstrap="/opt/iap/phpstan-tests-autoload.php",
    analysis_level=0,
    php_memory_mib=224,
    docker_memory_mib=_DOCKER_MEMORY_MIB,
)
_PHPUNIT_VERSIONS = {b"11.5.57", b"12.5.47"}
SandboxMode = Literal["lint", "static", "tests"]


class PhpValidationSandbox:
    def __init__(self, settings: Settings) -> None:
        self.timeout = settings.php_validation_timeout_seconds

    @staticmethod
    def docker() -> list[str]:
        binary = shutil.which("docker")
        if binary is None:
            raise FileNotFoundError("Docker is not installed.")
        host = (
            "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
        )
        return [str(Path(binary).resolve(strict=True)), "--host", host]

    @staticmethod
    def command(
        docker: list[str], root: Path, name: str, mode: SandboxMode, files: list[str],
        *, test_symbols: list[str] | None = None,
    ) -> list[str]:
        source = str(root.resolve(strict=True))
        mount = f'type=bind,"src={source}",dst=/workspace,readonly'
        return [
            *docker,
            "run",
            "--name",
            name,
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--ipc=none",
            "--user=65532:65532",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=32",
            f"--memory={_DOCKER_MEMORY_MIB}m",
            f"--memory-swap={_DOCKER_MEMORY_MIB}m",
            "--cpus=1.0",
            "--log-driver=none",
            "--tmpfs",
            # Docker creates this tmpfs inside the container.
            "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777",  # noqa: S108  # nosec B108
            "--mount",
            mount,
            SCOPED_VALIDATION_POLICY.sandbox_image if test_symbols else _IMAGE,
            "scoped-static" if mode == "static" and test_symbols else mode,
            *(f"/workspace/{path}" for path in files),
            *((test_symbols or ()) if mode == "tests" else ()),
        ]

    @staticmethod
    def _remove(docker: list[str], name: str) -> None:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # noqa: S603
                [*docker, "rm", "-f", name],
                timeout=5,
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def check(
        self, root: Path, mode: SandboxMode, files: list[str], *,
        test_symbols: list[str] | None = None,
    ) -> ValidationCheck:
        name = f"iap-validate-{uuid.uuid4().hex}"
        try:
            docker = self.docker()
            outcome = run_bounded_subprocess(
                self.command(docker, root, name, mode, files, test_symbols=test_symbols),
                timeout_seconds=self.timeout,
                max_stdout_bytes=65_536,
                max_stderr_bytes=32_768,
                on_terminate=lambda: self._remove(docker, name),
            )
        except AstRunnerTransientError:
            return ValidationCheck(kind=mode, status="error", code="timeout", files=files)
        except AstOutputLimitExceededError:
            return ValidationCheck(kind=mode, status="error", code="output_limit", files=files)
        except OSError:
            return ValidationCheck(
                kind=mode, status="error", code="sandbox_unavailable", files=files
            )
        exit_code = outcome.returncode
        if outcome.returncode in {125, 126, 127, 137, 143} or outcome.returncode < 0:
            return ValidationCheck(
                kind=mode, status="error", code="sandbox_failed", files=files, exit_code=exit_code
            )
        if mode == "tests" and outcome.returncode == 65:
            return ValidationCheck(
                kind=mode, status="failed", code="tests_incomplete", files=files,
                exit_code=exit_code,
            )
        if mode == "tests" and outcome.returncode == 67:
            return ValidationCheck(
                kind=mode, status="failed", code="approved_tests_not_passed", exit_code=exit_code
            )
        if mode in {"static", "tests"} and outcome.returncode == 66:
            return ValidationCheck(
                kind=mode, status="error", code="unsupported_dependency_profile", files=files,
                exit_code=exit_code,
            )
        if outcome.returncode:
            return ValidationCheck(
                kind=mode, status="failed", code=f"{mode}_failed", files=files, exit_code=exit_code
            )
        if mode == "tests":
            line = outcome.stdout.partition(b"\n")[0].strip()
            version = line.removeprefix(b"IAP_PHPUNIT_VERSION=")
            if line == version or version not in _PHPUNIT_VERSIONS:
                return ValidationCheck(
                    kind=mode, status="error", code="runner_version_missing", exit_code=exit_code
                )
            if test_symbols and outcome.stdout.splitlines()[-1] != b"IAP_APPROVED_TESTS_PASSED":
                return ValidationCheck(
                    kind=mode, status="error", code="approved_test_receipt_missing",
                    exit_code=exit_code,
                )
            counts = re.search(rb"(?m)^OK \((\d+) tests?, (\d+) assertions?\)\r?$", outcome.stdout)
            return ValidationCheck(
                kind=mode, status="passed", code="ok", tool_version=version.decode("ascii"),
                exit_code=exit_code, tests_run=int(counts[1]) if counts else None,
                assertions=int(counts[2]) if counts else None,
            )
        peak = None
        tool_version = None
        if mode == "static" and test_symbols:
            output = outcome.stdout + b"\n" + outcome.stderr
            peak = re.search(rb"(?m)^Peak memory: ([\d.]+) MB\r?$", output)
            version_line = re.search(rb"(?m)^PHPStan version: (\d+\.\d+\.\d+)\r?$", output)
            tool_version = version_line[1].decode("ascii") if version_line else None
        return ValidationCheck(
            kind=mode, status="passed", code="ok", files=files, exit_code=exit_code,
            tool_version=tool_version, peak_memory_mb=float(peak[1]) if peak else None,
        )
