"""Strict Pydantic schemas for PHP AST parser output and language-neutral CapabilityMap."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

_PHPUNIT_PATH = re.compile(r"(?:[^/]+/)?tests/(?:[^/]+/)*[^/]+Test\.php", re.IGNORECASE)


def is_phpunit_test_path(path: str) -> bool:
    return _PHPUNIT_PATH.fullmatch(path) is not None

FactConfidence = Literal["documented", "inferred", "unknown"]
ImplementationStatus = Literal[
    "explicitly_implemented",
    "partially_implemented",
    "inferred",
    "unknown",
]
CodeExtractionMethod = Literal[
    "php_ast",
    "composer_manifest",
    "config_file",
    "framework_adapter_laravel",
    "framework_adapter_symfony",
]

# ---------------------------------------------------------------------------
# Raw PHP AST scanner JSON contract (`docker/php-ast-parser/bin/parse_repo.php`)
# ---------------------------------------------------------------------------


class AstParseErrorRecord(BaseModel):
    """Syntax error recorded by nikic/php-parser on a target PHP source file."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstUseImport(BaseModel):
    """PHP `use` / group `use` import declaration."""

    model_config = ConfigDict(extra="forbid")

    fqn: str
    alias: str
    kind: Literal["normal", "function", "constant"]
    namespace: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstAttribute(BaseModel):
    """PHP 8 attribute reference (`#[...]`)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    str_args: list[str] = Field(default_factory=list)
    named_args: dict[str, str] = Field(default_factory=dict)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstParam(BaseModel):
    """Function or method parameter declaration."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type_hint: str | None = None
    has_default: bool = False
    is_promoted: bool = False


class AstProperty(BaseModel):
    """Class property declaration."""

    model_config = ConfigDict(extra="forbid")

    name: str
    visibility: Literal["public", "protected", "private"] = "public"
    type_hint: str | None = None
    is_static: bool = False
    is_readonly: bool = False
    attributes: list[AstAttribute] = Field(default_factory=list)
    default_str: str | None = None
    default_list: list[str] = Field(default_factory=list)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class ProviderSelector(BaseModel):
    prefix: str | None = Field(None, exclude_if=lambda x: x is None)
    contract: str
    property: str
    line: int = Field(ge=1)


class AstMethod(BaseModel):
    """Class, interface, or trait method declaration."""

    model_config = ConfigDict(extra="forbid")

    name: str
    visibility: Literal["public", "protected", "private"] = "public"
    is_static: bool = False
    params: list[AstParam] = Field(default_factory=list)
    return_type: str | None = None
    attributes: list[AstAttribute] = Field(default_factory=list)
    docblock_tags: list[str] = Field(default_factory=list)
    docblock_types: dict[str, str] = Field(default_factory=dict)
    selector: ProviderSelector | None = Field(default=None, exclude_if=lambda x: x is None)
    body_stmt_count: int = Field(default=0, ge=0)
    has_non_trivial_body: bool | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstConstant(BaseModel):
    name: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class ReceiverWrite(BaseModel):
    line: int = Field(ge=1)
    literal: str | None = Field(max_length=240)


class ReceiverFacts(BaseModel):
    provider_id: str | None = Field(None, exclude_if=lambda x: x is None)
    registry_prefix: str | None = Field(None, exclude_if=lambda x: x is None)
    registry_line: int | None = Field(None, exclude_if=lambda x: x is None)
    interfaces: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    parent: str | None = None
    traits: list[str] = Field(default_factory=list)
    literal: list[str]
    writes: dict[str, ReceiverWrite]


class ResponseGuard(BaseModel):
    success_reads: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    success_status: int
    guard_line: int
    failure: Literal["throw", "return_false"]
    fields: list[str] = Field(default_factory=list)
    helper: str | None = None
    throw_line: int | None = None
    exception: str | None = None


class MockResponse(BaseModel):
    url: str
    status: int
    line: int


class ProviderBranch(BaseModel):
    contract: str
    registration: str
    selector: str
    caller: str
    registry: str
    registry_declared: bool = False
    binding_trace: str | None = Field(None, exclude_if=lambda x: x is None)


class ReceiverURL(BaseModel):
    property: str
    suffix: str = Field(max_length=180)
    segments: list[str]
    line: int = Field(ge=1)
    owner: str | None = None
    file: str | None = None
    declaration_line: int | None = None
    assignment_line: int | None = None
    base: str | None = None
    provider_branch: ProviderBranch | None = Field(default=None, exclude_if=lambda x: x is None)
    handler_references: list[str] = Field(default_factory=list)
    test_fakes: list[str] = Field(default_factory=list)


