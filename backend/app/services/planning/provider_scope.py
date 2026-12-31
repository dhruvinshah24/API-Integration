"""Project outbound evidence without renumbering original provenance references."""

from collections.abc import Callable
from dataclasses import replace

from app.schemas.capability_map import CapabilityMap, ExternalHttpCallCapability
from app.services.planning.provenance_validator import IndexedCapabilities


def scope_providers(
    cap: CapabilityMap,
    index: IndexedCapabilities,
    bases: set[str],
    matches: Callable[[str, str], bool],
) -> tuple[CapabilityMap, IndexedCapabilities, list[str]]:
    def owner(c: ExternalHttpCallCapability) -> str:
        return (c.caller_symbol or "").partition("::")[0]

    def target(c: ExternalHttpCallCapability) -> bool:
        url = c.target_url_or_expr or ""
        return any(matches(base, url) for base in bases)

    calls = cap.external_http_clients
    targets = {owner(c) for c in calls if target(c)}
    budgets = cap.coverage.provider_budgets
    scoped = bool(
        targets
        and bases
        and (
            any(c.outbound_flow and c.outbound_flow.receiver_url and target(c) for c in calls)
            or any(
                not target(c) and (c.target_url_or_expr or "").startswith(("http://", "https://"))
                for c in calls
            )
        )
    )
    # Never ignore exhausted work on a known caller or shared transport.
    targets.update(
        e.symbol_name.partition("::")[0]
        for c in calls
        if target(c)
        for e in c.invocation_evidence
        if e.symbol_name
    )
    affected = [
        b for b in budgets if b.exhausted and (not scoped or b.owner in targets or not b.methods)
    ]
    problems = [
        f"{b.owner}: {b.calls} calls inspected, {b.units}/{b.limit} units. "
        f"Incomplete {', '.join(b.exhausted[:5])}. Verify affected operations manually."
        for b in affected
    ]
    if not scoped:
        return cap, index, problems
    # A relative URL or auth hint alone cannot establish ownership. A shared
    # transport may participate when its actual target matches the service.
    keep = [i for i, c in enumerate(calls) if target(c)]
    selected = [calls[i] for i in keep]
    paths = {e.file_path for c in selected for e in c.evidence + c.invocation_evidence}
    coverage = cap.coverage.model_copy(
        update={
            "unresolved_dynamic_constructs": [
                x for x in cap.coverage.unresolved_dynamic_constructs if x.file_path in paths
            ],
            "limitations": [
                x
                for x in cap.coverage.limitations
                if not x.startswith("Outbound data-flow budget exhausted")
            ],
        }
    )
    updates: dict[str, object] = {"external_http_clients": selected, "coverage": coverage}
    ids = {"http_client_ids": [index.http_client_ids[i] for i in keep]}
    for section, attr in [
        ("auth_and_middleware", "auth_ids"),
        ("config_references", "config_ids"),
        ("responses_and_errors", "response_ids"),
        ("validation_rules", "validation_ids"),
    ]:
        values = getattr(cap, section)
        positions = [
            i
            for i, obj in enumerate(values)
            if obj.evidence
            and all(
                e.file_path in paths
                and e.symbol_name
                and e.symbol_name.partition("::")[0] in targets
                for e in obj.evidence
            )
        ]
        updates[section] = [values[i] for i in positions]
        ids[attr] = [getattr(index, attr)[i] for i in positions]
    return (
        cap.model_copy(update=updates),
        replace(
            index,
            http_client_ids=ids["http_client_ids"],
            auth_ids=ids["auth_ids"],
            config_ids=ids["config_ids"],
            response_ids=ids["response_ids"],
            validation_ids=ids["validation_ids"],
        ),
        problems,
    )
