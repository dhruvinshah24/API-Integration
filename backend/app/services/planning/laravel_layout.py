"""Non-executable Laravel layout suggestions grounded in the pinned Composer archive."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.planning.source_layout import Location

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.capability_map import CapabilityMap, RepositoryIndex
from app.schemas.documentation import ServiceSpec
from app.services.ai.base import AIProvenanceError
from app.services.execution_patch import safe_php_path
from app.services.planning.developer_guide import read_planning_sources
from app.services.planning.laravel_design import LaravelDesign, SuggestedComponent, _clean

VERSION = "laravel-design-v3"


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Ambiguous Composer key")
    return obj


def _mapping(source: str) -> bool | None:
    """True for verified test mapping, False for absent test mapping, None if unsafe."""
    try:
        doc = json.loads(source, object_pairs_hook=_unique)
        if not isinstance(doc, dict) or "\ufffd" in source:
            return None
        if not isinstance(doc["require"]["laravel/framework"], str):
            return None
        main = doc["autoload"]["psr-4"]
        dev = doc.get("autoload-dev", {}).get("psr-4", {})
        if not isinstance(main, dict) or not isinstance(dev, dict):
            return None
        if main.get("App\\") != "app/" or dev.get("Tests\\", "tests/") != "tests/":
            return None
        for mapping, allowed in ((main, "App\\"), (dev, "Tests\\")):
            for key, value in mapping.items():
                if key == allowed:
                    continue
                if not key or key.casefold().startswith(("app\\", "tests\\")):
                    return None
                if not isinstance(value, str) or value.casefold().startswith(("app/", "tests/")):
                    return None
        return "Tests\\" in dev
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return None


def _location(
    index: RepositoryIndex,
    parsed: dict[str, str],
    root: str,
    role: str,
    fallback: str,
) -> tuple[str, str] | None:
    prefix = "tests/" if role == "test" else "app/"
    peers = [s for s in index.symbols if s.kind == "class" and parsed.get(s.path) == role]
    if not peers:
        return fallback, "Inferred directory. No matching class convention was verified."
    if any(
        not s.path.startswith(root + prefix)
        or not safe_php_path(s.path)
        or not re.fullmatch(r"(?:[A-Za-z_]\w*\\)+[A-Za-z_]\w*", s.name, re.ASCII)
        or s.start < 1
        or s.name.replace("\\", "/") != prefix.capitalize() + s.path[len(root + prefix) : -4]
        for s in peers
    ):
        return None
    dirs = {str(PurePosixPath(s.path[len(root) :]).parent) for s in peers}
    if len(dirs) != 1:
        return None
    peer = min(peers, key=lambda s: s.path)
    return dirs.pop(), f"Observed {role} convention at {peer.path}:{peer.start}."


def _available(path: str, paths: set[str]) -> bool:
    if not safe_php_path(path):
        return False
    # Compare parents too, including aliases on case-insensitive filesystems.
    parents = {str(p).casefold(): str(p) for p in PurePosixPath(path).parents}
    for existing in paths:
        key = existing.casefold()
        if key == path.casefold() or key.startswith(path.casefold() + "/") or key in parents:
            return False
        for parent in PurePosixPath(existing).parents:
            if parents.get(str(parent).casefold(), str(parent)) != str(parent):
                return False
    return True


def propose_layout(
    design: LaravelDesign,
    spec: ServiceSpec,
    cap: CapabilityMap,
    files: set[str],
    composer: str,
    source: str,
) -> LaravelDesign:
    """Fail closed on ambiguous applications. Never feed this projection to the compiler."""
    # A contradictory manifest must also veto legacy peer-only suggestions.
    design = replace(design, proposals=(), version=VERSION)
    index = cap.repository_index
    if not index or index.snapshot_hash != design.snapshot or cap.snapshot_hash != design.snapshot:
        return design
    paths = files | {f.path for f in index.files}
    root = composer.removesuffix("composer.json")
    if (
        design.bundle != spec.doc_bundle_hash
        or composer not in files
        or (root and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*/", root))
        or {p for p in paths if p.split("/")[-1].lower() == "composer.json"} != {composer}
        or any(
            not p.startswith(root) or (p.endswith(".php") and not safe_php_path(p)) for p in paths
        )
        # Dynamic call sites limit reachability, not file and class declarations.
        or any(
            not re.match(r"^\d+ method sites lack a local target or are dynamic\.", w)
            for w in index.warnings
        )
    ):
        return design
    tests_mapped = _mapping(source)
    if tests_mapped is None:
        return design
    parsed = {f.path: f.role for f in index.files if f.state == "parsed" and f.path in files}
    if any(p.endswith(".php") and p not in parsed for p in paths):
        return design
    routes = sorted(parsed.keys() & {root + "routes/web.php", root + "routes/api.php"})
    anchors = [
        s
        for s in index.symbols
        if s.kind == "class"
        and s.path in parsed
        and s.start > 0
        and re.fullmatch(r"App(?:\\[A-Za-z_]\w*)+", s.name, re.ASCII)
        and s.path == root + "app/" + s.name[4:].replace("\\", "/") + ".php"
    ]
    if not anchors or not routes or root + "bootstrap/app.php" not in parsed:
        return design
    anchor = min(anchors, key=lambda s: s.path)
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9]*", _clean(spec.title or ""))
    name = next((w for w in words if w.lower() not in {"api", "the", "service"}), "External")
    name = name[0].upper() + name[1:32]
    evidence = [
        *design.evidence,
        f"{composer} requires laravel/framework and maps App\\ to app/. "
        f"{anchor.path}:{anchor.start} declares {anchor.name}. Parsed {routes[0]} and "
        f"{root}bootstrap/app.php. Suggested paths are relative to the Composer directory.",
    ]
    if index.warnings:
        evidence.append("Dynamic calls remain unresolved. No production caller was inferred.")
    for call in cap.external_http_clients:
        if call.evidence and re.match(
            r"^https?://[\w.-]+\.invalid(?:[/:]|$)", call.target_url_or_expr or "", re.I
        ):
            ref = call.evidence[0]
            evidence.append(
                f"{ref.file_path}:{ref.line_start} targets a reserved .invalid "
                "host. Exclude this example from provider coverage and keep it separate."
            )
    return _suggest(design, index, parsed, paths, root, tests_mapped, name, tuple(evidence))


def _suggest(
    design: LaravelDesign,
    index: RepositoryIndex,
    parsed: dict[str, str],
    paths: set[str],
    root: str,
    tests_mapped: bool,
    name: str,
    evidence: tuple[str, ...],
    locations: dict[str, Location] | None = None,
    *,
    needs_request: bool = True,
) -> LaravelDesign:
    sections = [s for s in design.sections if s.title.startswith("Implement · ")]
    if not sections:
        return design
    operations = ", ".join(s.title.split(" · ", 1)[1] for s in sections)
    login = [
        s
        for s in design.sections
        if s.title.startswith("Authentication prerequisite · ")
        and any(s.title in op.after for op in sections)
    ]
    pdf = any("data:application/pdf;base64," in a for s in sections for a in s.actions)
    all_ids = tuple(r for s in [design.sections[0], *login, *sections] for r in s.requirements)
    business = tuple(r for s in sections for r in s.requirements)
    names = {s.name.split("::")[0].casefold() for s in index.symbols}
    proposals: dict[str, SuggestedComponent] = {}

    def add(
        role: str,
        directory: str,
        suffix: str,
        method: str,
        purpose: str,
        why: str,
        requires: tuple[str, ...],
        checks: tuple[str, ...],
        refs: tuple[str, ...],
    ) -> None:
        chosen = locations.get(role) if locations is not None else None
        if locations is not None and not chosen:
            return
        location = ((chosen.directory, chosen.basis) if chosen
                    else _location(index, parsed, root, role, directory))
        if not location or any(r not in proposals for r in requires):
            return
        folder, basis = location
        class_name = name + suffix
        path = f"{folder}/{class_name}.php"
        namespace = (chosen.namespace if chosen
                     else folder[0].upper() + folder[1:].replace("/", "\\"))
        symbol = namespace + "\\" + class_name
        if not _available(root + path, paths) or symbol.casefold() in names:
            return
        if chosen:
            if role == "test":
                basis += " Verify the project test runner and bootstrap before adding tests."
        elif role == "test":
            basis += (
                " Composer maps Tests\\ to tests/."
                if tests_mapped
                else " Proposed Tests\\ namespace only. No verified Composer test mapping."
            )
            basis += " Confirm the Laravel test bootstrap and runner before adding tests."
        else:
            basis += " Composer verifies the App\\ root only."
        dependencies = tuple(proposals[r].symbol.split("::")[0] for r in requires)
        proposals[role] = SuggestedComponent(
            role,
            path,
            symbol + "::" + method,
            purpose,
            basis,
            why,
            dependencies,
            checks,
            refs,
        )

    transport = ", ".join(s.title.split(" · ", 1)[1] for s in [*login, *sections])
    auth_check = (
        (
            "Fake a failed login and a missing token. Neither may send the dependent "
            "request. On success attach the token only to the documented operation.",
        )
        if login
        else ()
    )
    document_check = (
        (
            "Use synthetic PDF bytes. Verify the inline data URI and reject invalid "
            "or oversized input before dispatch. Confirm the size limit first.",
        )
        if pdf
        else ()
    )
    add(
        "client",
        "app/Clients",
        "Client",
        "send",
        f"Isolate HTTP transport for {transport}.",
        "Keep provider credentials and wire formats outside controllers. Use fixed operations "
        "and server configuration. Never accept an arbitrary destination from the caller.",
        (),
        (
            (
                "Capture method, path, headers and JSON with HTTP fakes. "
                "Reject unexpected requests "
                if locations is None
                else "Capture method, path, headers and body encoding offline. Block stray calls "
            )
            + "and redact credentials and bodies from errors.",
            *auth_check,
        ),
        all_ids,
    )
    add(
        "request",
        "app/Http/Requests",
        "Request",
        "rules",
        f"Validate local inputs for {operations} before any provider call.",
        "Separate user input from server-owned fields. Reuse existing validation if equivalent. "
        "Keep disputed mappings blocked until confirmed.",
        (),
        (
            "Invalid or missing inputs send zero requests. Reject caller-supplied secrets.",
            *document_check,
        ),
        business,
    )
    add(
        "service",
        "app/Services",
        "Service",
        "submit",
        f"Coordinate {operations} and return a verified result to the authorized caller.",
        "Keep operation ordering, payload mapping and error decisions in one place. "
        "Resolve the owning record before dispatch.",
        ("client",),
        (
            *auth_check,
            *document_check,
            "A provider error, timeout or malformed success cannot "
            "mark the operation complete. Verify the provider reference before linking it. "
            "Do not automatically replay an uncertain write.",
        ),
        all_ids,
    )
    add(
        "controller",
        "app/Http/Controllers",
        "Controller",
        "handle",
        f"Propose a protected application entry point for {operations}.",
        "A parsed route file does not establish authorization. Confirm the route group and "
        "ownership policy. Leave simulation endpoints alone.",
        ("request", "service") if needs_request else ("service",),
        (
            "Deny unauthorized and cross-owner requests before HTTP. Return a safe outcome "
            "without exposing provider responses or secrets.",
        ),
        business,
    )
    add(
        "test",
        "tests/Feature",
        "IntegrationTest",
        "test_request_contract",
        f"Exercise {transport} through a verified entry point with Laravel HTTP fakes.",
        "Test the full boundary independently of the simulator. Use synthetic fixtures, "
        "Http::preventStrayRequests() and Http::fake().",
        ("controller",),
        (
            "test_request_contract checks exact outbound requests and the resulting local state.",
            "test_denied_submission sends zero requests for invalid input or ownership.",
            *(
                ("test_login_failure_blocks_dispatch covers absent tokens and login errors.",)
                if login
                else ()
            ),
            *(
                ("test_statement_payload checks the inline PDF and rejects malformed content.",)
                if pdf
                else ()
            ),
            "test_provider_failure never records a false success or leaks credentials.",
        ),
        all_ids,
    )
    return replace(design, evidence=evidence, proposals=tuple(proposals.values()))


def layout_from_archive(
    design: LaravelDesign,
    spec: ServiceSpec,
    cap: CapabilityMap,
    settings: Settings,
    archive_path: str,
    manifest: dict[str, str],
) -> LaravelDesign:
    composers = [p for p in manifest if p.split("/")[-1].lower() == "composer.json"]
    if not composers:
        return design
    if len(composers) != 1 or not composers[0].endswith("composer.json"):
        return replace(design, proposals=(), version=VERSION)
    composer = composers[0]
    try:
        source = read_planning_sources(settings, archive_path, cap, manifest, only={composer})
    except AIProvenanceError as exc:
        raise ValidationDomainError("Cannot verify the pinned Laravel layout.") from exc
    return propose_layout(design, spec, cap, set(manifest), composer, source.get(composer, ""))