class AstClassLike(BaseModel):
    """Class, interface, or trait AST summary."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["class", "interface", "trait", "enum"]
    constants: list[AstConstant] = Field(default_factory=list)
    name: str
    fqn: str
    extends: str | None = None
    implements: list[str] = Field(default_factory=list)
    resolved_contracts: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    receiver_facts: ReceiverFacts | None = Field(default=None, exclude_if=lambda x: x is None)
    traits_used: list[str] = Field(default_factory=list)
    is_final: bool = False
    is_abstract: bool = False
    is_readonly: bool = False
    attributes: list[AstAttribute] = Field(default_factory=list)
    properties: list[AstProperty] = Field(default_factory=list)
    methods: list[AstMethod] = Field(default_factory=list)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstFunction(BaseModel):
    """Top-level PHP function declaration."""

    model_config = ConfigDict(extra="forbid")

    name: str
    fqn: str
    params: list[AstParam] = Field(default_factory=list)
    return_type: str | None = None
    attributes: list[AstAttribute] = Field(default_factory=list)
    docblock_tags: list[str] = Field(default_factory=list)
    docblock_types: dict[str, str] = Field(default_factory=dict)
    body_stmt_count: int = Field(default=0, ge=0)
    has_non_trivial_body: bool | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class OutboundFlowAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    variable: str | None = Field(default=None, max_length=128)


class OutboundTargetAlternative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=300)
    config_key: str | None = Field(default=None, max_length=200)
    assignments: list[OutboundFlowAnchor] = Field(default_factory=list, max_length=16)


class OutboundPayloadGuard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        max_length=256, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*(?:\[[0-9]+\][A-Za-z0-9_.-]*)*$"
    )
    rule: Literal["nonempty", "integer", "nonblank_string"]
    anchors: list[OutboundFlowAnchor] = Field(min_length=1, max_length=16)


class OutboundOperationEvidence(BaseModel):
    """Static evidence for one consuming call in the pinned snapshot."""

    model_config = ConfigDict(extra="forbid")

    capability_id: str
    call_site_id: str
    transport: str
    receiver: str | None
    http_method: str | None
    php_method: str | None
    target: str | None
    mapping: Literal["verified", "unresolved"]
    call_source: CodeEvidenceRef
    invocation_sources: list[CodeEvidenceRef]
    headers: list[str]
    payload_paths: list[str]
    validation_guards: list[OutboundPayloadGuard]
    behavioral_verification: Literal["unverified"] = "unverified"


class OutboundFlowEvidence(BaseModel):
    """Facts local to one HTTP call. Locations are relative to its existing code evidence."""

    model_config = ConfigDict(extra="forbid")

    target: str | None = Field(default=None, max_length=300)
    guard_info: ResponseGuard | None = Field(default=None, exclude_if=lambda x: x is None)
    receiver_url: ReceiverURL | None = Field(default=None, exclude_if=lambda x: x is None)
    origin_certainty: Literal["definite", "ambiguous", "unknown"]
    alternatives: list[OutboundTargetAlternative] = Field(default_factory=list, max_length=4)
    header_sources: dict[
        Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,100}$")],
        Annotated[list[OutboundFlowAnchor], Field(min_length=1, max_length=16)],
    ] = Field(default_factory=dict, max_length=32)
    payload_sources: dict[
        Annotated[
            str,
            Field(
                max_length=256,
                pattern=r"^[A-Za-z_][A-Za-z0-9_-]*(?:\[\])?(?:\.[A-Za-z_][A-Za-z0-9_-]*(?:\[\])?)*$",
            ),
        ],
        Annotated[list[OutboundFlowAnchor], Field(min_length=1, max_length=16)],
    ] = Field(default_factory=dict, max_length=64)
    payload_guards: list[OutboundPayloadGuard] = Field(default_factory=list, max_length=64)
    encoded_segment: OutboundFlowAnchor | None = Field(default=None, exclude_if=lambda x: x is None)
    segment_guard: OutboundFlowAnchor | None = Field(default=None, exclude_if=lambda x: x is None)
    payload_complete: bool | None = Field(default=None, exclude_if=lambda x: x is None)
    headers_complete: bool
    uncertainty: list[
        Literal[
            "flow_budget_exhausted",
            "unsupported_control_flow",
            "multiple_reachable_targets",
            "runtime_config_origin",
            "unresolved_url_expression",
            "unresolved_header_expression",
        ]
    ] = Field(default_factory=list, max_length=2)

    def anchors(self) -> list[OutboundFlowAnchor]:
        return [
            *(a for a in (self.encoded_segment, self.segment_guard) if a),
            *(anchor for item in self.alternatives for anchor in item.assignments),
            *(anchor for anchors in self.header_sources.values() for anchor in anchors),
            *(anchor for anchors in self.payload_sources.values() for anchor in anchors),
            *(anchor for guard in self.payload_guards for anchor in guard.anchors),
        ]


class OutboundFacts(BaseModel):
    transport: Literal["guzzle"] | None = None
    effective_method: str | None = None
    base_url: str | None = None
    target_config_key: str | None = None
    headers: list[str] = Field(default_factory=list)
    bearer: bool = False
    payload_param: int | None = None
    fields: list[str] = Field(default_factory=list)
    json_line: int | None = None
    flow: OutboundFlowEvidence | None = None


class ForwardedFields(BaseModel):
    target: str
    position: int
    fields: list[str]


class UpstreamStatusCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_symbol: str
    guard_end: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)
    status_code: int | None = Field(default=None, ge=100, le=599)
    continuation_client_symbol: str | None = None
    rejects_other_status: bool = Field(default=False, exclude_if=lambda v: not v)
    checked_json_fields: list[str] = Field(
        default_factory=list, max_length=8, exclude_if=lambda v: not v
    )


class SourceEdge(BaseModel):
    source: str
    target: str
    path: str
    line: int
    kind: Literal["typed_call","observed","route"]
    confidence: FactConfidence
    arguments: list[str | None] = Field(default_factory=list, exclude_if=lambda x: not x)
    fields: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)


class LaravelReceiver(BaseModel):
    entries: list[list[SourceEdge]] = Field(default_factory=list, exclude_if=lambda x: not x)
    model_config = ConfigDict(extra="forbid")
    via: Literal["property", "parameter", "container", "facade"]
    modifiers: list[str] = Field(max_length=12)
    attempts: int | None = Field(None, ge=1)
    helper: str | None = None
    helper_line: int | None = Field(None, ge=1)
    callback_offset: int | None = Field(None, ge=0)


class AstMethodCall(BaseModel):
    """Instance method call (`$obj->method(...)`)."""

    model_config = ConfigDict(extra="forbid")

    outbound: OutboundFacts | None = None
    source_offset: int | None = Field(default=None, ge=0)
    dispatch_path: Literal["direct", "conditional", "unresolved"] | None = None
    transport_proof: LaravelReceiver | None = Field(None, exclude_if=lambda x: x is None)
    app_receiver: str | None = Field(None, exclude_if=lambda x: x is None)
    registration: tuple[str, str | None] | None = Field(None, exclude_if=lambda x: x is None)
    registration_builder: str | None = Field(default=None, exclude_if=lambda x: x is None)
    selector_method: str | None = Field(default=None, exclude_if=lambda x: x is None)
    handler_class: str | None = Field(default=None, exclude_if=lambda x: x is None)
    forwarded: ForwardedFields | None = None
    local_receiver_class: str | None = Field(default=None, max_length=300)
    local_receiver_is_this: bool = False
    receiver_root_class: str | None = Field(default=None, max_length=300)
    upstream_status_check: UpstreamStatusCheck | None = None
    first_receiver: str | None = None
    direct_receiver: str | None = None
    argument_names: list[str | None] = Field(default_factory=list)
    object_expr: str
    method_name: str
    arg_count: int = Field(ge=0)
    first_str_arg: str | None = None
    second_str_arg: str | None = None
    all_str_args: list[str] = Field(default_factory=list)
    array_keys: list[str] = Field(default_factory=list)
    array_kv: dict[str, str] = Field(default_factory=dict)
    has_dynamic_arg: bool = False
    resolved_from_local: bool = False
    is_dynamic_target: bool = False
    literal_route_path: str | None = None
    route_prefix: str | None = None
    route_middleware: list[str] = Field(default_factory=list)
    route_controller: str | None = None
    is_group_router_var: bool = False
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstStaticCall(BaseModel):
    """Static class method call (`ClassName::method(...)`)."""

    mock_responses: list[MockResponse] = Field(default_factory=list, exclude_if=lambda x: not x)

    outbound: OutboundFacts | None = None
    source_offset: int | None = Field(default=None, ge=0)
    dispatch_path: Literal["direct", "conditional", "unresolved"] | None = None

    model_config = ConfigDict(extra="forbid")

    class_name: str
    method_name: str
    arg_count: int = Field(ge=0)
    first_str_arg: str | None = None
    second_str_arg: str | None = None
    all_str_args: list[str] = Field(default_factory=list)
    array_keys: list[str] = Field(default_factory=list)
    array_kv: dict[str, str] = Field(default_factory=dict)
    has_dynamic_arg: bool = False
    resolved_from_local: bool = False
    is_dynamic_target: bool = False
    literal_route_path: str | None = None
    route_prefix: str | None = None
    route_middleware: list[str] = Field(default_factory=list)
    route_controller: str | None = None
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstFunctionCall(BaseModel):
    """Built-in or user function call (`curl_init(...)`, `isset(...)`, etc.)."""

    model_config = ConfigDict(extra="forbid")

    function_name: str
    source_offset: int | None = Field(default=None, ge=0)
    returned_config_path: str | None = None
    arg_count: int = Field(ge=0)
    first_str_arg: str | None = None
    second_str_arg: str | None = None
    all_str_args: list[str] = Field(default_factory=list)
    array_keys: list[str] = Field(default_factory=list)
    array_kv: dict[str, str] = Field(default_factory=dict)
    has_dynamic_arg: bool = False
    resolved_from_local: bool = False
    is_dynamic_target: bool = False
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstInstantiation(BaseModel):
    """Object instantiation (`new ClassName(...)`)."""

    model_config = ConfigDict(extra="forbid")

    class_name: str
    arg_count: int = Field(ge=0)
    first_str_arg: str | None = None
    second_str_arg: str | None = None
    all_str_args: list[str] = Field(default_factory=list)
    array_keys: list[str] = Field(default_factory=list)
    array_kv: dict[str, str] = Field(default_factory=dict)
    has_dynamic_arg: bool = False
    resolved_from_local: bool = False
    is_dynamic_target: bool = False
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstSuperglobalAccess(BaseModel):
    """Superglobal array access (`$_SERVER['...']`, `$_POST['...']`, etc.)."""

    model_config = ConfigDict(extra="forbid")

    superglobal: str
    key: str | None = None
    is_dynamic_key: bool = False
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstRouteBranch(BaseModel):
    """Switch/match/equality comparison against URI or HTTP method."""

    model_config = ConfigDict(extra="forbid")

    switch_expr: str
    case_value: str
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstReturnStatement(BaseModel):
    """Return statement inside a method/function."""

    model_config = ConfigDict(extra="forbid")

    has_value: bool
    expr_kind: str | None = None
    array_keys: list[str] = Field(default_factory=list)
    array_kv: dict[str, str] = Field(default_factory=dict)
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class AstThrowStatement(BaseModel):
    """Throw expression (`throw new Exception(...)`)."""

    model_config = ConfigDict(extra="forbid")

    exception_class: str | None = None
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class AstCatchBlock(BaseModel):
    """Try/catch handler capturing handled exception types."""

    model_config = ConfigDict(extra="forbid")

    exception_types: list[str] = Field(default_factory=list)
    symbol_name: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str = Field(default="", max_length=300)


class CallbackCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    mode: Literal["value", "reference", "implicit"]
    origin: Literal["parameter", "assignment", "unknown"]
    line: int | None
    inputs: list[str] = Field(max_length=32)


class CallbackValue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    offset: int = Field(ge=0)
    creation: int = Field(ge=1)
    kind: Literal["arrow","closure","array","invokable","first_class"]
    captures: list[CallbackCapture] = Field(default_factory=list,max_length=32)
    this_bound: bool = False
    target: str | None = None
    method: str | None = None
    dispatch: Literal["static","instance"] | None = None


class CallbackSite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str
    caller: str
    line: int = Field(ge=1)
    end: int | None = None
    guards: list[int] = Field(max_length=64)
    return_line: int | None
    return_reference: int | None = None
    exit_lines: list[int] = Field(default_factory=list, max_length=32, exclude_if=lambda x: not x)
    throw_lines: list[int] = Field(default_factory=list, max_length=32, exclude_if=lambda x: not x)
    references: int = Field(default=1,ge=1,le=64)
    formal: str | None = None
    receiver: str | None = None
    via: Literal["container","new","this"] | None = None
    member: str | None = None
    arguments: list[str | None] = Field(default_factory=list,max_length=32)
    position: int = Field(default=0,ge=0,lt=32)
    value: CallbackValue | None


class CallbackLink(BaseModel):
    """Possible lexical invocation only. Never a runtime or outbound edge."""
    model_config = ConfigDict(extra="forbid")
    path: str
    site: CallbackSite
    status: Literal["possible","unresolved"]
    reason: str
    invocation_path: str | None = None
    invocation: CallbackSite | None = None
    target_symbol: str | None = None


class CallbackArgument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str
    position: int = Field(ge=0, lt=16)
    expression: str = Field(max_length=160)
    line: int = Field(ge=1)


class TransactionInvocation(BaseModel):
    """Lexical closure and synchronous dispatch site, not an execution receipt."""

    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    kind: Literal["closure", "arrow"]
    captures: list[CallbackCapture] = Field(max_length=32)
    arguments: list[CallbackArgument] = Field(default_factory=list, max_length=16)
    this_bound: bool
    returned: bool
    definition: tuple[int, int]
    transaction: tuple[int, int]
    invocation: tuple[int, int]
    helper: str | None
    parameter: str | None
    connection: bool


class PhpParsedFileAst(BaseModel):
    """Validated AST summary for one relative PHP source file."""

    model_config = ConfigDict(extra="forbid")

    relative_path: str
    line_count: int = Field(ge=0)
    parse_errors: list[AstParseErrorRecord] = Field(default_factory=list)
    version_compatibility_mismatch: bool = False
    target_parse_error: str | None = None
    namespace: str | None = None
    use_imports: list[AstUseImport] = Field(default_factory=list)
    declarations: list[AstClassLike] = Field(default_factory=list)
    functions: list[AstFunction] = Field(default_factory=list)
    method_calls: list[AstMethodCall] = Field(default_factory=list)
    callback_sites: list[CallbackSite] = Field(
        default_factory=list, max_length=128, exclude_if=lambda x: not x
    )
    callback_limit: bool = Field(default=False,exclude_if=lambda x: not x)
    transactions: list[TransactionInvocation] = Field(
        default_factory=list, exclude_if=lambda x: not x
    )
    static_calls: list[AstStaticCall] = Field(default_factory=list)
    function_calls: list[AstFunctionCall] = Field(default_factory=list)
    instantiations: list[AstInstantiation] = Field(default_factory=list)
    superglobal_accesses: list[AstSuperglobalAccess] = Field(default_factory=list)
    route_branches: list[AstRouteBranch] = Field(default_factory=list)
    return_statements: list[AstReturnStatement] = Field(default_factory=list)
    throw_statements: list[AstThrowStatement] = Field(default_factory=list)
    catch_blocks: list[AstCatchBlock] = Field(default_factory=list)


class PhpAstScannerResult(BaseModel):
    """Top-level validated JSON output emitted by the restricted PHP AST parser."""

    model_config = ConfigDict(extra="forbid")

    _snapshot: dict[str, bytes] = PrivateAttr(default_factory=dict)
    _review_snapshot: dict[str, bytes] = PrivateAttr(default_factory=dict)
    _survey: dict[str, str] = PrivateAttr(default_factory=dict)
    ast_schema_version: str
    php_runtime_version: str
    nikic_version: str
    target_php_version: str
    scanned_files_count: int = Field(ge=0)
    total_records_count: int = Field(ge=0)
    truncated: bool = False
    truncation_reasons: list[str] = Field(default_factory=list)
    files: list[PhpParsedFileAst] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Language-Neutral Evidence-Backed CapabilityMap (Stage 4 Artifact)
# ---------------------------------------------------------------------------


class CodeEvidenceRef(BaseModel):
    """Evidence link pinning a CapabilityMap entry to exact repository file and lines."""

    model_config = ConfigDict(extra="forbid")

    repo_source_id: str
    file_path: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    symbol_name: str | None = None
    extraction_method: CodeExtractionMethod
    confidence: FactConfidence
    excerpt: str | None = Field(default=None, max_length=300)

    @field_validator("line_end")
    @classmethod
    def _ensure_valid_line_range(cls, value: int, info: object) -> int:
        data = getattr(info, "data", {})
        start = data.get("line_start")
        if isinstance(start, int) and value < start:
            return start
        return value


class ComposerPackageRef(BaseModel):
    """Package declared in composer.json (parsed statically without running Composer)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version_constraint: str
    section: Literal["require", "require-dev"]


