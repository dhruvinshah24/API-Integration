"""Safe static inspector for YAML, JSON, XML, and .htaccess repository config files."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.schemas.capability_map import (
    AuthMiddlewareCapability,
    CodeEvidenceRef,
    CodeRouteCapability,
    ConfigReferenceCapability,
)
from app.services.analysis.redaction import is_sensitive_identifier, redact_php_evidence

_ENV_PLACEHOLDER_RE = re.compile(r"%env\((?:[A-Za-z0-9_]+:)?([A-Z0-9_]+)\)%")
_XML_DOCTYPE_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_ROUTE_TAG_RE = re.compile(
    r"<route\b([^>]{0,2000})>",
    re.IGNORECASE,
)
_XML_ATTR_RE = re.compile(r"""([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(['"])([^'"]*)\2""")
_HTACCESS_AUTH_RE = re.compile(r"^\s*AuthType\s+(\S+)", re.IGNORECASE | re.MULTILINE)

_MAX_YAML_ALIASES = 32
_MAX_YAML_EVENTS = 5_000
_MAX_ROUTES_PER_FILE = 200


class _BoundedYamlLimitError(yaml.YAMLError):
    """Raised when YAML alias/event count exceeds safe static inspection bounds."""


class _BoundedSafeYamlLoader(yaml.SafeLoader):
    """PyYAML SafeLoader that blocks YAML anchor/alias ("Billion Laughs") expansion bombs."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._anchor_stack: list[str] = []
        self._anchors_with_aliases: set[str] = set()

    def compose_node(self, parent: yaml.Node | None, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):  # type: ignore[no-untyped-call]
            ev = self.peek_event()  # type: ignore[no-untyped-call]
            anchor = getattr(ev, "anchor", None)
            for open_anc in self._anchor_stack:
                self._anchors_with_aliases.add(open_anc)
            if isinstance(anchor, str) and anchor in self._anchors_with_aliases:
                raise _BoundedYamlLimitError("Nested YAML alias expansion is forbidden")
            return super().compose_node(parent, index)

        ev = self.peek_event()  # type: ignore[no-untyped-call]
        anchor = getattr(ev, "anchor", None)
        pushed = isinstance(anchor, str) and anchor != ""
        if pushed and isinstance(anchor, str):
            self._anchor_stack.append(anchor)
        try:
            return super().compose_node(parent, index)
        finally:
            if pushed:
                self._anchor_stack.pop()


def _bounded_yaml_safe_load(text: str) -> object:
    """Load YAML safely with strict anchor, alias, and event count limits."""
    bounded_loader = _BoundedSafeYamlLoader(text)
    orig_get_event: Any = bounded_loader.get_event
    seen_aliases = 0
    seen_events = 0

    def _counting_get_event() -> Any:
        nonlocal seen_aliases, seen_events
        ev = orig_get_event()
        seen_events += 1
        if seen_events > _MAX_YAML_EVENTS:
            raise _BoundedYamlLimitError("YAML event limit exceeded")
        if isinstance(ev, yaml.AliasEvent):
            seen_aliases += 1
            if seen_aliases > _MAX_YAML_ALIASES:
                raise _BoundedYamlLimitError("YAML alias expansion limit exceeded")
        return ev

    bounded_loader.get_event = _counting_get_event  # type: ignore[method-assign]
    try:
        return bounded_loader.get_single_data()
    finally:
        bounded_loader.dispose()  # type: ignore[no-untyped-call]


@dataclass(slots=True)
class StaticConfigInspectionResult:
    """Bounded config, route, and auth facts extracted from non-PHP repository configs."""

    config_refs: list[ConfigReferenceCapability] = field(default_factory=list)
    routes: list[CodeRouteCapability] = field(default_factory=list)
    auth_items: list[AuthMiddlewareCapability] = field(default_factory=list)
    service_bindings: dict[str, str] = field(default_factory=dict)
    sym_access_controls: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _extract_symfony_security_and_services(
    parsed: object,
    *,
    rel_path: str,
    repo_source_id: str,
    raw_lines: list[str],
    out: StaticConfigInspectionResult,
) -> None:
    """Extract bounded Symfony security.yaml firewalls/access_control and services.yaml bindings."""
    if not isinstance(parsed, dict):
        return

    security_cfg = parsed.get("security")
    if isinstance(security_cfg, dict):
        firewalls = security_cfg.get("firewalls")
        if isinstance(firewalls, dict):
            for fw_name, fw_body in firewalls.items():
                if not isinstance(fw_name, str) or not isinstance(fw_body, dict):
                    continue
                if fw_body.get("security") is False:
                    continue
                line_no = next((i for i, ln in enumerate(raw_lines, start=1) if fw_name in ln), 1)
                fw_ev = CodeEvidenceRef(
                    repo_source_id=repo_source_id,
                    file_path=rel_path,
                    line_start=line_no,
                    line_end=line_no,
                    symbol_name=fw_name,
                    extraction_method="config_file",
                    confidence="documented",
                    excerpt=redact_php_evidence(
                        raw_lines[line_no - 1] if raw_lines else f"firewall:{fw_name}"
                    ),
                )
                if "http_basic" in fw_body:
                    out.auth_items.append(
                        AuthMiddlewareCapability(
                            kind="basic",
                            name=f"Symfony Firewall ({fw_name}: http_basic)",
                            header_or_mechanism="Authorization: Basic",
                            enforcement_scope=f"firewall:{fw_name}",
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[fw_ev],
                        )
                    )
                if "access_token" in fw_body:
                    out.auth_items.append(
                        AuthMiddlewareCapability(
                            kind="bearer",
                            name=f"Symfony Firewall ({fw_name}: access_token)",
                            header_or_mechanism="Authorization",
                            enforcement_scope=f"firewall:{fw_name}",
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[fw_ev],
                        )
                    )
                custom_auths = fw_body.get("custom_authenticators")
                if isinstance(custom_auths, list) and custom_auths:
                    first_auth = str(custom_auths[0]).lstrip("@")
                    out.auth_items.append(
                        AuthMiddlewareCapability(
                            kind="custom",
                            name=f"Symfony Authenticator ({first_auth.rsplit(chr(92), 1)[-1]})",
                            header_or_mechanism=first_auth,
                            enforcement_scope=f"firewall:{fw_name}",
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[fw_ev],
                        )
                    )
                elif any(k in fw_body for k in ("stateless", "json_login", "form_login")):
                    out.auth_items.append(
                        AuthMiddlewareCapability(
                            kind="session" if "form_login" in fw_body else "custom",
                            name=f"Symfony Firewall ({fw_name})",
                            header_or_mechanism="stateless"
                            if fw_body.get("stateless")
                            else fw_name,
                            enforcement_scope=f"firewall:{fw_name}",
                            implementation_status="partially_implemented",
                            confidence="documented",
                            evidence=[fw_ev],
                        )
                    )

        access_ctrl = security_cfg.get("access_control")
        if isinstance(access_ctrl, list):
            for entry in access_ctrl[:40]:
                if not isinstance(entry, dict):
                    continue
                path_pat = entry.get("path")
                if not isinstance(path_pat, str) or not path_pat.strip():
                    continue
                safe_pat = redact_php_evidence(path_pat.strip(), max_length=160) or path_pat.strip()
                raw_roles = entry.get("roles")
                if isinstance(raw_roles, list):
                    roles = [str(r).strip() for r in raw_roles if str(r).strip()][:8]
                elif isinstance(raw_roles, str) and raw_roles.strip():
                    roles = [raw_roles.strip()]
                else:
                    roles = []
                if not roles:
                    continue
                line_no = next(
                    (i for i, ln in enumerate(raw_lines, start=1) if path_pat in ln), 1
                )
                ac_ev = CodeEvidenceRef(
                    repo_source_id=repo_source_id,
                    file_path=rel_path,
                    line_start=line_no,
                    line_end=line_no,
                    symbol_name=safe_pat,
                    extraction_method="config_file",
                    confidence="documented",
                    excerpt=redact_php_evidence(
                        f"access_control: path={safe_pat} roles={','.join(roles)}"
                    ),
                )
                out.sym_access_controls.append(
                    {"path": safe_pat, "roles": roles, "file_path": rel_path, "line": line_no}
                )
                out.auth_items.append(
                    AuthMiddlewareCapability(
                        kind="custom",
                        name=f"Symfony AccessControl ({safe_pat})",
                        header_or_mechanism=", ".join(roles),
                        enforcement_scope=safe_pat,
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[ac_ev],
                    )
                )

    services_cfg = parsed.get("services")
    if isinstance(services_cfg, dict):
        for svc_key, svc_val in services_cfg.items():
            if len(out.service_bindings) >= 60 or not isinstance(svc_key, str):
                break
            if "\\" not in svc_key or svc_key.startswith("_") or svc_key.endswith("\\"):
                continue
            target_impl: str | None = None
            if isinstance(svc_val, str) and svc_val.startswith("@"):
                target_impl = svc_val.lstrip("@").strip()
            elif isinstance(svc_val, dict):
                cls_val = svc_val.get("class")
                alias_val = svc_val.get("alias")
                if isinstance(cls_val, str) and cls_val.strip():
                    target_impl = cls_val.strip().lstrip("@")
                elif isinstance(alias_val, str) and alias_val.strip():
                    target_impl = alias_val.strip().lstrip("@")
            if target_impl and "\\" in target_impl:
                out.service_bindings[svc_key.lstrip("\\")] = target_impl.lstrip("\\")


def _safe_read_text(path: Path, max_bytes: int, remaining_total: int) -> tuple[str | None, int]:
    if not path.exists() or path.is_symlink() or not path.is_file():
        return None, 0
    size = path.stat().st_size
    if size > max_bytes or size > remaining_total:
        return None, 0
    raw = path.read_bytes()
    if len(raw) > max_bytes or len(raw) > remaining_total:
        return None, 0
    return raw.decode("utf-8", errors="replace"), len(raw)


def _extract_yaml_or_json_node(
    node: object,
    *,
    prefix: str,
    rel_path: str,
    repo_source_id: str,
    raw_lines: list[str],
    out: StaticConfigInspectionResult,
    depth: int = 0,
) -> None:
    if depth > 4 or len(out.config_refs) >= 80:
        return
    if not isinstance(node, dict):
        return

    # Detect declarative route entries (e.g. routes.yaml style `path: /x`, `controller: ...`)
    raw_path = node.get("path")
    if (
        isinstance(raw_path, str)
        and raw_path.startswith("/")
        and len(out.routes) < _MAX_ROUTES_PER_FILE
    ):
        safe_path = redact_php_evidence(raw_path, max_length=200) or raw_path
        raw_methods = node.get("methods") or node.get("method") or ["ANY"]
        methods = (
            [str(m).upper() for m in raw_methods if isinstance(m, str)]
            if isinstance(raw_methods, list)
            else [str(raw_methods).upper()]
        )
        ctrl = node.get("controller")
        ctrl_str = (
            redact_php_evidence(ctrl.strip(), max_length=180)
            if isinstance(ctrl, str) and ctrl.strip()
            else None
        )
        line_no = next(
            (i for i, ln in enumerate(raw_lines, start=1) if raw_path in ln),
            1,
        )
        ev = CodeEvidenceRef(
            repo_source_id=repo_source_id,
            file_path=rel_path,
            line_start=line_no,
            line_end=line_no,
            symbol_name=ctrl_str,
            extraction_method="config_file",
            confidence="documented" if ctrl_str else "inferred",
            excerpt=redact_php_evidence(raw_lines[line_no - 1] if raw_lines else raw_path),
        )
        for m in methods[:6]:
            out.routes.append(
                CodeRouteCapability(
                    method=m or "ANY",
                    path=safe_path,
                    is_dynamic_path="{" in safe_path,
                    handler_symbol=ctrl_str,
                    implementation_status="explicitly_implemented"
                    if ctrl_str
                    else "partially_implemented",
                    confidence="documented" if ctrl_str else "inferred",
                    evidence=[ev],
                )
            )

    for key, val in node.items():
        if not isinstance(key, str):
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        line_no = next((i for i, ln in enumerate(raw_lines, start=1) if key in ln), 1)
        if isinstance(val, str):
            for env_match in _ENV_PLACEHOLDER_RE.findall(val):
                out.config_refs.append(
                    ConfigReferenceCapability(
                        config_key=env_match,
                        source_file=rel_path,
                        access_pattern="env()",
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[
                            CodeEvidenceRef(
                                repo_source_id=repo_source_id,
                                file_path=rel_path,
                                line_start=line_no,
                                line_end=line_no,
                                symbol_name=env_match,
                                extraction_method="config_file",
                                confidence="documented",
                                excerpt=f"{full_key}: %env({env_match})%",
                            )
                        ],
                    )
                )
            if not isinstance(raw_path, str):
                excerpt_text = (
                    f"{full_key}: [VALUE_OMITTED]"
                    if is_sensitive_identifier(full_key)
                    else redact_php_evidence(f"{full_key}: {val[:120]}")
                )
                out.config_refs.append(
                    ConfigReferenceCapability(
                        config_key=full_key,
                        source_file=rel_path,
                        access_pattern="config()",
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[
                            CodeEvidenceRef(
                                repo_source_id=repo_source_id,
                                file_path=rel_path,
                                line_start=line_no,
                                line_end=line_no,
                                symbol_name=full_key,
                                extraction_method="config_file",
                                confidence="documented",
                                excerpt=excerpt_text,
                            )
                        ],
                    )
                )
        elif isinstance(val, dict):
            _extract_yaml_or_json_node(
                val,
                prefix=full_key,
                rel_path=rel_path,
                repo_source_id=repo_source_id,
                raw_lines=raw_lines,
                out=out,
                depth=depth + 1,
            )


def inspect_static_config_files(
    snapshot_dir: Path,
    *,
    included_paths: list[str],
    repo_source_id: str,
    max_file_bytes: int = 262_144,
    max_total_bytes: int = 1_048_576,
    max_files: int = 200,
) -> StaticConfigInspectionResult:
    """Safely inspect YAML, config JSON, DTD-free XML, and .htaccess files."""
    out = StaticConfigInspectionResult()
    root_resolved = snapshot_dir.resolve()
    remaining_total = max_total_bytes
    inspected_files = 0

    for rel_path in sorted(included_paths):
        if inspected_files >= max_files or remaining_total <= 0:
            out.warnings.append(
                "Static config inspection stopped after reaching bounded file or byte budget."
            )
            break
        target = (snapshot_dir / rel_path).resolve(strict=False)
        if not target.is_relative_to(root_resolved):
            continue
        low = rel_path.lower()
        if low in {"composer.json", "composer.lock"}:
            continue
        if not low.endswith((".yaml", ".yml", ".json", ".xml", ".htaccess")):
            continue

        text, used_bytes = _safe_read_text(target, max_file_bytes, remaining_total)
        if text is None:
            continue
        inspected_files += 1
        remaining_total -= used_bytes

        if low.endswith((".yaml", ".yml")):
            try:
                parsed = _bounded_yaml_safe_load(text)
            except _BoundedYamlLimitError:
                out.warnings.append(
                    f"Rejected YAML config file '{rel_path}' exceeding safe alias or node bounds."
                )
                continue
            except yaml.YAMLError:
                out.warnings.append(f"Skipped malformed YAML config file '{rel_path}'.")
                continue
            raw_lines = text.splitlines()
            _extract_yaml_or_json_node(
                parsed,
                prefix="",
                rel_path=rel_path,
                repo_source_id=repo_source_id,
                raw_lines=raw_lines,
                out=out,
            )
            _extract_symfony_security_and_services(
                parsed,
                rel_path=rel_path,
                repo_source_id=repo_source_id,
                raw_lines=raw_lines,
                out=out,
            )
        elif low.endswith(".json"):
            try:
                parsed = json.loads(text)
            except ValueError:
                out.warnings.append(f"Skipped malformed JSON config file '{rel_path}'.")
                continue
            raw_lines = text.splitlines()
            _extract_yaml_or_json_node(
                parsed,
                prefix="",
                rel_path=rel_path,
                repo_source_id=repo_source_id,
                raw_lines=raw_lines,
                out=out,
            )
            _extract_symfony_security_and_services(
                parsed,
                rel_path=rel_path,
                repo_source_id=repo_source_id,
                raw_lines=raw_lines,
                out=out,
            )
        elif low.endswith(".xml"):
            if _XML_DOCTYPE_RE.search(text):
                out.warnings.append(
                    f"Rejected XML file '{rel_path}' containing forbidden DOCTYPE/ENTITY directive."
                )
                continue
            xml_routes_added = 0
            for m in _XML_ROUTE_TAG_RE.finditer(text):
                if xml_routes_added >= _MAX_ROUTES_PER_FILE:
                    break
                attrs = {k.lower(): v for k, _q, v in _XML_ATTR_RE.findall(m.group(1))}
                r_path = attrs.get("path")
                if not r_path or not r_path.startswith("/"):
                    continue
                safe_r_path = redact_php_evidence(r_path, max_length=200) or r_path
                methods = [
                    p.strip().upper() for p in attrs.get("methods", "ANY").split(",") if p.strip()
                ]
                raw_ctrl = attrs.get("controller")
                ctrl = (
                    redact_php_evidence(raw_ctrl.strip(), max_length=180)
                    if raw_ctrl and raw_ctrl.strip()
                    else None
                )
                line_no = text[: m.start()].count("\n") + 1
                ev = CodeEvidenceRef(
                    repo_source_id=repo_source_id,
                    file_path=rel_path,
                    line_start=line_no,
                    line_end=line_no,
                    symbol_name=ctrl,
                    extraction_method="config_file",
                    confidence="documented" if ctrl else "inferred",
                    excerpt=redact_php_evidence(m.group(0)),
                )
                for meth in methods[:6]:
                    out.routes.append(
                        CodeRouteCapability(
                            method=meth,
                            path=safe_r_path,
                            is_dynamic_path="{" in safe_r_path,
                            handler_symbol=ctrl,
                            implementation_status="explicitly_implemented"
                            if ctrl
                            else "partially_implemented",
                            confidence="documented" if ctrl else "inferred",
                            evidence=[ev],
                        )
                    )
                    xml_routes_added += 1
        elif low.endswith(".htaccess"):
            auth_m = _HTACCESS_AUTH_RE.search(text)
            if auth_m:
                line_no = text[: auth_m.start()].count("\n") + 1
                out.auth_items.append(
                    AuthMiddlewareCapability(
                        kind="basic" if auth_m.group(1).lower() == "basic" else "custom",
                        name=f".htaccess AuthType {auth_m.group(1)}",
                        header_or_mechanism=f"AuthType {auth_m.group(1)}",
                        enforcement_scope=rel_path,
                        implementation_status="partially_implemented",
                        confidence="documented",
                        evidence=[
                            CodeEvidenceRef(
                                repo_source_id=repo_source_id,
                                file_path=rel_path,
                                line_start=line_no,
                                line_end=line_no,
                                symbol_name=rel_path,
                                extraction_method="config_file",
                                confidence="documented",
                                excerpt=redact_php_evidence(auth_m.group(0)),
                            )
                        ],
                    )
                )

    return out
