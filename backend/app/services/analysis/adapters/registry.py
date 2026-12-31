"""Evidence-based PHP framework detection and adapter selection registry."""

from __future__ import annotations

from app.schemas.capability_map import PhpAstScannerResult, is_phpunit_test_path
from app.services.analysis.adapters.base import BasePhpFrameworkAdapter
from app.services.analysis.adapters.generic_php import GenericPhpAdapter
from app.services.analysis.adapters.laravel import LaravelAdapter
from app.services.analysis.adapters.symfony import SymfonyAdapter
from app.services.analysis.composer_inspector import ComposerInspectionResult
from app.services.analysis.config_inspector import StaticConfigInspectionResult


def detect_primary_framework_candidate(
    *,
    ast_result: PhpAstScannerResult,
    composer: ComposerInspectionResult,
    config_result: StaticConfigInspectionResult | None = None,
) -> str:
    """Conservatively classify repository framework from Composer, AST imports, and layout."""
    pkg_names = {pkg.name.lower() for pkg in composer.packages}

    laravel_score = 0
    symfony_score = 0

    # 1. Explicit Composer package declarations (strongest documented evidence)
    if "laravel/framework" in pkg_names or "laravel/lumen-framework" in pkg_names:
        laravel_score += 4
    if "symfony/framework-bundle" in pkg_names:
        symfony_score += 4
    elif (
        "symfony/routing" in pkg_names
        and ("symfony/http-kernel" in pkg_names or "symfony/security-bundle" in pkg_names)
    ):
        symfony_score += 3

    # 2. Structural AST imports & base classes (require framework-specific namespace pairs)
    illuminate_signals: set[str] = set()
    symfony_signals: set[str] = set()
    files = [f for f in ast_result.files if not is_phpunit_test_path(f.relative_path)]
    rel_paths = {f.relative_path.lower() for f in files}

    for f in files:
        for imp in f.use_imports:
            fqn_low = imp.fqn.lstrip("\\").lower()
            if fqn_low.startswith(
                (
                    "illuminate\\support\\facades\\route",
                    "illuminate\\foundation\\http\\formrequest",
                    "illuminate\\database\\eloquent\\model",
                    "illuminate\\support\\facades\\http",
                    "illuminate\\support\\serviceprovider",
                    "illuminate\\routing\\controller",
                )
            ):
                illuminate_signals.add(fqn_low.split("\\")[1])
            elif fqn_low.startswith(
                (
                    "symfony\\bundle\\frameworkbundle\\controller\\abstractcontroller",
                    "symfony\\component\\routing\\attribute\\route",
                    "symfony\\component\\routing\\annotation\\route",
                    "symfony\\component\\security\\http\\attribute\\isgranted",
                    "symfony\\component\\security\\http\\authenticator\\",
                    "symfony\\component\\httpkernel\\",
                )
            ):
                symfony_signals.add(fqn_low.split("\\")[1])

        for decl in f.declarations:
            ext_low = (decl.extends or "").lstrip("\\").lower()
            if ext_low.startswith("illuminate\\") and any(
                k in ext_low for k in ("model", "formrequest", "serviceprovider", "controller")
            ):
                illuminate_signals.add("extends")
            elif ext_low.endswith("abstractcontroller") or ext_low.endswith(
                "serviceentityrepository"
            ):
                symfony_signals.add("extends")

    # Require multiple distinct framework AST signals OR Composer evidence before selecting
    if len(illuminate_signals) >= 2 or (
        len(illuminate_signals) == 1
        and any(p in rel_paths for p in ("routes/api.php", "routes/web.php", "bootstrap/app.php"))
    ):
        laravel_score += 2

    if len(symfony_signals) >= 2 or (
        len(symfony_signals) == 1
        and (
            bool(config_result and (config_result.sym_access_controls or config_result.routes))
            or any(p.startswith("src/controller/") for p in rel_paths)
        )
    ):
        symfony_score += 2

    if laravel_score >= 2 and laravel_score > symfony_score:
        return "laravel"
    if symfony_score >= 2 and symfony_score > laravel_score:
        return "symfony"
    return "generic_php"


class FrameworkAdapterRegistry:
    """Registry mapping detected framework identifiers to concrete adapters."""

    def __init__(self) -> None:
        self._adapters: dict[str, BasePhpFrameworkAdapter] = {
            "generic_php": GenericPhpAdapter(),
            "laravel": LaravelAdapter(),
            "symfony": SymfonyAdapter(),
        }

    def get(self, name: str) -> BasePhpFrameworkAdapter:
        return self._adapters.get(name, self._adapters["generic_php"])

    def select(
        self,
        *,
        ast_result: PhpAstScannerResult,
        composer: ComposerInspectionResult,
        config_result: StaticConfigInspectionResult | None = None,
    ) -> BasePhpFrameworkAdapter:
        """Select the best evidence-supported adapter cleanly, falling back to generic_php."""
        candidate = detect_primary_framework_candidate(
            ast_result=ast_result,
            composer=composer,
            config_result=config_result,
        )
        return self.get(candidate)


def select_framework_adapter(
    *,
    ast_result: PhpAstScannerResult,
    composer: ComposerInspectionResult,
    config_result: StaticConfigInspectionResult | None = None,
) -> BasePhpFrameworkAdapter:
    """Convenience entrypoint selecting LaravelAdapter, SymfonyAdapter, or GenericPhpAdapter."""
    return FrameworkAdapterRegistry().select(
        ast_result=ast_result,
        composer=composer,
        config_result=config_result,
    )
