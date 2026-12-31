"""Opt-in V1.30 planning pass. Produces review steps, never execution authority."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from app.schemas.ai import PlanStepDraft
from app.services.analysis.consumer_trace import Evidence, callers, consume, identity
from app.services.analysis.framework_flow import (
    Binding,
    Method,
    bind,
    constants,
    inside,
    methods,
    sites,
)
from app.services.analysis.lifecycle import src, walk
from app.services.execution_patch import safe_php_path
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.report_quality import check_draft
from app.services.repair.candidate import Bundle, digest
from app.services.repair.generate import require


@dataclass(frozen=True)
class Task:
    plan: PlanStepDraft
    binding: Binding
    evidence: Evidence
    chain: tuple[str, ...]
    tests: tuple[str, ...]
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Review:
    tasks: tuple[Task, ...]
    observations: tuple[str, ...]
    limits: tuple[str, ...]
    guidance_by_key: tuple[tuple[str, str], ...] = ()


def read_context(root: Path, manifest: dict[str, str]) -> dict[str, bytes]:
    """Read non-editable context without broadening the executable patch allowlist."""
    require(root.is_dir() and not root.is_symlink() and not root.is_junction(), "Unsafe context")
    require(
        0 < len(manifest) <= 10000 and len({k.casefold() for k in manifest}) == len(manifest),
        "Bad inventory",
    )
    data = {}
    size = 0
    for f in root.rglob("*"):
        require(not f.is_symlink() and not f.is_junction(), "No linked sources")
        if f.is_dir():
            continue
        key = f.relative_to(root).as_posix()
        require(
            key in manifest
            and f.is_file()
            and f.stat().st_nlink == 1
            and not any(
                any(c in part for c in ":\\")
                or part.casefold().startswith((".env", ".git/"))
                or part.casefold() in {".git", "vendor", "node_modules"}
                or PureWindowsPath(part).is_reserved()
                for part in key.split("/")
            ),
            "Unpinned or unsafe context",
        )
        size += f.stat().st_size
        require(size <= 120_000_000 and f.stat().st_size <= 4_000_000, "Context limit")
        raw = f.read_bytes()
        require(digest(raw) == manifest[key], "Reanalyse changed source")
        data[key] = raw
    require(data.keys() == manifest.keys(), "Incomplete source")
    return data


def trace(binding: Binding, funcs: dict[str, Method], b: Bundle) -> tuple[str, ...]:
    m = binding.site.transport
    idx = b.cap.repository_index
    if not idx:
        return ()
    lines = [m.cite(binding.site.node) + " · " + binding.site.library + " · " + binding.site.auth]
    for f, node in callers(m, funcs):
        lines.append(f.cite(node) + " dispatches " + m.owner)
    seen = {m.name}
    for _ in range(3):
        new = set()
        for edge in idx.edges:
            if edge.kind != "typed_call" or edge.target not in seen or edge.source in seen:
                continue
            method = funcs.get(edge.source)
            if not method or edge.path != method.path:
                continue
            new.add(method.name)
            lines.append(f"{edge.path}:{edge.line} {edge.source} calls {edge.target}")
            for call in walk(method.node, "member_call_expression"):
                action = src(call.child_by_field_name("name"))
                if (
                    inside(call, method)
                    and action in {"update", "save", "sync", "set"}
                    and call.start_point.row + 1 > edge.line
                ):
                    lines.append(
                        method.cite(call) + " · subsequent " + action + " (review side effects)"
                    )
        if not new:
            break
        seen.update(new)
    for call in walk(m.node, "member_call_expression"):
        action = src(call.child_by_field_name("name"))
        if inside(call, m) and action in {
            "set",
            "throw",
            "notFound",
            "failed",
            "serverError",
            "status",
        }:
            lines.append(m.cite(call) + " · " + action)
    return tuple(dict.fromkeys(lines))[:24]


def query_notes(ob: Binding, funcs: dict[str, Method], parameters: list[str]) -> list[str]:
    m = ob.site.transport
    var = ob.site.parameters
    if not re.fullmatch(r"\$\w+", var):
        return []
    params = m.node.child_by_field_name("parameters")
    if not params:
        return []
    names = [src(x.child_by_field_name("name")) for x in params.named_children]
    if var not in names:
        return []
    position = names.index(var)
    from app.services.analysis.framework_flow import args

    pairs = [
        (f, c)
        for f in funcs.values()
        if f.owner == m.owner
        for c in walk(f.node, "member_call_expression")
        if inside(c, f)
        and src(c.child_by_field_name("object")) == "$this"
        and src(c.child_by_field_name("name")) == m.name.split("::")[-1]
    ]
    if len(pairs) != 1:
        return []
    f, c = pairs[0]
    if len(args(c)) <= position:
        return []
    key = args(c)[position]
    if not re.fullmatch(r"\$\w+", key):
        return []
    matching = [
        x
        for x in walk(f.node, "assignment_expression")
        if inside(x, f) and src(x.child_by_field_name("left")) == key and x.end_byte < c.start_byte
    ]
    if len(matching) != 1:
        return []
    result = []
    for name in parameters:
        for entry in walk(matching[0], "array_element_initializer"):
            if len(entry.named_children) != 2:
                continue
            k, v = entry.named_children
            if src(k) not in ("'" + name + "'", '"' + name + '"'):
                continue
            val = constants(f).get(src(v), "")
            hint = f" = {val}" if val.isdigit() else ""
            result.append(f"{name} in request array{hint} at {f.cite(entry)}")
        for x in walk(f.node, "assignment_expression"):
            if (
                x.end_byte < c.start_byte
                and inside(x, f)
                and src(x.child_by_field_name("left")) == f"{key}['{name}']"
            ):
                result.append(f"{name} separately assigned, check condition at {f.cite(x)}")
    return result


def guidance(e: Evidence, verb: str, code: str) -> tuple[str, str, list[str]]:
    if e.kind == "remote_identity":
        return (
            "Separate local and provider identifiers",
            (
                "Require a durable provider and repository scoped mapping to "
                f"{e.fields[0]}. Verify the creation response's documented identity "
                "field before saving. Reconcile existing records and webhook "
                "upserts/deletes through that same mapping. Stop an unmapped "
                "update before HTTP. Never substitute a local primary key. Review "
                "schema and uniqueness before any migration."
            ),
            [
                "Use local 7 and remote 42. Verify the path contains 42 for update and close.",
                "Reject missing and mismatched repository bindings before "
                "dispatch. Replayed webhook events must not create a second "
                "record.",
            ],
        )
    if e.kind == "discarded_write":
        create = verb == "POST"
        return (
            "Handle the " + verb + " result",
            (
                f"Capture the response once. Require documented HTTP {code} and "
                "validate the success body before recording completion. "
                + (
                    "Persist the remote identity against the local record before "
                    "enabling dependent writes. "
                    if create
                    else "Check that the returned identity matches the bound remote record. "
                )
                + "Classify definitive rejection separately from timeout or "
                "uncertain writes. Reconcile ambiguous outcomes before any "
                "resubmission. Do not enable blind queue retries or log bodies."
            ),
            [
                f"Fake HTTP {code}, check the validated identifier and exactly one "
                "durable success.",
                "Fake rejection, malformed success and connection loss. Assert no "
                "false success or automatic duplicate dispatch.",
            ],
        )
    if e.kind == "invalid_page":
        return (
            "Separate malformed success from end of pagination",
            (
                "Require HTTP 200 and a JSON list before the end-of-page check. "
                "Preserve the empty-list terminator and the existing token and "
                "retry branches. Propagate malformed success through the existing "
                "failure path before advancing any success checkpoint."
            ),
            [
                "Fake valid empty and nonempty pages, retain ordering and optional filters.",
                "Reject null, object, invalid JSON and a malformed second page. "
                "Verify no success marker advances. Preserve authorization failure "
                "and rate-limit handling.",
            ],
        )
    return (
        "Guard response fields before consuming them",
        (
            "Validate HTTP 200 and the object before accessing "
            + ", ".join(e.fields)
            + ". Honor required and nullable fields independently. Check nested "
            "consumers separately. Preserve the existing non-success branches. "
            "Do not publish incomplete values."
        ),
        [
            "Keep valid response and documented nullable fields working.",
            "Fake missing and mistyped keys and malformed JSON. Verify no "
            "invalid output reaches storage. Check existing error behavior "
            "separately.",
        ],
    )


def review(b: Bundle, files: dict[str, bytes], pin: str) -> Review:
    require(
        b.binding() == pin and b.manifest == {k: digest(v) for k, v in files.items()},
        "Input binding mismatch",
    )
    require(
        b.matrix.rules_version == "gap-rules-1.26"
        and b.matrix.snapshot_hash == b.cap.snapshot_hash
        and b.spec.doc_bundle_hash == b.matrix.doc_bundle_hash,
        "Unsupported parent evidence",
    )
    build_plan_facts(b.spec, b.matrix, b.cap, set(files))
    check_draft(b.matrix, b.plan)
    idx = b.cap.repository_index
    if (
        not idx
        or b.spec.conflicts
        or b.cap.coverage.truncated
        or b.cap.coverage.syntax_error_files
        or b.cap.coverage.version_mismatch_files
    ):
        return Review((), (), ("Incomplete scan or conflicting contract. No new scope.",))
    declared = {(s.path, s.name, s.start, s.end) for s in idx.symbols if s.kind == "method"}
    indexed = {
        f.path for f in idx.files if f.state == "parsed" and f.sha256 == b.manifest.get(f.path)
    }
    functions = [
        m
        for k in sorted(indexed)
        if safe_php_path(k) and k in files and ("/app/" in "/" + k or "/src/" in "/" + k)
        for m in methods(k, files[k])
        if (m.path, m.name, m.line, m.node.end_point.row + 1) in declared
    ]
    names = Counter(m.name.lower() for m in functions)
    funcs = {m.name: m for m in functions if names[m.name.lower()] == 1}
    bindings = [x for f in funcs.values() for site in sites(f) if (x := bind(site, b.spec, files))]
    count = Counter(x.operation for x in bindings)
    rows = {
        i.service_spec_fact.fact_key: i for i in b.matrix.items if i.doc_evidence and i.actionable
    }
    reviews = (
        {d.requirement_id: d.kind for d in b.plan.plan_review.dispositions}
        if b.plan.plan_review
        else {}
    )
    tasks: list[Task] = []
    notes = []
    advice: dict[str, str] = {}
    limits = []
    priority = {"POST": 0, "GET": 1, "PUT": 2, "PATCH": 2}
    for ob in sorted(bindings, key=lambda x: priority[x.site.verb]):
        s = ob.site
        op = ob.operation
        ep = next(e for e in b.spec.endpoints if e.method.upper() + " " + e.path == op)
        notes.append(f"{op} · {ob.certainty} · {ob.source} · {s.transport.cite(s.node)} · {s.auth}")
        if count[op] != 1:
            limits.append(f"{op} multiple candidate clients. Review ownership.")
            continue
        chain = trace(ob, funcs, b)
        proof = s.transport.cite(s.node)
        advice[op] = (
            f"{proof} matches by {ob.certainty} evidence. {ob.source}. "
            "Verify the effective route with a recorded fake before changing dispatch."
        )
        advice[op + " auth"] = (
            f"{s.auth} at {proof}. Verify grant, scopes, expiry and refresh separately."
        )
        for param in ep.parameters:
            if param.location == "path":
                advice[op + " " + param.name] = (
                    f"{ob.source}. Verify binding and encoding of {param.name} at {proof}."
                )
        for reply in ep.responses:
            if not reply.status_code.startswith("2"):
                for content in reply.schemas_by_content_type:
                    key = op + " " + reply.status_code + " " + content
                    advice[key] = (
                        f"Fake HTTP {reply.status_code} ({content}) at {proof}. Check the body "
                        "before consuming it. Verify failure propagation without logging payloads."
                    )
        findings = [identity(ob, funcs), consume(ob, ep, funcs)]
        for evidence in findings:
            if not evidence:
                continue
            id_issue = evidence.kind == "remote_identity"
            key = op + " " + (evidence.fields[0] if id_issue else "responses")
            item = rows.get(key)
            if not item or reviews.get(item.requirement_id) != "investigation":
                continue
            codes = [z.status_code for z in ep.responses if z.status_code.startswith("2")]
            if len(codes) != 1:
                continue
            rid = item.requirement_id
            title, description, criteria = guidance(evidence, s.verb, codes[0])
            if id_issue:
                success = next(z for z in ep.responses if z.status_code == codes[0])
                shape = success.schemas_by_content_type.get("application/json", {})
                suffix = evidence.fields[0].rsplit("_", 1)[-1]
                if (
                    suffix != "id"
                    and suffix in shape.get("required", [])
                    and "id" in shape.get("required", [])
                    and suffix.isidentifier()
                ):
                    description += (
                        f" The success schema distinguishes {suffix} from id. Verify that "
                        f"{suffix} binds to {evidence.fields[0]} before backfilling. "
                        "Quarantine conflicting mappings for manual reconciliation."
                    )
            paths = list(dict.fromkeys([evidence.method.path, s.transport.path]))
            deps = []
            blockers = []
            if ob.certainty != "literal":
                blockers.append(ob.source)
            if s.verb != "GET":
                blockers.append(
                    "Confirm remote identity, persistence boundaries and queue retry "
                    "policy before implementation. No automatic write patch."
                )
            if id_issue:
                deps = [
                    t.plan.step_id
                    for t in tasks
                    if t.binding.site.verb == "POST"
                    and t.binding.operation.split(" ", 1)[1] == ep.path.rsplit("/", 1)[0]
                    and t.binding.source.split(" + ")[0] == ob.source.split(" + ")[0]
                ]
            elif s.verb in {"PATCH", "PUT"}:
                deps = [
                    t.plan.step_id
                    for t in tasks
                    if t.binding.operation == op and t.evidence.kind == "remote_identity"
                ]
            order = len(b.plan.api_integration_steps) + len(tasks) + 1
            step = PlanStepDraft(
                step_id=f"STEP-{order:02}",
                step_order=order,
                title=title,
                description=description,
                affected_files=paths,
                target_requirement_ids=[rid],
                depends_on=deps,
                acceptance_criteria=criteria,
                doc_source_ids=sorted({str(x.source_id) for x in item.doc_evidence}),
            )
            tests = tuple(
                sorted(
                    k
                    for k, raw in files.items()
                    if "/tests/" in "/" + k
                    and k.endswith("Test.php")
                    and (
                        evidence.method.owner.encode() in raw
                        or ("->" + evidence.method.name.split("::")[-1] + "(").encode() in raw
                        and evidence.method.owner.split("\\")[-1].encode() in raw
                    )
                )
            )[:6]
            tasks.append(
                Task(
                    step,
                    ob,
                    evidence,
                    tuple(dict.fromkeys((*chain, *evidence.linked))),
                    tests,
                    tuple(blockers),
                )
            )
        if s.verb == "GET":
            mapped = query_notes(
                ob, funcs, [x.name for x in ep.parameters if x.location == "query"]
            )
            notes.extend(mapped)
            for param in ep.parameters:
                if param.location != "query":
                    continue
                witnesses = [entry for entry in mapped if entry.startswith(param.name + " ")]
                if witnesses:
                    advice[op + " " + param.name] = (
                        ". ".join(witnesses) + ". Preserve the mapping and test both boundaries."
                    )
                elif not param.required:
                    advice[op + " " + param.name] = (
                        "Optional. No direct mapping established in this trace. "
                        "Do not add it without a business requirement."
                    )
    require(
        len({x.plan.target_requirement_ids[0] for x in tasks}) == len(tasks),
        "Conflicting review scope",
    )
    return Review(tuple(tasks), tuple(notes), tuple(limits), tuple(sorted(advice.items())))
