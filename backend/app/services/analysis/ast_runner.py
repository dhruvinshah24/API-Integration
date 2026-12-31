"""Restricted Docker AST runner with streaming bounded stdout/stderr and strict cleanup."""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess  # noqa: S404  # nosec B404 - invokes vetted argument lists without shell=True
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from app.core.config import Settings
from app.schemas.capability_map import AstMethodCall, AstStaticCall, PhpAstScannerResult
from app.services.analysis.redaction import redact_php_evidence

logger = logging.getLogger(__name__)
_STREAM_CHUNK_BYTES = 16_384


class AstOutputLimitExceededError(Exception):
    """Raised immediately when parser stdout or stderr exceeds configured hard bounds."""


class AstRunnerValidationError(Exception):
    """Raised when parser output violates strict schema or references unsafe paths."""


class AstRunnerTransientError(Exception):
    """Raised when container runtime timeout or transient Docker failure occurs."""


@dataclass(frozen=True, slots=True)
class BoundedProcessResult:
    """Result captured cleanly by streaming chunked pipes without unbounded memory growth."""

    returncode: int
    stdout: bytes
    stderr: bytes


def run_bounded_subprocess(
    cmd: list[str],
    *,
    input_bytes: bytes | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout_seconds: float,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
    on_terminate: Callable[[], None] | None = None,
    abort_check: Callable[[], None] | None = None,
) -> BoundedProcessResult:
    """Execute a subprocess using concurrent streaming readers enforcing hard byte & time limits."""
    proc = subprocess.Popen(  # noqa: S603
        cmd,
        stdin=subprocess.DEVNULL if input_bytes is None else subprocess.PIPE,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,  # nosec B603 - non-shell argv execution only
    )

    state_lock = threading.Lock()
    limit_event = threading.Event()
    exceeded_info: list[tuple[str, int]] = []
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _terminate_child() -> None:
        if on_terminate is not None:
            try:
                on_terminate()
            except Exception as exc:  # pragma: no cover - defensive best-effort cleanup
                logger.warning("Failed external process terminate hook: %s", type(exc).__name__)
        with contextlib.suppress(OSError):
            proc.kill()

    def _drain_stream(
        pipe: object,
        *,
        stream_name: str,
        max_bytes: int,
        sink: list[bytes],
    ) -> None:
        read_fn = getattr(pipe, "read", None)
        if read_fn is None:
            return
        total = 0
        try:
            while not limit_event.is_set():
                chunk: bytes = read_fn(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    with state_lock:
                        if not limit_event.is_set():
                            exceeded_info.append((stream_name, max_bytes))
                            limit_event.set()
                    _terminate_child()
                    break
                sink.append(chunk)
        except OSError:
            pass

    write_errors: list[OSError] = []

    def _feed(data: bytes) -> None:
        # Write concurrently with both readers. A child can fill stdout before reading stdin.
        if proc.stdin is None:
            write_errors.append(OSError("No input pipe"))
            return
        try:
            with proc.stdin as stream:
                stream.write(data)
        except OSError as exc:
            write_errors.append(exc)

    writer = None
    if input_bytes is not None:
        writer = threading.Thread(target=_feed, args=(input_bytes,), daemon=True)
        writer.start()

    t_out = threading.Thread(
        target=_drain_stream,
        args=(proc.stdout,),
        kwargs={"stream_name": "stdout", "max_bytes": max_stdout_bytes, "sink": stdout_chunks},
        daemon=True,
    )
    t_err = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr,),
        kwargs={"stream_name": "stderr", "max_bytes": max_stderr_bytes, "sink": stderr_chunks},
        daemon=True,
    )
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if abort_check is not None:
                try:
                    abort_check()
                except Exception:
                    _terminate_child()
                    raise

            if limit_event.is_set():
                break

            rc = proc.poll()
            if rc is not None and not t_out.is_alive() and not t_err.is_alive():
                break

            if time.monotonic() >= deadline:
                _terminate_child()
                raise AstRunnerTransientError(
                    f"PHP AST parser container timed out after {timeout_seconds:.1f}s."
                )

            limit_event.wait(0.01 if input_bytes is not None else 0.05)
    finally:
        if proc.poll() is None:
            _terminate_child()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            _terminate_child()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        if writer is not None:
            writer.join(timeout=2.0)

    if exceeded_info:
        stream_name, cap = exceeded_info[0]
        raise AstOutputLimitExceededError(
            f"PHP AST parser {stream_name} exceeded maximum allowed bound ({cap} bytes)."
        )

    if write_errors and proc.returncode == 0:
        raise write_errors[0]
    if writer is not None and writer.is_alive():
        raise AstRunnerTransientError("Timed out writing process input.")

    return BoundedProcessResult(
        returncode=int(proc.returncode if proc.returncode is not None else -1),
        stdout=b"".join(stdout_chunks),
        stderr=b"".join(stderr_chunks),
    )