class DetectedFrameworkRecord(BaseModel):
    """Evidence-backed PHP framework or library classification."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version_constraint: str | None = None
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class FrameworkDetectionSummary(BaseModel):
    """Declared PHP compatibility, Composer packages, and detected framework(s)."""

    model_config = ConfigDict(extra="forbid")

    primary_framework: Literal["generic_php", "laravel", "symfony", "slim", "laminas", "unknown"]
    php_version_constraint: str | None = None
    parser_target_php_version: str | None = None
    parser_runtime_php_version: str | None = None
    nikic_parser_version: str | None = None
    php_version_resolution_status: Literal[
        "exact",
        "range_resolved",
        "missing",
        "ambiguous",
        "unsupported",
    ] = "missing"
    detected_frameworks: list[DetectedFrameworkRecord] = Field(default_factory=list)
    composer_packages: list[ComposerPackageRef] = Field(default_factory=list)


class SkippedFileRecord(BaseModel):
    """File skipped or degraded due to syntax error or parser cap."""

    model_config = ConfigDict(extra="forbid")

    file_path: str
    reason: str
    line_start: int | None = None


class DynamicConstructRecord(BaseModel):
    """Unresolved dynamic expression (dynamic route, dynamic SQL, dynamic client URL, etc.)."""

    model_config = ConfigDict(extra="forbid")

    file_path: str
    line: int = Field(ge=1)
    kind: str
    reason: str


class ProviderBudget(BaseModel):
    owner: str
    files: list[str]
    methods: int
    calls: int
    units: int
    limit: int
    exhausted: list[str]


class AnalysisCoverageSummary(BaseModel):
    """Honest accounting of analyzed files, syntax errors, and analysis blind spots."""

    model_config = ConfigDict(extra="forbid")

    provider_budgets: list[ProviderBudget] = Field(default_factory=list, exclude_if=lambda x: not x)
    total_files_in_archive: int = Field(ge=0)
    analyzed_php_files: int = Field(ge=0)
    excluded_files_count: int = Field(ge=0)
    truncated: bool = False
    syntax_error_files: list[SkippedFileRecord] = Field(default_factory=list)
    version_mismatch_files: list[SkippedFileRecord] = Field(default_factory=list)
    unresolved_dynamic_constructs: list[DynamicConstructRecord] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class CodeRouteCapability(BaseModel):
    """HTTP route/endpoint declaration observed in PHP source code."""

    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    is_dynamic_path: bool = False
    handler_symbol: str | None = None
    middleware: list[str] = Field(default_factory=list)
    auth_guards: list[str] = Field(default_factory=list)
    request_params: list[str] = Field(default_factory=list)
    response_statuses: list[str] = Field(default_factory=list)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class ControllerMethodSummary(BaseModel):
    """Method metadata extracted from a controller/handler class."""

    model_config = ConfigDict(extra="forbid")

    name: str
    visibility: Literal["public", "protected", "private"] = "public"
    parameters: list[str] = Field(default_factory=list)
    return_type: str | None = None
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class ControllerCapability(BaseModel):
    """Controller/handler class or function capability entry."""

    model_config = ConfigDict(extra="forbid")

    class_fqn: str
    file_path: str
    methods: list[ControllerMethodSummary] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class ServiceCapability(BaseModel):
    """Service / client / helper class extracted with constructor dependencies and methods."""

    model_config = ConfigDict(extra="forbid")

    class_fqn: str
    file_path: str
    injected_dependencies: list[str] = Field(default_factory=list)
    public_methods: list[str] = Field(default_factory=list)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class PersistenceCapability(BaseModel):
    """Database persistence pattern (PDO, mysqli, ORM model, SQL literals)."""

    model_config = ConfigDict(extra="forbid")

    entity_name: str
    table_or_collection: str | None = None
    persistence_style: Literal["pdo", "mysqli", "eloquent", "doctrine", "custom", "unknown"]
    operations: list[str] = Field(default_factory=list)
    columns_or_fields: list[str] = Field(default_factory=list)
    is_dynamic_query: bool = False
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class RequestFactoryEvidence(BaseModel):
    """Static request construction, distinct from runtime parameter validation."""

    factory: CodeEvidenceRef
    segments: list[str]
    supporting: list[CodeEvidenceRef]
    error_sources: list[CodeEvidenceRef]
    validated_fields: list[str]
    filtered_fields: list[str] = Field(default_factory=list)


class RequestSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    location: str
    evidence: list[CodeEvidenceRef]
    transform: str = "expression"
    config_key: str | None = None
    values: list[str] = Field(default_factory=list)
    conditional: bool = False
    environment_override: bool = False


class RequestTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site: str
    method: str
    url: str
    configured: bool
    evidence: list[CodeEvidenceRef]
    slots: list[RequestSlot] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)
    digest: str = ""

    def compute_digest(self) -> str:
        import hashlib
        import json

        raw = json.dumps(self.model_dump(mode="json", exclude={"digest"}), sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()


class CurlDefectProof(BaseModel):
    """One proven GET handle. Values contain field names only."""
    model_config = ConfigDict(extra="forbid")
    escaped_key: str | None = None
    unchecked_property: str | None = None


class ExternalHttpCallCapability(BaseModel):
    """Outbound HTTP call pattern (cURL, Guzzle, PSR-18, etc.)."""

    model_config = ConfigDict(extra="forbid")

    curl_defect: CurlDefectProof | None = Field(default=None, exclude_if=lambda x: x is None)
    factory_flow: RequestFactoryEvidence | None = Field(
        default=None, exclude_if=lambda x: x is None
    )
    client_library: Literal[
        "curl",
        "guzzle",
        "symfony_http_client",
        "laravel_http",
        "psr18",
        "unknown",
    ]
    http_method: str | None = None
    target_url_or_expr: str | None = None
    target_config_key: str | None = None
    is_dynamic_target: bool = False
    caller_symbol: str | None = None
    auth_header_hints: list[str] = Field(default_factory=list)
    bearer_token: bool = False
    payload_fields: list[str] = Field(default_factory=list)
    json_response_evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    payload_evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    outbound_flow: OutboundFlowEvidence | None = None
    callable_reachability: Literal[
        "unverified_private", "unverified_entry", "conditional"
    ] | None = None
    call_site_id: str | None = None
    receiver_identity: str | None = None
    php_method: str | None = None
    transport_proof: LaravelReceiver | None = Field(None, exclude_if=lambda x: x is None)
    request_trace: RequestTrace | None = Field(None, exclude_if=lambda x: x is None)
    invocation_evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class AuthMiddlewareCapability(BaseModel):
    """Authentication, authorization, HMAC verification, or guard evidence."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["bearer", "api_key", "basic", "session", "oauth2", "hmac", "custom"]
    name: str
    header_or_mechanism: str | None = None
    enforcement_scope: str | None = None
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class ValidationCapability(BaseModel):
    """Request input parsing and validation checks observed in code."""

    model_config = ConfigDict(extra="forbid")

    target_symbol: str | None = None
    rules_by_field: dict[str, list[str]] = Field(default_factory=dict)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class RuleOrigin(BaseModel):
    source: CodeEvidenceRef
    rules: list[str]
    field: str
    conditional: bool
    enforced: bool
    result: str | None = None
    unresolved: list[str] = Field(default_factory=list)


