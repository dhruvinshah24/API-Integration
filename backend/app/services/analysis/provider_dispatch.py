"""Trace statically visible provider branches without granting runtime reachability."""

from collections import defaultdict

from app.schemas.capability_map import (
    AstClassLike,
    PhpAstScannerResult,
    ProviderBranch,
    is_phpunit_test_path,
)


class DispatchIndex:
    def __init__(self, ast: PhpAstScannerResult):
        self.builders: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.classes: dict[str, list[tuple[str, AstClassLike]]] = defaultdict(list)
        self.paths: dict[tuple[str, str], list[tuple[str, str, str | None]]] = defaultdict(list)
        if ast.truncated:
            return
        for f in ast.files:
            if (
                is_phpunit_test_path(f.relative_path)
                or f.parse_errors
                or f.version_compatibility_mismatch
            ):
                continue
            for cls in f.declarations:
                self.classes[cls.fqn.lower()].append((f.relative_path, cls))
        for file in ast.files:
            if (
                is_phpunit_test_path(file.relative_path)
                or file.parse_errors
                or file.version_compatibility_mismatch
            ):
                continue
            hooks = {
                f"{c.fqn}::boot"
                for c in file.declarations
                if c.extends == r"Illuminate\Support\ServiceProvider"
                and any(
                    m.name == "boot" and m.visibility == "public" and not m.is_static
                    for m in c.methods
                )
            }
            invoked = {
                f"{c.local_receiver_class}::{c.method_name}"
                for c in file.method_calls
                if c.symbol_name in hooks
                and c.local_receiver_is_this
                and c.dispatch_path == "direct"
            }
            for call in file.method_calls:
                if not call.symbol_name:
                    continue
                if call.handler_class and call.registration_builder and call.symbol_name in invoked:
                    self.builders[call.handler_class.lower()].append(
                        (
                            f"{file.relative_path}:{call.line_end} {call.symbol_name}",
                            call.registration_builder,
                        )
                    )
                if not call.selector_method or not call.receiver_root_class:
                    continue
                types = self.classes.get(call.receiver_root_class.lower(), [])
                if len(types) != 1:
                    continue
                path, owner = types[0]
                for member in owner.methods:
                    selector = member.selector
                    if member.name != call.selector_method or not selector:
                        continue
                    contract = selector.contract.lower()
                    decls = self.classes.get(contract, [])
                    if len(decls) != 1 or decls[0][1].kind != "interface":
                        continue
                    if any(
                        m.name == call.method_name and not m.is_static for m in decls[0][1].methods
                    ):
                        self.paths[contract, call.method_name].append(
                            (
                                f"{path}:{selector.line} {owner.fqn}::{member.name}"
                                f" via {selector.property}",
                                f"{file.relative_path}:{call.line_start} {call.symbol_name}",
                                selector.prefix,
                            )
                        )

    def _binding(self, owner: str, builder: str, prefix: str | None) -> str:
        entries = self.classes.get(builder.lower(), [])
        if len(entries) != 1:
            return "Registry definition unavailable or ambiguous."
        path, registry = entries[0]
        facts = registry.receiver_facts
        if not facts or not facts.registry_prefix or not facts.registry_line or not prefix:
            return "Registry write or selector prefix not established."
        if prefix != facts.registry_prefix:
            return "Registry write and selector prefix differ. Check configuration."
        handler = self.classes[owner.lower()][0][1].receiver_facts
        if not handler or not handler.provider_id:
            return "Dynamic registration ID unresolved."
        key = handler.provider_id
        for other, registrations in self.builders.items():
            if other == owner.lower():
                continue
            for _, other_builder in registrations:
                for _, declaration in self.classes.get(other_builder.lower(), []):
                    if (declaration.receiver_facts
                            and declaration.receiver_facts.registry_prefix == prefix
                            and any(c.receiver_facts and c.receiver_facts.provider_id == key
                                    for _, c in self.classes.get(other, []))):
                        return "Duplicate registry key. Final writer unverified."
        return (f"Conditional key match {prefix}.{key}.handler -> {owner} "
                f"via {path}:{facts.registry_line}. "
                "Verify boot order, overrides and runtime value.")

    def branch(self, symbol: str) -> ProviderBranch | None:
        owner, _, method = symbol.partition("::")
        key = owner.lower()
        registrations = self.builders.get(key, [])
        if len(registrations) != 1:
            return None
        registration, builder = registrations[0]
        contracts = set()
        seen: set[str] = set()
        while key:
            types = self.classes.get(key, [])
            if len(types) != 1 or key in seen or len(seen) >= 16:
                return None
            _, cls = types[0]
            if not seen and (
                cls.is_abstract
                or not any(
                    m.name == method and m.visibility == "public" and not m.is_static
                    for m in cls.methods
                )
            ):
                return None
            seen.add(key)
            if not cls.receiver_facts:
                return None
            contracts.update(cls.receiver_facts.interfaces)
            key = (cls.receiver_facts.parent or "").lower()
        matches = [
            (contract, selector, caller, prefix)
            for contract in contracts
            for selector, caller, prefix in self.paths.get((contract.lower(), method), ())
        ]
        if len(matches) != 1:
            return None
        contract, selector, caller, prefix = matches[0]
        return ProviderBranch(
            contract=contract,
            registration=registration,
            selector=selector,
            caller=caller,
            registry=builder,
            binding_trace=self._binding(owner, builder, prefix),
            registry_declared=len(self.classes.get(builder.lower(), [])) == 1,
        )