class PhpAstRunner(Protocol):
    """Protocol abstracting static PHP AST scanning across Docker and test runners."""

    def run_scan(
        self,
        *,
        snapshot_dir: Path,
        allowed_relative_paths: set[str],
        target_php_version: str,
        job_id: uuid.UUID,
        attempt: int,
        abort_check: Callable[[], None] | None = None,
    ) -> PhpAstScannerResult:
        """Scan sanitized PHP snapshot directory and return strictly validated AST output."""
        ...


def validate_ast_scanner_payload(
    raw_stdout: bytes,
    *,
    allowed_relative_paths: set[str],
) -> PhpAstScannerResult:
    """Strictly parse parser JSON and reject unknown or path-escaping file references."""
    try:
        decoded = raw_stdout.decode("utf-8")
        data = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AstRunnerValidationError(
            f"PHP AST parser returned invalid JSON ({type(exc).__name__})."
        ) from exc

    try:
        result = PhpAstScannerResult.model_validate(data)
    except ValidationError as exc:
        locs = ", ".join(
            ".".join(str(p) for p in err.get("loc", ()))
            for err in exc.errors()[:5]
        )
        raise AstRunnerValidationError(
            f"PHP AST parser JSON violated schema ({exc.error_count()} error(s) at: {locs})."
        ) from exc

    for item in result.files:
        if item.relative_path not in allowed_relative_paths:
            raise AstRunnerValidationError(
                f"PHP AST parser referenced unexpected file path: {item.relative_path!r}."
            )
        for site in item.callback_sites:
            value = site.value
            if (
                not 1 <= site.line <= item.line_count
                or any(not 1 <= g <= site.line for g in site.guards)
                or any(not 1 <= g < site.line for g in site.exit_lines)
                or any(not site.line < g <= item.line_count for g in site.throw_lines)
                or any(
                    line is not None and not 1 <= line <= item.line_count
                    for line in (site.return_line, site.return_reference)
                )
                or not site.line <= (site.end or site.line) <= item.line_count
                or (value and value.creation > (site.end or site.line))
                or (site.formal is None and not (site.member and site.receiver and value))
                or (site.arguments and site.position >= len(site.arguments))
            ):
                raise AstRunnerValidationError("Invalid callback source or argument bounds.")
        calls: list[AstMethodCall | AstStaticCall] = [*item.static_calls, *item.method_calls]
        for call in calls:
            outbound = call.outbound
            if outbound is None or outbound.flow is None:
                continue
            flow = outbound.flow
            if (
                not 1 <= call.line_start <= call.line_end <= item.line_count
                or any(
                    not 1 <= anchor.line_start <= anchor.line_end <= call.line_end
                    for anchor in flow.anchors()
                )
            ):
                raise AstRunnerValidationError("Invalid line bounds for outbound data flow.")
            headers = {header.lower() for header in outbound.headers}
            if set(flow.header_sources) != headers or (
                outbound.bearer and "authorization" not in headers
            ):
                raise AstRunnerValidationError("Outbound headers lack data-flow evidence.")
            if flow.target is not None:
                if (
                    flow.origin_certainty == "ambiguous"
                    or len(flow.alternatives) != 1
                    or flow.target != flow.alternatives[0].value
                    or outbound.target_config_key != flow.alternatives[0].config_key
                ):
                    raise AstRunnerValidationError("Outbound target lacks data-flow evidence.")
            elif outbound.target_config_key is not None or flow.origin_certainty == "definite":
                raise AstRunnerValidationError("Outbound origin is missing its data-flow target.")
            for guard in flow.payload_guards:
                top_level = guard.path.split(".", 1)[0].split("[", 1)[0]
                if top_level not in flow.payload_sources or any(
                    anchor.line_end > call.line_start for anchor in guard.anchors
                ):
                    raise AstRunnerValidationError("Outbound guard lacks a grounded payload field.")
    return result