class CallerFlow(BaseModel):
    """Static observations only. Never implies runtime acceptance or persistence."""

    call_site_id: str
    caller: str
    routes: list[str]
    response: str
    status: str = ""
    fields: dict[str, list[str]] = Field(default_factory=dict)
    mutations: list[str] = Field(default_factory=list)
    inputs: dict[str, RuleOrigin] = Field(default_factory=dict)
    origins: dict[str, str] = Field(default_factory=dict)
    saved: bool = False
    diagnostic: str = "unknown"
    display_key: str = ""
    status_only_ui: bool = False
    rejection_gate: bool = False
    returned: bool = False
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class ResponseErrorCapability(BaseModel):
    """JSON/HTTP response, status code, exception throw, or catch error handling."""

    model_config = ConfigDict(extra="forbid")

    handler_symbol: str | None = None
    upstream_client_symbol: str | None = None
    continuation_client_symbol: str | None = None
    rejects_other_status: bool = Field(default=False, exclude_if=lambda v: not v)
    checked_json_fields: list[str] = Field(
        default_factory=list, max_length=8, exclude_if=lambda v: not v
    )
    status_codes: list[str] = Field(default_factory=list)
    content_types: list[str] = Field(default_factory=list)
    exception_classes: list[str] = Field(default_factory=list)
    error_payload_keys: list[str] = Field(default_factory=list)
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class ConfigReferenceCapability(BaseModel):
    """Configuration reference with optional non-secret URL fallback provenance."""

    model_config = ConfigDict(extra="forbid")

    config_key: str
    source_file: str
    access_pattern: Literal["getenv", "$_ENV", "$_SERVER", "define", "config()", "env()"]
    declared_url_default: str | None = None
    environment_override: str | None = None
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)


