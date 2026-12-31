"""Keep immutable validation receipts with the exact isolated step commit."""

from app.core.errors import ConflictError
from app.schemas.execution_validation import ExecutionValidationResult
from app.services.execution_git import ExecutionGit
from app.services.php_validation_sandbox import SCOPED_VALIDATION_POLICY

_REF_PREFIX = "refs/iap/validation/v3/"
_LEGACY_REF_PREFIX = "refs/iap/validation/v2/"
_PREVIOUS_SCOPED_REF_PREFIX = "refs/iap/validation/v4/"
_SCOPED_REF_PREFIX = f"refs/iap/validation/{SCOPED_VALIDATION_POLICY.version}/"
_REF_PREFIXES = (
    _LEGACY_REF_PREFIX, _REF_PREFIX, _PREVIOUS_SCOPED_REF_PREFIX, _SCOPED_REF_PREFIX
)


def validation_ref(commit: str, *, scoped_tests: bool = False) -> str:
    prefix = _SCOPED_REF_PREFIX if scoped_tests else _REF_PREFIX
    return f"{prefix}{commit}"


def _read_validation(git: ExecutionGit, ref: str, commit: str) -> ExecutionValidationResult | None:
    oid = git.ref(ref)
    if oid:
        result = ExecutionValidationResult.model_validate_json(git.blob(oid))
        if result.step_commit == commit:
            return result
    return None


def get_validation(
    git: ExecutionGit, commit: str, *, current_only: bool = False, scoped_tests: bool = False
) -> ExecutionValidationResult | None:
    if current_only:
        return _read_validation(git, validation_ref(commit, scoped_tests=scoped_tests), commit)
    for prefix in reversed(_REF_PREFIXES):
        if receipt := _read_validation(git, f"{prefix}{commit}", commit):
            return receipt
    return None


def list_validations(git: ExecutionGit) -> list[ExecutionValidationResult]:
    results = []
    for prefix in _REF_PREFIXES:
        refs = git.run("for-each-ref", "--format=%(refname)", prefix).splitlines()
        for ref in refs:
            commit = git.oid(ref.removeprefix(prefix.encode()))
            receipt = _read_validation(git, ref.decode("ascii"), commit)
            if receipt is None:
                raise ConflictError("An execution validation receipt could not be preserved.")
            results.append(receipt)
    return results


def record_validation(
    git: ExecutionGit, result: ExecutionValidationResult, *, scoped_tests: bool = False
) -> None:
    oid = git.oid(git.run("hash-object", "-w", "--stdin", data=result.model_dump_json().encode()))
    ref = validation_ref(result.step_commit, scoped_tests=scoped_tests)
    git.run(
        "update-ref",
        "--stdin",
        data=f"create {ref} {oid}\n".encode(),
    )
