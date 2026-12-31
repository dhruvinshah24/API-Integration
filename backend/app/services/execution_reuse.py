"""Conservative reuse findings from grounded requirements and current PHP symbols."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap
from app.schemas.planning import GapItem
from app.schemas.structured_patch import ReuseFinding
from app.services.execution_git import ExecutionGit
from app.services.planning.requirement_extractor import normalize_api_path

_PHP_NON_CODE = re.compile(
    r"""(?s)/\*.*?\*/|//[^\n]*|\#[^\n]*|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|"""
    r"""`(?:\\.|[^`\\])*`|<<<.*"""
)
_VERSION_SEGMENT = re.compile(r"^v[0-9]+(?:\.[0-9]+)*$")


def _symbol_exists(source: bytes, symbol: str) -> bool:
    owner, delimiter, method = symbol.rpartition("::")
    identifier = method if delimiter else symbol.rsplit("\\", 1)[-1]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
        return False
    code = _PHP_NON_CODE.sub(" ", source.decode("utf-8", errors="replace"))
    if delimiter:
        namespace, _, cls = owner.lstrip("\\").rpartition("\\")
        namespaces = re.findall(r"\bnamespace\s+([\w\\]+)\s*[;{]", code)
        classes = re.findall(r"\bclass\s+(\w+)\b", code, re.IGNORECASE)
        return bool(
            [value.casefold() for value in namespaces]
            == ([namespace.casefold()] if namespace else [])
            and [value.casefold() for value in classes] == [cls.casefold()]
            and re.search(rf"\bfunction\s+{identifier}\s*\(", code, re.IGNORECASE)
        )
    return bool(re.search(rf"\b(?:class|function)\s+{identifier}\b", code, re.IGNORECASE))


def _origin(value: str) -> tuple[str, str] | None:
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    return (
        (url.scheme, url.netloc.lower()) if url.scheme in {"http", "https"} and url.netloc else None
    )


def _family(path: str) -> str | None:
    return next(
        (part for part in path.split("/") if part and not _VERSION_SEGMENT.fullmatch(part)), None
    )


def analyze_reuse(
    git: ExecutionGit,
    tree: dict[str, str],
    cap: CapabilityMap,
    requirements: list[GapItem],
    documented_origins: list[str],
    *,
    baseline_tree: dict[str, str],
) -> list[ReuseFinding]:
    def evidence_is_current(path: str) -> bool:
        return path in tree and tree[path] == baseline_tree.get(path)

    origins = {_origin(url) for url in documented_origins} - {None}
    configured_defaults: dict[str, set[tuple[str, str]]] = {}
    for config in cap.config_references:
        if config.declared_url_default:
            configured_defaults.setdefault(config.config_key, set()).add(
                (config.source_file, config.declared_url_default)
            )
    config_origins = {}
    for key, defaults in configured_defaults.items():
        if len(defaults) == 1:
            ((source, default),) = defaults
            if evidence_is_current(source):
                config_origins[key] = _origin(default)
    findings: dict[tuple[str, str, str, str], ReuseFinding] = {}
    symbols: dict[tuple[str, str], bool] = {}
    for requirement in requirements:
        fact = requirement.service_spec_fact
        path = fact.details_json.get("path") or fact.details_json.get("norm_path")
        if isinstance(path, str) and path.startswith("/") and path != "/":
            target, _ = normalize_api_path(path)
            for call in cap.external_http_clients:
                url = call.target_url_or_expr or ""
                origin = _origin(url) or config_origins.get(call.target_config_key or "")
                if origin not in origins:
                    continue
                observed, _ = normalize_api_path(url.removeprefix("{dyn}"))
                family = _family(target)
                same_family = observed == target or (
                    family is not None and _family(observed) == family
                )
                # A surviving declaration cannot attest to behavior in an edited evidence file.
                if (
                    same_family
                    and call.caller_symbol
                    and all(evidence_is_current(evidence.file_path) for evidence in call.evidence)
                ):
                    for evidence in call.evidence:
                        _add_finding(
                            git,
                            tree,
                            symbols,
                            findings,
                            "extend_existing",
                            evidence.file_path,
                            call.caller_symbol,
                            requirement.requirement_id,
                        )
        for match in requirement.matched_capabilities:
            if match.capability_section not in {"auth_and_middleware", "responses_and_errors"}:
                continue
            for evidence in requirement.code_evidence:
                if (
                    evidence.symbol_name
                    and evidence.symbol_name == match.symbol_or_path
                    and evidence_is_current(evidence.file_path)
                ):
                    _add_finding(
                        git,
                        tree,
                        symbols,
                        findings,
                        "reuse_utility",
                        evidence.file_path,
                        evidence.symbol_name,
                        requirement.requirement_id,
                    )
    return list(findings.values())


def _add_finding(
    git: ExecutionGit,
    tree: dict[str, str],
    symbols: dict[tuple[str, str], bool],
    findings: dict[tuple[str, str, str, str], ReuseFinding],
    action: str,
    path: str,
    symbol: str,
    requirement_id: str,
) -> None:
    key = (path, symbol)
    if path not in tree or not path.lower().endswith(".php"):
        return
    if key not in symbols:
        symbols[key] = _symbol_exists(git.blob(tree[path]), symbol)
    if symbols[key]:
        finding = ReuseFinding.model_validate(
            {
                "action": action,
                "file_path": path,
                "symbol": symbol,
                "requirement_id": requirement_id,
            }
        )
        findings[action, path, symbol, requirement_id] = finding
