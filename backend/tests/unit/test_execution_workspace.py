"""Isolated snapshot confinement and lifecycle transition regressions."""

import io
import stat
import uuid
import zipfile
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationDomainError
from app.db.models import ExecutionRun
from app.services.execution import finish_initialization
from app.services.execution_workspace import initialize_workspace


@pytest.mark.parametrize(
    ("path", "mode"),
    [
        ("../escape.php", stat.S_IFREG),
        ("C:/outside.php", stat.S_IFREG),
        ("link.php", stat.S_IFLNK),
        ("device.php", stat.S_IFIFO),
        ("file.php:hidden", stat.S_IFREG),
        ("NUL.php", stat.S_IFREG),
        (".git./config.php", stat.S_IFREG),
    ],
)
def test_unsafe_archive_cleans_only_its_run(tmp_path: Path, path: str, mode: int) -> None:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("entry.php", b"<?php")
        unsafe = zipfile.ZipInfo(path)
        unsafe.create_system = 3
        unsafe.external_attr = (mode | 0o644) << 16
        archive.writestr(unsafe, b"unsafe")
    workspace_id, run_id = uuid.uuid4(), uuid.uuid4()
    parent = tmp_path / "workspaces" / str(workspace_id) / "executions"
    parent.mkdir(parents=True)
    sentinel = parent / "other-run"
    sentinel.write_bytes(b"preserve")
    with (
        pytest.raises(ValidationDomainError),
        initialize_workspace(
            Settings(storage_root=tmp_path),
            workspace_id=workspace_id,
            run_id=run_id,
            raw=packed.getvalue(),
            paths=["entry.php"],
        ),
    ):
        pytest.fail("Unsafe source was handed to the caller.")
    assert list(parent.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"preserve"


def test_execution_initialization_is_a_one_way_transition() -> None:
    success = ExecutionRun(status="initializing")
    finish_initialization(success)
    assert success.status == "initialized" and success.failure_code is None
    with pytest.raises(ConflictError):
        finish_initialization(success, failure_code="error")

    failed = ExecutionRun(status="initializing")
    finish_initialization(failed, failure_code="error")
    assert failed.status == "failed" and failed.failure_code == "error"
    with pytest.raises(ConflictError):
        finish_initialization(failed)
