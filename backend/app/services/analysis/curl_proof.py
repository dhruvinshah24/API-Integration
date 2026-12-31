"""Recover a concrete handle and two narrowly defined defects, never a dynamic origin."""

from __future__ import annotations

import hashlib
import re

from app.schemas.capability_map import (
    CapabilityMap,
    CurlDefectProof,
    ExternalHttpCallCapability,
    RequestObservation,
)
from app.services.analysis.site_evidence import _SKIP


def _verified_client(
    cap: CapabilityMap, site: RequestObservation, sources: dict[str, bytes]
) -> ExternalHttpCallCapability | None:
    index = cap.repository_index
    inputs = site.url_inputs
    if (
        not index
        or not inputs
        or len(site.evidence) != 2
        or site.transport != "cURL handle"
        or site.method != "GET"
        or not site.origin
        or not site.origin.startswith("https://")
        or "{" in site.path_shape
        or not inputs.evidence
    ):
        return None
    anchor, init = site.evidence
    path = anchor.file_path
    callers = [x.ref for x in site.flow if x.kind == "caller"]
    if len(callers) != 1 or not any(x.kind == "transport" and x.ref == anchor for x in site.flow):
        return None
    caller = callers[0]
    ref = inputs.evidence[0]
    if not path.endswith(".php") or not caller.file_path.endswith("app/Http/routes.php"):
        return None
    folder = caller.file_path.removesuffix("app/Http/routes.php")
    if folder and not folder.endswith("/"):
        return None
    files = {i.path: i for i in index.files}
    if len(files) != len(index.files):
        return None
    for file, role in [(path, "controller"), (caller.file_path, "routes")]:
        raw = sources.get(file)
        entry = files.get(file)
        if (
            not raw
            or not entry
            or entry.role != role
            or entry.state != "parsed"
            or set(file.lower().split("/")) & _SKIP
            or hashlib.sha256(raw).hexdigest() != entry.sha256
        ):
            return None
    if any(
        x.repo_source_id != cap.repo_source_id for x in [anchor, init, caller, *inputs.evidence]
    ):
        return None
    if not anchor.symbol_name or anchor.line_start != anchor.line_end:
        return None
    full = "App\\Http\\Controllers\\" + anchor.symbol_name
    if not re.fullmatch(r"App\\Http\\Controllers\\[A-Za-z_]\w*::[A-Za-z_]\w*", full):
        return None
    cls, method = anchor.symbol_name.split("::")
    if path != folder + "app/Http/Controllers/" + cls + ".php":
        return None
    declarations = [
        m for m in index.symbols if m.kind == "method" and m.name.casefold() == full.casefold()
    ]
    if len(declarations) != 1 or declarations[0].path != path or declarations[0].name != full:
        return None
    fn = declarations[0]
    if not all(
        ev.file_path == path
        and ev.symbol_name == anchor.symbol_name
        and 1 <= fn.start <= ev.line_start <= ev.line_end <= fn.end
        for ev in [anchor, init, *inputs.evidence]
    ):
        return None
    code = sources[path].decode("utf8", "replace")
    routes = sources[caller.file_path].decode("utf8", "replace")
    if re.search(
        r"\b(?:use\s+function|function\s+(?:curl_\w+|htmlentities|htmlspecialchars|json_decode)\b)",
        code,
        re.I,
    ):
        return None
    if re.search(r"\b(?:namespace|class\s+Route|use\s+[^;]*Route\s*;)", routes):
        return None
    if not 1 <= caller.line_start <= len(routes.splitlines()) or fn.end > len(code.splitlines()):
        return None
    route = routes.splitlines()[caller.line_start - 1].strip()
    if not re.fullmatch(
        r"Route::(?:get|post)\(\s*'[^']+'\s*,\s*'" + re.escape(cls + "@" + method) + r"'\s*\);",
        route,
    ):
        return None
    lines = code.splitlines()
    body = "\n".join(lines[fn.start - 1 : fn.end])
    if (
        not re.search(r"\bpublic\s+function\s+" + re.escape(method) + r"\s*\(", body)
        or len(re.findall(r"\bcurl_exec\s*\(", body)) != 1
        or len(re.findall(r"\bcurl_init\s*\(", body)) != 1
    ):
        return None
    # Verify the exact variable from this initializer through the consumer.
    # Reject handle aliases, extra options and alternative control paths.
    start = lines[init.line_start - 1].strip()
    opening = re.fullmatch(r"(\$\w+)\s*=\s*curl_init\(\s*(\$\w+)\s*\);", start)
    if not opening or not (
        ref.line_end + 1 == init.line_start == init.line_end < anchor.line_start
    ):
        return None
    handle, url = opening.groups()
    if not re.match(r"\s*" + re.escape(url) + r"\s*=", lines[ref.line_start - 1]):
        return None
    dispatch = re.fullmatch(
        r"(\$\w+)\s*=\s*curl_exec\(\s*" + re.escape(handle) + r"\s*\);",
        lines[anchor.line_start - 1].strip(),
    )
    if not dispatch or dispatch[1] == handle:
        return None
    options = "".join(lines[init.line_end : anchor.line_start - 1])
    if (
        not re.fullmatch(
            r"\s*curl_setopt_array\(\s*"
            + re.escape(handle)
            + r"\s*,\s*(?:array\(|\[)\s*(?:CURLOPT_(?:RETURNTRANSFER|USERAGENT)\s*=>\s*"
            r"(?:1|true|'[\w .-]+')\s*,?\s*){1,2}[\]\)]\s*\);\s*",
            options,
        )
        or len(re.findall(r"CURLOPT_RETURNTRANSFER\s*=>\s*(?:1|true)\b", options)) != 1
    ):
        return None
    escaped = None
    if (
        len(inputs.html_escaped) == 1
        and len(inputs.evidence) == 2
        and inputs.evidence[1].line_start >= fn.start + 2
    ):
        at = inputs.evidence[1].line_start
        arg = re.fullmatch(
            r"(\$\w+)\s*=\s*(?:htmlentities|htmlspecialchars)\(\s*\1\s*(?:,[^;]*)?\);",
            lines[at - 1].strip(),
        )
        if (
            arg
            and at >= fn.start + 1
            and re.fullmatch(
                re.escape(arg[1]) + r"\s*=\s*\$\w+::get\(\s*'[\w.-]+'\s*\);", lines[at - 2].strip()
            )
        ):
            escaped = inputs.html_escaped[0]
    member = None
    hazard = [x.ref for x in site.flow if x.kind == "unchecked"]
    if (
        len(hazard) == 1
        and hazard[0].file_path == path
        and hazard[0].line_start == anchor.line_start + 3
    ):
        value = re.escape(dispatch[1])
        tail = "".join(lines[anchor.line_start : anchor.line_start + 3])
        read = re.fullmatch(
            r"\s*curl_close\(\s*"
            + re.escape(handle)
            + r"\s*\);\s*"
            + value
            + r"\s*=\s*json_decode\(\s*"
            + value
            + r"\s*\);\s*\$\w+\s*=\s*"
            + value
            + r"->(?:\{'([A-Za-z_]\w*)'\}|([A-Za-z_]\w*))\s*;\s*",
            tail,
        )
        if read:
            member = read[1] or read[2]
    if not escaped and not member:
        return None
    proof = CurlDefectProof(escaped_key=escaped, unchecked_property=member)
    identity = "|".join([cap.snapshot_hash, path, str(anchor.line_start), full, handle])
    return ExternalHttpCallCapability(
        client_library="curl",
        caller_symbol=full,
        php_method="curl_exec",
        http_method="GET",
        receiver_identity=handle,
        call_site_id="curl-" + hashlib.sha256(identity.encode()).hexdigest(),
        target_url_or_expr=site.origin + site.path_shape,
        is_dynamic_target=False,
        evidence=[anchor.model_copy(update={"symbol_name": full})],
        invocation_evidence=[caller],
        implementation_status="explicitly_implemented",
        confidence="documented",
        curl_defect=proof,
    )


def register_repair_clients(cap: CapabilityMap, sources: dict[str, bytes]) -> None:
    idx = cap.repository_index
    if (
        cap.framework_detection.primary_framework != "laravel"
        or not idx
        or idx.snapshot_hash != cap.snapshot_hash
        or cap.coverage.truncated
        or cap.coverage.syntax_error_files
        or cap.coverage.version_mismatch_files
        or len(idx.observations) >= 512
    ):
        return
    for site in idx.observations:
        if site.transport != "cURL handle":
            continue
        if (
            sum(
                v.method == site.method and v.path_shape == site.path_shape
                for v in idx.observations
            )
            != 1
        ):
            continue
        candidate = _verified_client(cap, site, sources)
        if candidate and not any(
            other.caller_symbol == candidate.caller_symbol
            or other.target_url_or_expr == candidate.target_url_or_expr
            for other in cap.external_http_clients
        ):
            cap.external_http_clients.append(candidate)
