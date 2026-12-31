"""Bounded lexical callback links. No dispatch, HTTP or execution authority."""

import re
from collections import defaultdict

from app.schemas.capability_map import (
    AstClassLike,
    AstMethod,
    CallbackLink,
    CallbackSite,
    PhpAstScannerResult,
    is_phpunit_test_path,
)
from app.services.analysis.laravel_bindings import LaravelBindings

_START = {
    "arrow": rb"(?:static\b|fn\b)",
    "closure": rb"(?:static\b|function\b)",
    "array": rb"(?:array\b|\[)",
    "invokable": rb"new\b",
    "first_class": rb"(?:\$this\b|[\\a-z_\x80-\xff])",
}


def _slot(site: CallbackSite, method: AstMethod) -> int | None:
    names = [p.name.lstrip("$") for p in method.params]
    bound: list[int] = []
    named = False
    for i, name in enumerate(site.arguments):
        if name is None:
            if named or i >= len(names):
                return None
            slot = i
        else:
            named = True
            if name not in names:
                return None
            slot = names.index(name)
        if slot in bound:
            return None
        bound.append(slot)
    if any(i not in bound and not p.has_default for i, p in enumerate(method.params)):
        return None
    return bound[site.position] if site.position < len(bound) else None


def resolve_callbacks(
    ast: PhpAstScannerResult,
    paths: set[str],
    warnings: list[str],
    bindings: LaravelBindings | None = None,
) -> list[CallbackLink]:
    files = sorted(ast.files, key=lambda f: f.relative_path)
    if not any(f.callback_sites or f.callback_limit for f in files):
        return []
    if ast.truncated or set(ast._snapshot) != {f.relative_path for f in files}:
        warnings.append("Callback linking requires a complete hash-bound PHP snapshot.")
        return []
    owners: dict[str, list[tuple[str, AstClassLike]]] = defaultdict(list)
    calls: dict[tuple[str, str, int], list[CallbackSite]] = defaultdict(list)
    valid = set()
    for f in files:
        path = f.relative_path
        for decl in f.declarations:
            owners[decl.fqn.lower()].append((path, decl))
        if f.callback_limit:
            warnings.append(f"Callback scan limit reached in {path}.")
        if path not in paths or f.callback_limit or is_phpunit_test_path(path):
            continue
        valid.add(path)
        for s in f.callback_sites:
            if s.formal and s.value is None:
                calls[s.owner.lower(), s.caller.lower(), s.position].append(s)

    def lookup(owner: str, member: str) -> tuple[str, AstMethod] | None:
        entries = owners.get(owner.lower(), [])
        if len(entries) != 1:
            return None
        path, cls = entries[0]
        if path not in valid or cls.kind != "class" or cls.is_abstract:
            return None
        matches = [m for m in cls.methods if m.name.lower() == member.lower()]
        return (path, matches[0]) if len(matches) == 1 else None

    links: list[CallbackLink] = []
    for f in files:
        path = f.relative_path
        if path not in valid:
            continue
        raw = ast._snapshot[path]
        for site in f.callback_sites:
            value = site.value
            if not value:
                continue
            if len(links) >= 512:
                warnings.append("Callback link budget exceeded. Links withheld.")
                return []
            link = CallbackLink(
                path=path, site=site, status="unresolved", reason="Unverified lexical origin"
            )
            links.append(link)
            source = lookup(site.owner, site.caller)
            if (
                not source
                or source[0] != path
                or not (
                    source[1].line_start
                    <= value.creation
                    <= (site.end or site.line)
                    <= source[1].line_end
                    and 0 <= value.offset < len(raw)
                    and re.match(
                        _START[value.kind], raw[value.offset : value.offset + 16], re.IGNORECASE
                    )
                    and raw.count(b"\n", 0, value.offset) + 1 == value.creation
                )
            ):
                continue
            if any(
                c.origin == "unknown"
                or c.mode == "reference"
                or c.line is None
                or not source[1].line_start <= c.line <= value.creation
                for c in value.captures
            ):
                link.reason = "Unresolved or by-reference capture"
                continue
            if value.kind not in ("arrow", "closure"):
                link.reason = "Unverified callable target or signature"
                target = lookup(value.target or "", value.method or "")
                if (
                    not target
                    or target[1].visibility != "public"
                    or target[1].is_static != (value.dispatch == "static")
                    or any(not p.has_default for p in target[1].params)
                ):
                    continue
                link.target_symbol = f"{value.target}::{target[1].name}"
            if site.receiver and site.member:
                link.reason = "No unique compatible invocation on this wrapper"
                receiver = site.receiver
                if bindings and site.via == "container":
                    receiver = bindings.public_target(path, receiver, site.member) or ""
                    if not receiver:
                        link.reason = "Container target is not unique in this application"
                        continue
                wrapper = lookup(receiver, site.member)
                if not wrapper:
                    continue
                dest, method = wrapper
                if method.is_static or (method.visibility != "public" and site.via != "this"):
                    continue
                slot = _slot(site, method)
                if slot is None:
                    continue
                invocations = calls.get((receiver.lower(), site.member.lower(), slot), [])
                if len(invocations) != 1:
                    if invocations:
                        link.reason = (
                            f"{len(invocations)} possible invocation sites; multiplicity unknown"
                        )
                    continue
                call = invocations[0]
                if (
                    call.references != 1
                    or call.formal != method.params[slot].name.lstrip("$")
                    or not method.line_start <= call.line <= method.line_end
                ):
                    continue
                link.invocation_path = dest
                link.invocation = call
            elif site.formal:
                link.invocation_path = path
                link.invocation = site
            else:
                continue
            link.status = "possible"
            link.reason = (
                "Conditional lexical site only; runtime dispatch and invocation count unknown"
            )
    return links
