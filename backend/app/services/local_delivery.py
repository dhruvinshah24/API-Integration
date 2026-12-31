"""Read accepted, receipt-backed PHP replacements for a browser-selected local project."""

import base64
import hashlib
import json

from app.core.errors import ConflictError
from app.db.models import ExecutionDelivery
from app.schemas.execution_delivery import LocalFileReplacement, LocalUpdateResponse
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, ExecutionGit
from app.services.execution_patch import safe_php_path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_local_update(delivery: ExecutionDelivery, git: ExecutionGit) -> LocalUpdateResponse:
    baseline, head = delivery.baseline_commit, delivery.head_commit
    if git.ref(BASELINE_REF) != baseline or git.ref(EXECUTION_REF) != head:
        raise ConflictError("The retained Git workspace differs from the accepted delivery.")
    if _sha(delivery.final_diff) != delivery.diff_sha256 or _sha(
        delivery.change_matrix
    ) != delivery.artifacts["change-matrix.json"]["sha256"]:
        raise ConflictError("The accepted delivery artifacts failed their integrity checks.")
    before = git.tree(baseline)
    after = git.tree(head)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    entries = json.loads(delivery.change_matrix)["files"]
    if (
        not changed
        or len(entries) != len(changed)
        or changed != {item["path"] for item in entries}
        or "composer.json" not in before
    ):
        raise ConflictError("This delivery does not match a supported local PHP project update.")
    files = []
    size = 0
    for item in entries:
        path = item["path"]
        if (
            not safe_php_path(path)
            or path.lower().startswith("database/migrations/")
            or item["status"] != "modified"
            or path not in before
            or path not in after
        ):
            raise ConflictError("Local updates support changes to existing PHP files only.")
        original, replacement = git.blob(before[path]), git.blob(after[path])
        size += len(original) + len(replacement)
        if size > 2 * 1024 * 1024:
            raise ConflictError("The local update exceeds the supported size limit.")
        if (_sha(original), _sha(replacement)) != (item["before_sha256"], item["after_sha256"]):
            raise ConflictError("An accepted file does not match the saved change matrix.")
        files.append(LocalFileReplacement(
            path=path,
            before_sha256=item["before_sha256"],
            after_sha256=item["after_sha256"],
            content_base64=base64.b64encode(replacement).decode("ascii"),
        ))
    return LocalUpdateResponse(
        head_commit=head,
        diff_sha256=delivery.diff_sha256,
        composer_sha256=_sha(git.blob(before["composer.json"])),
        files=files,
    )
