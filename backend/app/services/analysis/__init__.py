"""PHP repository static analysis, AST runners, framework adapters, and CapabilityMap builder."""

from app.services.analysis.adapters import (
    BasePhpFrameworkAdapter,
    FrameworkAdapterRegistry,
    GenericPhpAdapter,
    LaravelAdapter,
    SymfonyAdapter,
    detect_primary_framework_candidate,
    select_framework_adapter,
)
from app.services.analysis.ast_runner import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    DockerPhpAstRunner,
    PhpAstRunner,
    run_bounded_subprocess,
    validate_ast_scanner_payload,
)
from app.services.analysis.composer_inspector import (
    ComposerInspectionResult,
    inspect_composer_manifest,
)
from app.services.analysis.config_inspector import (
    StaticConfigInspectionResult,
    inspect_static_config_files,
)
from app.services.analysis.redaction import is_sensitive_identifier, redact_php_evidence

__all__ = [
    "AstOutputLimitExceededError",
    "AstRunnerTransientError",
    "AstRunnerValidationError",
    "BasePhpFrameworkAdapter",
    "ComposerInspectionResult",
    "DockerPhpAstRunner",
    "FrameworkAdapterRegistry",
    "GenericPhpAdapter",
    "LaravelAdapter",
    "PhpAstRunner",
    "StaticConfigInspectionResult",
    "SymfonyAdapter",
    "detect_primary_framework_candidate",
    "inspect_composer_manifest",
    "inspect_static_config_files",
    "is_sensitive_identifier",
    "redact_php_evidence",
    "run_bounded_subprocess",
    "select_framework_adapter",
    "validate_ast_scanner_payload",
]
