"""Bound receiver/evidence joins separately for each concrete outbound owner."""

import logging
from collections import defaultdict
from dataclasses import dataclass, field

from app.schemas.capability_map import (
    AstMethodCall,
    AstStaticCall,
    ExternalHttpCallCapability,
    ProviderBudget,
)


@dataclass
class _Usage:
    files: set[str] = field(default_factory=set)
    methods: set[str] = field(default_factory=set)
    units: int = 0
    calls: int = 0
    exhausted: set[str] = field(default_factory=set)


class ProviderWork:
    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("Provider work limit must be positive")
        self.limit = limit
        self.work: dict[str, _Usage] = defaultdict(_Usage)

    def reserve(self, path: str, call: AstMethodCall | AstStaticCall) -> bool:
        symbol = call.symbol_name or path
        usage = self.work[symbol.partition("::")[0]]
        usage.files.add(path)
        usage.methods.add(symbol)
        usage.calls += 1
        flow = call.outbound.flow if call.outbound else None
        units = 1 + (len(flow.payload_sources) + len(flow.payload_guards) if flow else 0)
        if usage.units + units > self.limit:
            self.exhaust(path, call, "receiver")
            return False
        usage.units += units
        return True

    def exhaust(self, path: str, call: AstMethodCall | AstStaticCall, kind: str) -> None:
        owner = (call.symbol_name or path).partition("::")[0]
        self.work[owner].exhausted.add(f"{kind} at {path}:{call.line_start}")

    def summary(self, clients: list[ExternalHttpCallCapability]) -> list[ProviderBudget]:
        for client in clients:
            if client.caller_symbol and client.evidence:
                owner = client.caller_symbol.partition("::")[0]
                usage = self.work[owner]
                usage.files.add(client.evidence[0].file_path)
                if not client.call_site_id and not client.outbound_flow:
                    usage.methods.add(client.caller_symbol)
                    usage.calls += 1
                    if usage.units < self.limit:
                        usage.units += 1
                    else:
                        ref = client.evidence[0]
                        usage.exhausted.add(f"legacy at {ref.file_path}:{ref.line_start}")
        results = []
        for owner, usage in sorted(self.work.items()):
            if usage.exhausted:
                logging.getLogger(__name__).warning(
                    "provider_work_incomplete",
                    extra={
                        "units": usage.units,
                        "limit": self.limit,
                        "affected_calls": len(usage.exhausted),
                    },
                )
            results.append(
                ProviderBudget(
                    owner=owner,
                    files=sorted(usage.files),
                    methods=len(usage.methods),
                    calls=usage.calls,
                    units=usage.units,
                    limit=self.limit,
                    exhausted=sorted(usage.exhausted),
                )
            )
        return results