class DockerPhpAstRunner:
    """Invoke pinned `iap-php-ast-parser` image with strict zero-network read-only sandbox."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @staticmethod
    def _container_name(job_id: uuid.UUID, attempt: int) -> str:
        return f"iap-ast-{job_id.hex[:12]}-{attempt}-{uuid.uuid4().hex[:6]}"

    def build_docker_command(
        self,
        *,
        snapshot_dir: Path,
        container_name: str,
        target_php_version: str,
    ) -> list[str]:
        """Construct non-shell Docker CLI invocation with strict least-privilege flags."""
        resolved_src = str(snapshot_dir.resolve())
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m",  # noqa: S108  # nosec B108 - container tmpfs flag only
            "--user",
            "65532:65532",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--memory=256m",
            "--memory-swap=256m",
            "--cpus=0.5",
            "--pids-limit=32",
            "--mount",
            f"type=bind,src={resolved_src},dst=/repo,readonly",
            self._settings.php_ast_image,
            "--repo=/repo",
            f"--target-php={target_php_version}",
            f"--max-files={self._settings.max_repo_extracted_files}",
            f"--max-file-bytes={self._settings.max_repo_single_file_bytes}",
            f"--max-records-per-file={self._settings.max_ast_records_per_file}",
            f"--max-records-total={self._settings.max_ast_records_total}",
            f"--max-output-bytes={self._settings.max_ast_output_bytes}",
        ]

    @staticmethod
    def _cleanup_container(container_name: str) -> None:
        """Best-effort container kill/removal guaranteeing no leaked Docker containers."""
        for subcmd in (("kill", container_name), ("rm", "-f", container_name)):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(  # noqa: S603
                    ["docker", *subcmd],  # noqa: S607  # nosec B607 - explicit docker binary name
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    check=False,
                    shell=False,  # nosec B603 - hardcoded cleanup argv without shell
                )

    def run_scan(
        self,
        *,
        snapshot_dir: Path,
        allowed_relative_paths: set[str],
        target_php_version: str,
        job_id: uuid.UUID,
        attempt: int,
        abort_check: Callable[[], None] | None = None,
    ) -> PhpAstScannerResult:
        return self.scan_batch(
            snapshot_dir=snapshot_dir, allowed_relative_paths=allowed_relative_paths,
            target_php_version=target_php_version, job_id=job_id, attempt=attempt,
            abort_check=abort_check,
        )

    def scan_batch(
        self, *, snapshot_dir: Path, allowed_relative_paths: set[str],
        target_php_version: str, job_id: uuid.UUID, attempt: int,
        abort_check: Callable[[], None] | None = None, start: int | None = None,
    ) -> PhpAstScannerResult:
        """Run restricted Docker AST scanner and validate bounded JSON output."""
        container_name = self._container_name(job_id, attempt)
        cmd = self.build_docker_command(
            snapshot_dir=snapshot_dir,
            container_name=container_name,
            target_php_version=target_php_version,
        )

        if start is not None:
            cmd.extend([f"--batch-start={start}", f"--batch-size={len(allowed_relative_paths)}"])
        try:
            proc_res = run_bounded_subprocess(
                cmd,
                timeout_seconds=self._settings.repo_parse_timeout_seconds,
                max_stdout_bytes=self._settings.max_ast_output_bytes,
                max_stderr_bytes=self._settings.max_ast_stderr_bytes,
                on_terminate=lambda: self._cleanup_container(container_name),
                abort_check=abort_check,
            )
        except OSError as exc:
            raise AstRunnerTransientError(
                f"Failed to invoke Docker runtime for PHP AST parser: {exc}"
            ) from exc
        finally:
            self._cleanup_container(container_name)

        stderr_text = redact_php_evidence(
            proc_res.stderr.decode("utf-8", errors="replace").strip(),
            max_length=300,
        ) or ""
        if proc_res.returncode == 4:
            # Explicit output-limit exit status from parse_repo.php
            raise AstOutputLimitExceededError(
                stderr_text or "PHP AST parser output size exceeded configured limit."
            )
        if proc_res.returncode != 0:
            lowered = stderr_text.lower()
            transient_markers = (
                "cannot connect to the docker daemon",
                "is the docker daemon running",
                "error during connect",
                "unable to find image",
                "context deadline exceeded",
                "timeout",
            )
            if any(m in lowered for m in transient_markers) or proc_res.returncode in {
                125,
                126,
                127,
            }:
                raise AstRunnerTransientError(
                    f"Docker AST runner failed (exit {proc_res.returncode}): {stderr_text}"
                )
            raise AstRunnerValidationError(
                f"PHP AST parser exited with status {proc_res.returncode}: {stderr_text}"
            )

        return validate_ast_scanner_payload(
            proc_res.stdout,
            allowed_relative_paths=allowed_relative_paths,
        )
