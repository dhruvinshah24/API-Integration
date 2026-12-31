import hashlib
import json
from unittest.mock import Mock

import pytest

from app.core.errors import ConflictError
from app.db.models import ExecutionDelivery
from app.services.execution_git import BASELINE_REF, ExecutionGit
from app.services.local_delivery import build_local_update


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _delivery(
    path: str = "app/Client.php", *, added: bool = False
) -> tuple[ExecutionDelivery, Mock]:
    baseline, head = "a" * 40, "b" * 40
    original, replacement = b"before", b"after"
    git = Mock(spec=ExecutionGit)
    git.ref.side_effect = lambda ref: baseline if ref == BASELINE_REF else head
    git.tree.side_effect = [
        {"composer.json": "composer", **({} if added else {path: "before"})},
        {"composer.json": "composer", path: "after"},
    ]
    git.blob.side_effect = {"composer": b"{}", "before": original, "after": replacement}.__getitem__
    matrix = json.dumps({"files": [{
        "path": path, "status": "added" if added else "modified",
        "before_sha256": None if added else _sha(original), "after_sha256": _sha(replacement),
    }]}).encode()
    saved = ExecutionDelivery(
        baseline_commit=baseline, head_commit=head, final_diff=b"diff", diff_sha256=_sha(b"diff"),
        change_matrix=matrix, artifacts={"change-matrix.json": {"sha256": _sha(matrix)}},
    )
    return saved, git


def test_bundle_contains_exact_replacement_and_baseline_identity() -> None:
    saved, git = _delivery()
    bundle = build_local_update(saved, git).model_dump()
    assert bundle["composer_sha256"] == _sha(b"{}")
    assert bundle["head_commit"] == saved.head_commit
    assert bundle["files"] == [{
        "path": "app/Client.php", "before_sha256": _sha(b"before"),
        "after_sha256": _sha(b"after"), "content_base64": "YWZ0ZXI=",
    }]


@pytest.mark.parametrize(
    "path,added", [("database/migrations/Migrate.php", False), ("app/A.php", True)]
)
def test_bundle_rejects_migrations_and_new_files(path: str, added: bool) -> None:
    saved, git = _delivery(path, added=added)
    with pytest.raises(ConflictError, match="existing PHP"):
        build_local_update(saved, git)


def test_bundle_rejects_changed_artifact() -> None:
    saved, git = _delivery()
    saved.change_matrix += b" "
    with pytest.raises(ConflictError, match="integrity"):
        build_local_update(saved, git)
