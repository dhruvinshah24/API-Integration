"""Repository-wide PHP symbol resolution, inheritance, traits, and property type lookup."""

from __future__ import annotations

import re
from collections import defaultdict

from app.schemas.capability_map import (
    AstClassLike,
    AstFunction,
    FactConfidence,
    PhpAstScannerResult,
    PhpParsedFileAst,
)

_SCALAR_TYPES = frozenset(
    {"string", "int", "float", "bool", "array", "mixed", "callable", "iterable", "object", "void"}
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\\]*$")


class SymbolResolver:
    """Deterministic cross-file PHP symbol, import, trait, and property type table."""

    def __init__(self, ast_result: PhpAstScannerResult) -> None:
        self.classes_by_fqn: dict[str, AstClassLike] = {}
        self.file_by_fqn: dict[str, str] = {}
        self._file_ast_by_fqn: dict[str, PhpParsedFileAst] = {}
        self.classes_by_short: dict[str, list[AstClassLike]] = defaultdict(list)
        self.functions_by_fqn: dict[str, AstFunction] = {}
        self._use_by_file: dict[str, dict[str, str]] = {}
        self._prop_types_by_fqn: dict[str, dict[str, str]] = {}
        self._exact_classes: dict[str, list[AstClassLike]] = defaultdict(list)

        for file_ast in ast_result.files:
            use_map: dict[str, str] = {}
            for imp in file_ast.use_imports:
                if imp.kind == "normal":
                    use_map[imp.alias.lower()] = imp.fqn.lstrip("\\")
            self._use_by_file[file_ast.relative_path] = use_map

            for decl in file_ast.declarations:
                fqn_norm = decl.fqn.lstrip("\\")
                self.classes_by_fqn[fqn_norm] = decl
                self._exact_classes[fqn_norm.lower()].append(decl)
                self.file_by_fqn[fqn_norm] = file_ast.relative_path
                self._file_ast_by_fqn[fqn_norm] = file_ast
                self.classes_by_short[decl.name].append(decl)

            for fn in file_ast.functions:
                self.functions_by_fqn[fn.fqn.lstrip("\\")] = fn

        for file_ast in ast_result.files:
            for decl in file_ast.declarations:
                fqn_norm = decl.fqn.lstrip("\\")
                props: dict[str, str] = {}
                for prop in decl.properties:
                    if prop.type_hint and prop.type_hint.lower() not in _SCALAR_TYPES:
                        resolved_t, _ = self.resolve_class_ref(prop.type_hint, file_ast)
                        props[prop.name] = resolved_t
                for method in decl.methods:
                    if method.name == "__construct":
                        for param in method.params:
                            raw_t = param.type_hint or method.docblock_types.get(param.name)
                            if raw_t and raw_t.lower() not in _SCALAR_TYPES:
                                resolved_t, _ = self.resolve_class_ref(raw_t, file_ast)
                                props.setdefault(param.name, resolved_t)
                self._prop_types_by_fqn[fqn_norm] = props

    def resolve_class_ref(
        self,
        raw_name: str,
        file_ast: PhpParsedFileAst,
    ) -> tuple[str, FactConfidence]:
        """Resolve short/aliased class name against `use` imports, namespace, and repo index."""
        cleaned = raw_name.strip().removesuffix("::class")
        if not cleaned:
            return raw_name, "inferred"
        if cleaned.startswith("\\"):
            return cleaned.lstrip("\\"), "documented"

        use_map = self._use_by_file.get(file_ast.relative_path, {})
        head, sep, tail = cleaned.partition("\\")
        if alias := use_map.get(head.lower()):
            resolved = f"{alias}{sep}{tail}" if sep else alias
            return resolved, "documented"

        if file_ast.namespace:
            ns_candidate = f"{file_ast.namespace.lstrip(chr(92))}\\{cleaned}"
            if ns_candidate in self.classes_by_fqn:
                return ns_candidate, "documented"

        if cleaned in self.classes_by_fqn:
            return cleaned, "documented"

        short_candidates = self.classes_by_short.get(cleaned, [])
        if len(short_candidates) == 1:
            return short_candidates[0].fqn.lstrip("\\"), "inferred"

        return cleaned, "inferred"

    def resolve_handler_hint(
        self,
        arg: str | None,
        file_ast: PhpParsedFileAst,
    ) -> tuple[str | None, str | None, FactConfidence]:
        """Resolve route handler expression into `(handler_symbol, class_fqn, confidence)`."""
        if not arg:
            return None, None, "inferred"

        if arg.startswith("array(") and arg.endswith(")"):
            inner = arg[6:-1]
            parts = [p.strip() for p in inner.split(",") if p.strip()]
            if len(parts) >= 2:
                cls_resolved, conf = self.resolve_class_ref(parts[0], file_ast)
                return f"{cls_resolved}::{parts[1]}", cls_resolved, conf

        if "@" in arg and not arg.startswith("/"):
            cls_part, _, method_part = arg.partition("@")
            cls_resolved, _ = self.resolve_class_ref(cls_part, file_ast)
            return f"{cls_resolved}::{method_part}", cls_resolved, "inferred"

        if arg.endswith("::class") and not arg.startswith("/"):
            cls_resolved, conf = self.resolve_class_ref(arg, file_ast)
            decl = self.classes_by_fqn.get(cls_resolved)
            if decl and any(m.name == "__invoke" for m in decl.methods):
                return f"{cls_resolved}::__invoke", cls_resolved, conf
            return cls_resolved, cls_resolved, conf

        if "::" in arg and not arg.startswith("/"):
            cls_part, _, method_part = arg.partition("::")
            cls_resolved, conf = self.resolve_class_ref(cls_part, file_ast)
            return f"{cls_resolved}::{method_part}", cls_resolved, conf

        if _IDENT_RE.match(arg):
            cls_resolved, _ = self.resolve_class_ref(arg, file_ast)
            decl = self.classes_by_fqn.get(cls_resolved)
            if decl and any(m.name == "__invoke" for m in decl.methods):
                return f"{cls_resolved}::__invoke", cls_resolved, "inferred"
            return cls_resolved, cls_resolved, "inferred"

        return None, None, "inferred"

    def get_ancestors_and_traits(self, class_fqn: str, *, max_depth: int = 6) -> list[str]:
        """Return ordered unique ancestor classes and traits (BFS, cycle-safe)."""
        start = class_fqn.lstrip("\\")
        visited: set[str] = {start}
        queue: list[tuple[str, int]] = [(start, 0)]
        ordered: list[str] = []

        while queue:
            cur, depth = queue.pop(0)
            if depth >= max_depth:
                continue
            decl = self.classes_by_fqn.get(cur)
            if decl is None:
                continue
            next_refs: list[str] = []
            if decl.extends:
                next_refs.extend(
                    p.strip().lstrip("\\") for p in decl.extends.split(",") if p.strip()
                )
            next_refs.extend(tr.lstrip("\\") for tr in decl.traits_used)
            decl_file_ast = self._file_ast_by_fqn.get(cur)
            for raw_ref in next_refs:
                ref = (
                    self.resolve_class_ref(raw_ref, decl_file_ast)[0]
                    if decl_file_ast is not None
                    else raw_ref
                ).lstrip("\\")
                if ref not in visited:
                    visited.add(ref)
                    ordered.append(ref)
                    queue.append((ref, depth + 1))

        return ordered

    def get_property_type(self, class_fqn: str, prop_name: str) -> str | None:
        """Look up typed property/promoted-constructor parameter across class & ancestors."""
        norm = class_fqn.lstrip("\\")
        if prop_name in self._prop_types_by_fqn.get(norm, {}):
            return self._prop_types_by_fqn[norm][prop_name]
        for anc in self.get_ancestors_and_traits(norm):
            if prop_name in self._prop_types_by_fqn.get(anc, {}):
                return self._prop_types_by_fqn[anc][prop_name]
        return None

    def resolve_property_call_target(
        self,
        *,
        object_expr: str,
        method_name: str,
        enclosing_symbol: str | None,
    ) -> tuple[str | None, FactConfidence]:
        """Resolve `$this->prop->method()` into `TargetClass::method` when typed."""
        if not enclosing_symbol or "::" not in enclosing_symbol:
            return None, "inferred"
        if not object_expr.startswith("$this->"):
            return None, "inferred"
        prop_path = object_expr[len("$this->") :]
        if "->" in prop_path or "{" in prop_path:
            return None, "inferred"
        enclosing_cls = enclosing_symbol.split("::", 1)[0].lstrip("\\")
        target_cls = self.get_property_type(enclosing_cls, prop_path)
        if not target_cls:
            return None, "inferred"
        target_decl = self.classes_by_fqn.get(target_cls.lstrip("\\"))
        if target_decl is not None:
            has_method = any(m.name == method_name for m in target_decl.methods)
            if not has_method:
                for anc in self.get_ancestors_and_traits(target_cls):
                    anc_decl = self.classes_by_fqn.get(anc)
                    if anc_decl and any(m.name == method_name for m in anc_decl.methods):
                        has_method = True
                        break
            return f"{target_cls}::{method_name}", "documented" if has_method else "inferred"
        return f"{target_cls}::{method_name}", "inferred"

    def resolve_local_receiver_call(
        self, receiver: str, method: str, *, private_this: bool
    ) -> str | None:
        """Resolve a unique direct method on a constructed local or a private self-call."""
        matches = self._exact_classes.get(receiver.lstrip("\\").lower(), [])
        if len(matches) != 1 or matches[0].kind != "class" or matches[0].is_abstract:
            return None
        (declaration,) = matches
        declared = [item for item in declaration.methods if item.name.lower() == method.lower()]
        visibility = "private" if private_this else "public"
        if len(declared) != 1 or declared[0].visibility != visibility or declared[0].is_static:
            return None
        return f"{declaration.fqn}::{declared[0].name}"

    def is_declared_receiver(self, receiver: str) -> bool:
        return receiver.lstrip("\\").lower() in self._exact_classes