class ComponentRelationship(BaseModel):
    """Directed structural edge connecting PHP components."""

    model_config = ConfigDict(extra="forbid")

    source_symbol: str
    relation: Literal[
        "routes_to", "injects", "calls", "persists", "protected_by", "transaction_callback"
    ]
    callback: TransactionInvocation | None = Field(default=None, exclude_if=lambda x: x is None)
    target_symbol: str
    confidence: FactConfidence
    evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    dispatch_evidence: Literal["bounded_local"] | None = None


class HttpFakeTestCandidate(BaseModel):
    file_path: str
    test_class: str
    method: str
    url: str
    http_method: str


class IndexedFile(BaseModel):
    path: str
    module: str
    role: str
    state: str
    structural_scan: str | None = Field(default=None, exclude_if=lambda x: x is None)
    namespace: str | None = None
    reason: str | None = None
    sha256: str | None = None


class IndexedSymbol(BaseModel):
    path: str
    name: str
    kind: str
    start: int
    end: int
    parameters: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    types: list[str | None] = Field(default_factory=list, exclude_if=lambda x: not x)
    links: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    returns: str | None = Field(default=None, exclude_if=lambda x: x is None)


class DispatchFact(BaseModel):
    """Request-local facts, kept separate from execution permissions."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "transport", "caller", "dispatch", "auth", "response", "error", "write", "origin", "input",
        "mapping", "unchecked",
    ]
    summary: str = Field(max_length=220)
    ref: CodeEvidenceRef


class UrlInputs(BaseModel):
    """Key presence in one verified template. No query values or edit authority."""

    model_config = ConfigDict(extra="forbid")
    literal_keys: list[str] = Field(max_length=40)
    dynamic_keys: list[str] = Field(max_length=40)
    html_escaped: list[str] = Field(max_length=40)
    evidence: list[CodeEvidenceRef] = Field(min_length=1, max_length=41)


class RequestObservation(BaseModel):
    """A site alone proves no dispatch. Even corroborated flow never authorizes edits."""

    model_config = ConfigDict(extra="forbid")
    method: str
    origin: str | None
    path_shape: str
    url_inputs: UrlInputs | None = Field(default=None, exclude_if=lambda x: x is None)
    flow: list[DispatchFact] = Field(
        default_factory=list, max_length=24, exclude_if=lambda x: not x
    )
    transport: str
    query_keys: list[str]
    body_keys: list[str]
    review_context: list[str] = Field(
        default_factory=list, max_length=4, exclude_if=lambda x: not x
    )
    evidence: list[CodeEvidenceRef] = Field(min_length=1, max_length=6)


class RepositoryIndex(BaseModel):
    observations: list[RequestObservation] = Field(default_factory=list, exclude_if=lambda x: not x)
    scheduling_sites: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    callback_links: list[CallbackLink] = Field(default_factory=list,exclude_if=lambda x: not x)
    snapshot_hash: str
    files: list[IndexedFile]
    symbols: list[IndexedSymbol]
    edges: list[SourceEdge]
    warnings: list[str]


class CapabilityMap(BaseModel):
    """Evidence-backed, framework-neutral representation of a PHP repository."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    repo_source_id: str
    snapshot_hash: str
    commit_sha: str | None = None
    framework_detection: FrameworkDetectionSummary
    coverage: AnalysisCoverageSummary
    routes: list[CodeRouteCapability] = Field(default_factory=list)
    controllers: list[ControllerCapability] = Field(default_factory=list)
    services: list[ServiceCapability] = Field(default_factory=list)
    persistence_models: list[PersistenceCapability] = Field(default_factory=list)
    external_http_clients: list[ExternalHttpCallCapability] = Field(default_factory=list)
    auth_and_middleware: list[AuthMiddlewareCapability] = Field(default_factory=list)
    validation_rules: list[ValidationCapability] = Field(default_factory=list)
    responses_and_errors: list[ResponseErrorCapability] = Field(default_factory=list)
    config_references: list[ConfigReferenceCapability] = Field(default_factory=list)
    relationships: list[ComponentRelationship] = Field(default_factory=list)
    analysis_warnings: list[str] = Field(default_factory=list)
    validation_origins: list[RuleOrigin] = Field(default_factory=list, exclude_if=lambda x: not x)
    caller_flows: list[CallerFlow] = Field(default_factory=list, exclude_if=lambda x: not x)
    repository_index: RepositoryIndex | None = Field(default=None, exclude_if=lambda x:x is None)
    http_fake_tests: list[HttpFakeTestCandidate] = Field(
        default_factory=list, exclude_if=lambda x: not x
    )


class AnalyseRepoRequest(BaseModel):
    """Optional configuration payload for `POST /integrations/{case_id}/analyse-repo`."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=5)


class CapabilityMapResponse(BaseModel):
    """API response wrapper for persisted versioned CapabilityMap records."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID
    repository_source_id: uuid.UUID
    created_by_job_id: uuid.UUID | None
    version: int
    snapshot_hash: str
    primary_framework: str
    map_json: CapabilityMap
    created_at: datetime
