"""Artifact checks must preserve patch integrity without exposing recognizable secrets."""

import pytest

from app.core.errors import ConflictError
from app.services.execution_artifacts import MAX_ARTIFACT_BYTES, _safe_download


@pytest.mark.parametrize(
    "patch_line",
    [
        b" Authorization: Bearer fixture.bearer-value\n",
        b"-Authorization: Bearer fixture.bearer-value\n",
    ],
)
def test_diff_context_and_removed_lines_are_screened(patch_line: bytes) -> None:
    with pytest.raises(ConflictError, match="recognizable sensitive content"):
        _safe_download(b"@@ -1,2 +1,2 @@\n" + patch_line)


def test_oversized_artifact_is_refused() -> None:
    with pytest.raises(ConflictError, match="exceeds the byte limit"):
        _safe_download(b"x" * (MAX_ARTIFACT_BYTES + 1))
