"""Static `composer.json` reader and PHP target-version compatibility resolver."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from app.schemas.capability_map import CodeEvidenceRef, ComposerPackageRef

PhpVersionResolutionStatus = Literal[
    "exact",
    "range_resolved",
    "missing",
    "ambiguous",
    "unsupported",
]

# Supported `nikic/php-parser` v5 target minor versions
_SUPPORTED_VERSIONS: dict[int, tuple[int, ...]] = {
    7: (0, 1, 2, 3, 4),
    8: (0, 1, 2, 3, 4),
}
_NEWEST_IN_MAJOR: dict[int, str] = {7: "7.4", 8: "8.4"}
_VER_TOKEN_RE = re.compile(r"([~^>=<]*)\s*v?(\d+)(?:\.(\d+|\*))?(?:\.(\d+|\*))?")
_HYPHEN_RANGE_RE = re.compile(
    r"^v?(\d+)\.(\d+)(?:\.(?:\d+|\*))?\s*-\s*v?(\d+)\.(\d+)(?:\.(?:\d+|\*))?$"
)
_DISJUNCTION_RE = re.compile(r"\|\||\|")


@dataclass(frozen=True, slots=True)
class ComposerInspectionResult:
    """Static summary extracted from composer.json without executing Composer."""

    declared_php_constraint: str | None
    parser_target_version: str
    resolution_status: PhpVersionResolutionStatus
    limitation_note: str | None
    packages: list[ComposerPackageRef] = field(default_factory=list)
    php_evidence: list[CodeEvidenceRef] = field(default_factory=list)
    package_evidence: dict[str, CodeEvidenceRef] = field(default_factory=dict)


def _locate_json_key_line(raw_text: str, key: str) -> int:
    """Find deterministic 1-based line number of a key inside composer.json."""
    needle = f'"{key}"'
    for idx, line in enumerate(raw_text.splitlines(), start=1):
        if needle in line:
            return idx
    return 1


def _resolve_php_constraint(
    raw_constraint: str | None,
) -> tuple[str, PhpVersionResolutionStatus, str | None]:
    """Resolve `composer.json` PHP constraint into `(target_version, status, note)`."""
    if raw_constraint is None or not raw_constraint.strip():
        return (
            "newest",
            "missing",
            "No PHP version constraint declared in composer.json; "
            "parsed with newest supported PHP target.",
        )

    cleaned = raw_constraint.strip()
    if _DISJUNCTION_RE.search(cleaned):
        # e.g. "^7.4 || ^8.1" -> parse with newest supported and record ambiguity
        return (
            "newest",
            "ambiguous",
            f"Multi-branch PHP constraint ({cleaned!r}) spans multiple versions; "
            "parsed with newest supported target.",
        )

    hyphen_match = _HYPHEN_RANGE_RE.match(cleaned)
    if hyphen_match:
        maj1, min1, maj2, min2 = (int(x) for x in hyphen_match.groups())
        if maj1 != maj2:
            return (
                "newest",
                "ambiguous",
                f"Multi-major PHP constraint ({cleaned!r}); parsed with newest supported target.",
            )
        if maj2 not in _SUPPORTED_VERSIONS or min2 not in _SUPPORTED_VERSIONS[maj2]:
            return (
                "newest",
                "unsupported",
                f"Declared PHP constraint ({cleaned!r}) is outside supported 7.0-8.4 range; "
                "parsed with newest supported target.",
            )
        return f"{maj2}.{min2}", "range_resolved", None

    matches = _VER_TOKEN_RE.findall(cleaned)
    if not matches:
        return (
            "newest",
            "ambiguous",
            f"Unrecognized PHP version constraint ({cleaned!r}); "
            "parsed with newest supported target.",
        )

    # Reject multi-major composite constraints; resolve single-major upper bounds (e.g. >=8.0 <8.3)
    if len(matches) > 1:
        majors = {int(m[1]) for m in matches}
        if len(majors) > 1:
            return (
                "newest",
                "ambiguous",
                f"Multi-major PHP constraint ({cleaned!r}); parsed with newest supported target.",
            )
        single_major = next(iter(majors))
        if single_major not in _SUPPORTED_VERSIONS:
            return (
                "newest",
                "unsupported",
                f"Declared PHP constraint ({cleaned!r}) is outside supported 7.0-8.4 range; "
                "parsed with newest supported target.",
            )
        upper_cap: int | None = None
        for tok_op, _maj_s, tok_min_s, _tok_patch in matches:
            tok_min = (
                _SUPPORTED_VERSIONS[single_major][-1] if tok_min_s in {"", "*"} else int(tok_min_s)
            )
            if tok_op == "<":
                cap = tok_min - 1
                upper_cap = cap if upper_cap is None else min(upper_cap, cap)
            elif tok_op == "<=":
                upper_cap = tok_min if upper_cap is None else min(upper_cap, tok_min)
        if upper_cap is not None:
            valid_minors = [m for m in _SUPPORTED_VERSIONS[single_major] if m <= upper_cap]
            if not valid_minors:
                return (
                    "newest",
                    "unsupported",
                    f"Declared PHP constraint ({cleaned!r}) has no supported minor version.",
                )
            return f"{single_major}.{valid_minors[-1]}", "range_resolved", None

    op, major_str, minor_str, _patch = matches[0]
    major = int(major_str)
    if major not in _SUPPORTED_VERSIONS:
        return (
            "newest",
            "unsupported",
            f"Declared PHP constraint ({cleaned!r}) is outside supported 7.0-8.4 range; "
            "parsed with newest supported target.",
        )

    minor_wildcard = minor_str in {"", "*"}
    minor = _SUPPORTED_VERSIONS[major][-1] if minor_wildcard else int(minor_str)
    if minor not in _SUPPORTED_VERSIONS[major]:
        return (
            "newest",
            "unsupported",
            f"Declared PHP minor version ({major}.{minor}) is unsupported; "
            "parsed with newest supported target.",
        )

    if op in {"<", "<="}:
        cap = minor - 1 if op == "<" else minor
        valid_minors = [m for m in _SUPPORTED_VERSIONS[major] if m <= cap]
        if not valid_minors:
            return (
                "newest",
                "unsupported",
                f"Declared PHP constraint ({cleaned!r}) is below supported {major}.0.",
            )
        return f"{major}.{valid_minors[-1]}", "range_resolved", None

    # Exact minor pin: "8.1.*", "8.1.2", "~8.1.0", "=8.1.0"
    if (
        cleaned.startswith(("=", "~"))
        or (not op and not minor_wildcard)
        or (not op and minor_str != "*" and "." in cleaned)
        or (op == "" and minor_wildcard is False)
        or ("*" in cleaned and major == 7)
        or ("*" in cleaned and "." in cleaned)
    ):
        if op in {"^", ">=", ">"}:
            target = _NEWEST_IN_MAJOR[major]
            return target, "range_resolved", None
        return f"{major}.{minor}", "exact", None

    if op in {"^", ">=", ">"}:
        # e.g. ^7.4 allows 7.4..7.4; ^8.1 allows 8.1..8.4
        target = _NEWEST_IN_MAJOR[major]
        return target, "range_resolved", None

    return (
        "newest",
        "ambiguous",
        f"Constraint ({cleaned!r}) did not map to one minor version; "
        "parsed with newest supported target.",
    )


def inspect_composer_manifest(
    snapshot_dir: Path,
    *,
    repo_source_id: str,
    evidence_prefix: str = ".",
    max_manifest_bytes: int = 512_000,
) -> ComposerInspectionResult:
    """Inspect `composer.json` safely as static JSON (never executing Composer)."""
    composer_path = snapshot_dir / "composer.json"
    if not composer_path.exists() or composer_path.is_symlink() or not composer_path.is_file():
        php_ver_file = snapshot_dir / ".php-version"
        if php_ver_file.exists() and not php_ver_file.is_symlink() and php_ver_file.is_file():
            raw_ver = (
                php_ver_file.read_text(encoding="utf-8", errors="replace")
                .strip()
                .splitlines()[0]
                .strip()
            )
            target, status, note = _resolve_php_constraint(raw_ver)
            ev = [
                CodeEvidenceRef(
                    repo_source_id=repo_source_id,
                    file_path=(Path(evidence_prefix) / ".php-version").as_posix(),
                    line_start=1,
                    line_end=1,
                    symbol_name=".php-version",
                    extraction_method="composer_manifest",
                    confidence="documented",
                    excerpt=raw_ver[:60],
                )
            ]
            return ComposerInspectionResult(
                declared_php_constraint=raw_ver,
                parser_target_version=target,
                resolution_status=status,
                limitation_note=note,
                php_evidence=ev,
            )
        target, status, note = _resolve_php_constraint(None)
        return ComposerInspectionResult(
            declared_php_constraint=None,
            parser_target_version=target,
            resolution_status=status,
            limitation_note=note,
        )

    raw_bytes = composer_path.read_bytes()
    if len(raw_bytes) > max_manifest_bytes:
        return ComposerInspectionResult(
            declared_php_constraint=None,
            parser_target_version="newest",
            resolution_status="ambiguous",
            limitation_note=(
                "composer.json exceeded static manifest byte limit; skipped static parsing."
            ),
        )

    raw_text = raw_bytes.decode("utf-8-sig", errors="replace")
    try:
        data = json.loads(raw_text)
    except ValueError:
        return ComposerInspectionResult(
            declared_php_constraint=None,
            parser_target_version="newest",
            resolution_status="ambiguous",
            limitation_note=(
                "composer.json contains invalid JSON; fell back to newest supported PHP target."
            ),
        )

    if not isinstance(data, dict):
        target, status, note = _resolve_php_constraint(None)
        return ComposerInspectionResult(
            declared_php_constraint=None,
            parser_target_version=target,
            resolution_status=status,
            limitation_note=note,
        )

    require_raw = data.get("require")
    require: dict[object, object] = require_raw if isinstance(require_raw, dict) else {}
    require_dev_raw = data.get("require-dev")
    require_dev: dict[object, object] = require_dev_raw if isinstance(require_dev_raw, dict) else {}
    config_raw = data.get("config")
    platform_raw = config_raw.get("platform") if isinstance(config_raw, dict) else None
    platform: dict[object, object] = platform_raw if isinstance(platform_raw, dict) else {}

    declared_php_val = require.get("php")
    declared_php: str | None = declared_php_val if isinstance(declared_php_val, str) else None
    if declared_php is None:
        plat_php = platform.get("php")
        declared_php = plat_php if isinstance(plat_php, str) else None

    target_ver, res_status, limitation_note = _resolve_php_constraint(declared_php)
    php_ev: list[CodeEvidenceRef] = []
    if declared_php is not None:
        line_no = _locate_json_key_line(raw_text, "php")
        php_ev.append(
            CodeEvidenceRef(
                repo_source_id=repo_source_id,
                file_path=(Path(evidence_prefix) / "composer.json").as_posix(),
                line_start=line_no,
                line_end=line_no,
                symbol_name="require.php",
                extraction_method="composer_manifest",
                confidence="documented",
                excerpt=f'"php": "{declared_php[:120]}"',
            )
        )

    packages: list[ComposerPackageRef] = []
    pkg_ev: dict[str, CodeEvidenceRef] = {}
    sections: tuple[tuple[Literal["require", "require-dev"], dict[object, object]], ...] = (
        ("require", require),
        ("require-dev", require_dev),
    )
    for section_name, section_map in sections:
        for pkg_name, pkg_ver in sorted(section_map.items(), key=lambda kv: str(kv[0])):
            if str(pkg_name) == "php" or not isinstance(pkg_ver, str):
                continue
            packages.append(
                ComposerPackageRef(
                    name=str(pkg_name),
                    version_constraint=pkg_ver,
                    section=section_name,
                )
            )
            line_no = _locate_json_key_line(raw_text, str(pkg_name))
            pkg_ev[str(pkg_name)] = CodeEvidenceRef(
                repo_source_id=repo_source_id,
                file_path=(Path(evidence_prefix) / "composer.json").as_posix(),
                line_start=line_no,
                line_end=line_no,
                symbol_name=str(pkg_name),
                extraction_method="composer_manifest",
                confidence="documented",
                excerpt=f'"{pkg_name}": "{pkg_ver[:120]}"',
            )

    return ComposerInspectionResult(
        declared_php_constraint=declared_php,
        parser_target_version=target_ver,
        resolution_status=res_status,
        limitation_note=limitation_note,
        packages=packages,
        php_evidence=php_ev,
        package_evidence=pkg_ev,
    )
