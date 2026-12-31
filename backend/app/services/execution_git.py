"""Local Git object storage and atomic ref publication for approved execution snapshots."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.core.errors import ConflictError
from app.services.analysis.ast_runner import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    run_bounded_subprocess,
)
from app.services.execution_workspace import inspect_execution_archive

BASELINE_REF = "refs/heads/baseline"
EXECUTION_REF = "refs/heads/execution"
_OBJECT_ID = re.compile(r"^[0-9a-f]{40}$")


class ExecutionGit:
    """Use managed bare repositories so archive attributes never run through Git filters."""

    def __init__(self, directory: Path) -> None:
        git = shutil.which("git")
        if not git:
            raise ConflictError("Git is required for isolated patch processing.")
        self.binary = str(Path(git).resolve(strict=True))
        self.directory = directory
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("GIT_", "PROMPT"))
        }
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_NAME="IAP Execution",
            GIT_AUTHOR_EMAIL="execution@local.invalid",
            GIT_COMMITTER_NAME="IAP Execution",
            GIT_COMMITTER_EMAIL="execution@local.invalid",
        )

    def run(
        self, *args: str, data: bytes = b"", index: Path | None = None, missing_ok: bool = False
    ) -> bytes:
        env = self.env.copy()
        if index is not None:
            env["GIT_INDEX_FILE"] = index.relative_to(self.directory).as_posix()
        try:
            completed = run_bounded_subprocess(
                [
                    self.binary,
                    "--git-dir=.",
                    "-c",
                    "gc.auto=0",
                    "-c",
                    "maintenance.auto=false",
                    "-c",
                    "core.longpaths=true",
                    "-c",
                    "protocol.file.allow=never",
                    *args,
                ],
                cwd=self.directory,
                env=env,
                input_bytes=data,
                max_stdout_bytes=128 * 1024 * 1024,
                max_stderr_bytes=64 * 1024,
                timeout_seconds=30,
            )
        except (OSError, AstOutputLimitExceededError, AstRunnerTransientError) as exc:
            raise ConflictError("Isolated Git operation could not be completed.") from exc
        if completed.returncode != 0:
            if missing_ok and completed.returncode == 1:
                return b""
            raise ConflictError("Isolated Git operation was rejected.")
        return completed.stdout

    @staticmethod
    def oid(raw: bytes) -> str:
        value = raw.decode("ascii").strip()
        if not _OBJECT_ID.fullmatch(value):
            raise ConflictError("Isolated Git returned an invalid object identity.")
        return value

    def ref(self, ref: str) -> str | None:
        raw = self.run("rev-parse", "--verify", "--quiet", ref, missing_ok=True)
        return self.oid(raw) if raw else None

    def tree(self, commit: str) -> dict[str, str]:
        entries = {}
        for row in self.run("ls-tree", "-rz", commit).split(b"\0"):
            if not row:
                continue
            header, path = row.split(b"\t", 1)
            mode, kind, oid = header.split(b" ")
            if mode != b"100644" or kind != b"blob":
                raise ConflictError("Isolated Git tree has an unsupported entry.")
            entries[path.decode("utf-8")] = self.oid(oid)
        return entries

    def blob(self, oid: str) -> bytes:
        return self.run("cat-file", "blob", oid)

    def commit(self, files: dict[str, bytes], *, message: bytes, parent: str | None = None) -> str:
        with tempfile.TemporaryDirectory(prefix=".index-", dir=self.directory) as tmp:
            index = Path(tmp) / "index"
            if parent:
                self.run("read-tree", parent, index=index)
            records = bytearray()
            for path, data in sorted(files.items()):
                oid = self.oid(self.run("hash-object", "-w", "--stdin", data=data))
                records.extend(f"100644 {oid}\t{path}\0".encode())
            self.run("update-index", "-z", "--index-info", data=bytes(records), index=index)
            tree = self.oid(self.run("write-tree", index=index))
            options = ("-p", parent) if parent else ()
            return self.oid(self.run("commit-tree", tree, *options, data=message))

    def publish_step(self, step_ref: str, before: str, after: str, *, repair: bool = False) -> None:
        step_update = (
            f"update {step_ref} {after} {before}" if repair else f"create {step_ref} {after}"
        )
        self.run(
            "update-ref",
            "--stdin",
            data=f"update {EXECUTION_REF} {after} {before}\n{step_update}\n".encode(),
        )

    def parent(self, commit: str) -> str:
        row = self.run("rev-list", "--parents", "-n", "1", commit).split()
        if len(row) != 2 or self.oid(row[0]) != commit:
            raise ConflictError("The step commit must have exactly one parent.")
        return self.oid(row[1])


def open_execution_git(
    settings: Settings, root: Path, raw: bytes, paths: list[str]
) -> ExecutionGit:
    target = root / "git"
    if target.resolve() != target or (target.exists() and not target.is_dir()):
        raise ConflictError("Isolated Git directory is invalid.")
    message = f"IAP approved snapshot {hashlib.sha256(raw).hexdigest()}\n".encode()
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix=".baseline-", dir=root) as tmp:
            isolated = Path(tmp)
            source = isolated / "source"
            inspect_execution_archive(settings, raw, paths=paths, extract_dir=source)
            staged = ExecutionGit(isolated / "git")
            staged.directory.mkdir()
            staged.run(
                "init",
                "--bare",
                "--template=",
                "--object-format=sha1",
                "--initial-branch=execution",
            )
            commit = staged.commit(
                {path: (source / path).read_bytes() for path in paths},
                message=message,
            )
            staged.run("update-ref", BASELINE_REF, commit)
            staged.run("update-ref", EXECUTION_REF, commit)
            staged.directory.rename(target)
    git = ExecutionGit(target)
    baseline = git.ref(BASELINE_REF)
    if not baseline or git.run("show", "-s", "--format=%B", baseline).strip() != message.strip():
        raise ConflictError("The Git baseline does not match the approved snapshot.")
    return git
