import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import (
    AstMethodCall,
    AstStaticCall,
    CapabilityMap,
    PhpAstScannerResult,
)
from app.schemas.planning import GapMatrix
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.analysis.ast_runner import AstRunnerValidationError, validate_ast_scanner_payload
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.gap_matcher import GapMatcher
from app.services.spec.normalizer import build_service_spec_bundle

Scan = tuple[Path, Settings, PhpAstScannerResult]
PROVIDER = "https://basketpay.test/v1/orders"
OTHER = "https://other.test/v1/orders"
FIXTURES = Path(__file__).resolve().parents[2] / "evaluation/phase81/v1"
LOCAL_FACTORY = (
    Path(__file__).resolve().parents[1] / "fixtures/php_grouped_imports/local_factory.php"
)
IMPORT_CASES = {
    "individual_class": (r"use Illuminate\Http\Client\Factory;", ("normal",), True),
    "individual_function": (r"use function Illuminate\Http\Client\Factory;", ("function",), False),
    "individual_constant": (r"use const Illuminate\Http\Client\Factory;", ("constant",), False),
    "group_class": (r"use Illuminate\Http\Client\{Factory};", ("normal",), True),
    "group_class_alias": (
        r"use Illuminate\Http\Client\{Factory as LaravelFactory};", ("normal",), True,
    ),
    "group_function_alias": (
        r"use function Illuminate\Http\Client\{helper as Factory};", ("function",), False,
    ),
    "group_constant": (r"use const Illuminate\Http\Client\{Factory};", ("constant",), False),
    "mixed_group": (
        r"use Illuminate\Http\Client\{Factory, function helper as Factory, const KEY as Factory};",
        ("normal", "function", "constant"),
        True,
    ),
    "mixed_local": (
        r"use Illuminate\Http\Client\{Other, function Factory, const KEY as Factory};",
        ("normal", "function", "constant"),
        False,
    ),
}
HELPERS = {
    "unused.php": "06-unused-helper",
    "invoked.php": "07-invoked-helper",
    "injected.php": "08-injected-client",
}

CASES = {
    "lab": [
        "$origin = 'https://training.invalid/v1';",
        "$pdf = buildSample();",
        "Http::fake([$origin.'/orders' => function () { return Http::response([], 200); }]);",
        "$token = Http::post($origin.'/login', [])->throw()->json('token');",
        "abort_unless(is_string($token), 502);",
        "return Http::withToken($token)->post($origin.'/orders', ['order'=>['files'=>[",
        "    ['resource'=>'data:application/pdf;base64,'.base64_encode($pdf)]",
        "]]])->throw();",
    ],
    "fake_same_host": ["Http::fake();", f"return Http::post('{PROVIDER}')->throw();"],
    "mutating_helper": [
        "$origin = 'https://basketpay.test';", "change($origin);",
        "return Http::post($origin.'/v1/orders')->throw();",
    ],
    "conditional_origin": [
        "if ($flag) { $origin = 'https://basketpay.test'; }", "prepare();",
        "return Http::post($origin.'/v1/orders')->throw();",
    ],
    "overwrite_origin": [
        "$origin = 'https://basketpay.test';", "extract($data);",
        "return Http::post($origin.'/v1/orders')->throw();",
    ],
    "includes": [
        "require __DIR__.'/../bootstrap/app.php';",
        "require __DIR__.'/'.$entry.'.php';",
    ],
    "direct": [f"return Http::post('{PROVIDER}')->json();"],
    "alias": [
        "$base = 'https://basketpay.test/';",
        "$url = rtrim($base, '/') . '/v1/orders';",
        "return Http::post($url);",
    ],
    "config": [
        "$base = (string) config('services.basketpay.url');",
        "$url = rtrim($base, '/') . '/v1/orders';",
        "return Http::withHeader('X-Store-ID', 'store')->post($url);",
    ],
    "reassign": [f"$url = '{OTHER}';", f"$url = '{PROVIDER}';", "return Http::post($url);"],
    "same": [
        f"if ($flag) {{ $url = '{PROVIDER}'; }} else {{ $url = '{PROVIDER}'; }}",
        "return Http::post($url);",
    ],
    "different": [
        f"if ($flag) {{ $url = '{OTHER}'; }} else {{ $url = '{PROVIDER}'; }}",
        "return Http::withHeader('X-Store-ID', 'store')->post($url);",
    ],
    "one_branch": [f"if ($flag) {{ $url = '{PROVIDER}'; }}", "return Http::post($url);"],
    "after_join": [
        f"if ($flag) {{ $url = '{OTHER}'; }}",
        f"$url = '{PROVIDER}';",
        "return Http::post($url);",
    ],
    "header_create": [
        "$headers = ['X-Store-ID' => 'first'];",
        f"return Http::withHeaders($headers)->post('{PROVIDER}');",
    ],
    "header_edit": [
        "$headers = ['X-Store-ID' => 'first'];",
        "$headers['X-Store-ID'] = 'replacement';",
        "$headers['X-Trace'] = 'added';",
        f"return Http::withHeaders($headers)->post('{PROVIDER}');",
    ],
    "header_reassign": [
        "$headers = ['X-Stale' => 'first'];",
        "$headers = ['X-Store-ID' => 'replacement'];",
        f"return Http::withHeaders($headers)->post('{PROVIDER}');",
    ],
    "independent_calls": [
        f"Http::withHeader('X-Store-ID', 'store')->get('{PROVIDER}');",
        f"return Http::withHeader('X-Trace', 'trace')->post('{PROVIDER}');",
    ],
    "unsupported": [f"$url = $flag ? '{OTHER}' : '{PROVIDER}';", "return Http::post($url);"],
    "unknown_base": ["return Http::baseUrl($unknown)->post('/v1/orders');"],
    "branched_base": [
        "if ($flag) { $base = 'https://other.test'; } else { $base = 'https://basketpay.test'; }",
        "return Http::baseUrl($base)->post('/v1/orders');",
    ],
    "concat_config": [
        "if ($flag) { $path = config('services.basketpay.order_path'); }",
        "else { $path = '/v1/orders'; }",
        "return Http::withHeader('X-Store-ID', 'store')->post('https://basketpay.test' . $path);",
    ],
    "concat_oversize": [
        f"if ($flag) {{ $path = '/{'x' * 285}'; }}",
        "else { $path = '/v1/orders'; }",
        "return Http::withHeader('X-Store-ID', 'store')->post('https://basketpay.test' . $path);",
    ],
    "concat_suffix": [
        "if ($flag) { $base = 'https://other.test'; }",
        "else { $base = 'https://basketpay.test/v1/orders/'; }",
        "return Http::post($base . $suffix);",
    ],
    "unknown_builder_argument": [
        f"$url = '{PROVIDER}';",
        "return Http::withToken(unknown($url))->post($url);",
    ],
    "budget": ["$number = 1;"] * 700 + [f"return Http::post('{PROVIDER}');"],
    "isolation": [f"$url = '{PROVIDER}';", "}", "function second() {", "return Http::post($url);"],
    "nested_payload": [
        "$body = ['items' => array_map(fn ($item) => ['sku' => $item['sku']], $items)];",
        "$next = $body;",
        f"return Http::post('{PROVIDER}', $next);",
    ],
    "replaced_payload": [
        "$body = ['order' => ['sku' => 'old']];",
        "$body['order'] = ['reference' => 'new'];",
        f"return Http::post('{PROVIDER}', $body);",
    ],
    "branched_payload": [
        "if ($flag) { $body = ['order' => ['sku' => 'first']]; }",
        "else { $body = ['order' => ['reference' => 'second']]; }",
        f"return Http::post('{PROVIDER}', $body);",
    ],
    "callback_payload": [
        "$body = ['items' => array_map('unknown', $items)];",
        f"return Http::post('{PROVIDER}', $body);",
    ],
    "early_return": [
        "if (empty($items)) { return null; }",
        "if (!is_int($items[0]['quantity'])) { throw new \\InvalidArgumentException(); }",
        f"return Http::post('{PROVIDER}', ['items' => $items]);",
    ],
    "reassigned_guard": [
        "if (empty($items)) { return null; }",
        "$items = [];",
        f"return Http::post('{PROVIDER}', ['items' => $items]);",
    ],
    "replaced_guard_field": [
        "if (empty($items)) { return null; }",
        f"return Http::post('{PROVIDER}', ['items' => $items, 'items' => $different]);",
    ],
    "nonterminal_guard": [
        "if (empty($items)) { $message = 'empty'; }",
        f"return Http::post('{PROVIDER}', ['items' => $items]);",
    ],
}


@pytest.fixture(scope="module")
def scan(tmp_path_factory: pytest.TempPathFactory) -> Scan:
    root = tmp_path_factory.mktemp("phase81")
    root.chmod(0o755)  # Docker UID 65532 reads this synthetic fixture under a private parent.
    config = Path("config/services.php")
    (root / config).parent.mkdir()
    (root / config).write_bytes((FIXTURES / "inputs/02-config" / config).read_bytes())
    for name, statements in CASES.items():
        (root / f"{name}.php").write_text(
            "\n".join(
                [
                    "<?php",
                    "use Illuminate\\Support\\Facades\\Http;",
                    "function send($flag = false) {",
                    *statements,
                    "}\n",
                ]
            ),
            encoding="utf-8",
        )
    # Use isolated namespaces because the frozen cases intentionally share class names.
    for name, case in HELPERS.items():
        data = (FIXTURES / "inputs" / case / "app/Checkout.php").read_bytes()
        namespace = name.removesuffix(".php").title().encode()
        (root / name).write_bytes(
            data.replace(b"namespace Demo;", b"namespace " + namespace + b";")
        )
    (root / "untyped.php").write_text(
        """<?php
        namespace Untyped;
        class Checkout {
            public function __construct(\\Illuminate\\Http\\Client\\Factory $http) {}
            public function send($url, $body) { return $this->http->post($url, $body); }
        }
        """,
        encoding="utf-8",
    )
    (root / "shadowed.php").write_text(
        """<?php
        namespace Shadow;
        use Illuminate\\Support\\Facades\\Http;
        use function Vendor\\transform as array_map;
        function send($items) {
            $body = ['items' => array_map(fn ($item) => ['sku' => $item['sku']], $items)];
            return Http::post('https://basketpay.test/v1/orders', $body);
        }
        """,
        encoding="utf-8",
    )
    audit_source = LOCAL_FACTORY.read_text(encoding="utf-8")
    (root / "group_function.php").write_text(audit_source, encoding="utf-8")
    for case, (import_text, _, laravel) in IMPORT_CASES.items():
        source = audit_source.replace("GroupedImportAudit", case)
        source = source.replace(r"use Illuminate\Http\Client\{function Factory};", import_text)
        if laravel:
            start, end = source.index("class Factory"), source.index("class Checkout")
            source = source[:start] + source[end:]
        if case == "group_class_alias":
            source = source.replace("private Factory $http", "private laravelfactory $http")
        (root / f"{case}.php").write_text(source, encoding="utf-8")
    local_verbs = ("get", "post", "put", "patch", "delete")
    methods = " ".join(f"public function {verb}($url) {{ return []; }}" for verb in local_verbs)
    calls = "\n".join(f"$this->handler->{verb}('{PROVIDER}');" for verb in local_verbs)
    (root / "local_verbs.php").write_text(
        f"""<?php
        namespace LocalVerbs;
        class Handler {{
            {methods}
            public function select(): self {{ return $this; }}
        }}
        class Entry {{
            public function __construct(private Handler $handler) {{}}
            public function run() {{
                {calls}
                $local = new Handler();
                $local->post('{PROVIDER}');
                (new Handler())->post('{PROVIDER}');
                $this->handler->select()->get('local-key');
            }}
        }}
        """,
        encoding="utf-8",
    )
    private_cases = {"private_unused": "return null;", "private_linked": "return $this->send();"}
    for name, dispatch in private_cases.items():
        (root / f"{name}.php").write_text(
            f"""<?php
            use Illuminate\\Support\\Facades\\Http;
            class {name} {{
                public function entry() {{ {dispatch} }}
                private function send() {{
                    return Http::withHeader('X-Store-ID', 'store')->post('{PROVIDER}');
                }}
            }}
            """,
            encoding="utf-8",
        )
    settings = Settings(_env_file=None)
    paths = {source.relative_to(root).as_posix() for source in root.rglob("*.php")}
    ast = DockerPhpAstRunner(settings).run_scan(
        snapshot_dir=root,
        allowed_relative_paths=paths,
        target_php_version="8.3",
        job_id=uuid4(),
        attempt=1,
    )
    return root, settings, ast


@pytest.mark.parametrize(
    ("case", "target", "certainty", "lines"),
    [
        ("direct", PROVIDER, "definite", []),
        ("alias", PROVIDER, "definite", [4, 5]),
        ("config", "{dyn}/v1/orders", "unknown", [4, 5]),
        ("reassign", PROVIDER, "definite", [5]),
        ("same", PROVIDER, "definite", [4]),
        ("different", None, "ambiguous", [4, 4]),
        ("one_branch", None, "ambiguous", [4]),
        ("after_join", PROVIDER, "definite", [5]),
        ("unsupported", None, "unknown", []),
        ("unknown_base", None, "unknown", []),
        ("branched_base", None, "ambiguous", [4, 4]),
        ("concat_config", None, "ambiguous", [5]),
        ("concat_oversize", None, "ambiguous", [5]),
        ("concat_suffix", None, "ambiguous", [5]),
        ("unknown_builder_argument", None, "unknown", []),
        ("mutating_helper", None, "unknown", []),
        ("conditional_origin", None, "unknown", []),
        ("overwrite_origin", None, "unknown", []),
        ("budget", None, "unknown", []),
        ("isolation", None, "unknown", []),
    ],
)
def test_url_data_flow(
    scan: Scan, case: str, target: str | None, certainty: str, lines: list[int]
) -> None:
    _, _, ast = scan
    source = next(source for source in ast.files if source.relative_path == f"{case}.php")
    calls: list[AstMethodCall | AstStaticCall] = [*source.static_calls, *source.method_calls]
    (call,) = [c for c in calls if c.outbound]
    assert call.outbound is not None
    flow = call.outbound.flow
    assert flow is not None
    assert call.line_start == call.line_end == 3 + len(CASES[case])
    assert flow.target == target
    assert flow.origin_certainty == certainty
    assert [anchor.line_start for item in flow.alternatives for anchor in item.assignments] == lines
    if case == "config":
        assert call.outbound.target_config_key == "services.basketpay.url"
    if case in {"different", "branched_base"}:
        assert {item.value for item in flow.alternatives} == {PROVIDER, OTHER}
    if case in {"concat_config", "concat_oversize", "concat_suffix"}:
        expected = f"{PROVIDER}/{{dyn}}" if case == "concat_suffix" else PROVIDER
        assert [item.value for item in flow.alternatives] == [expected]
        assert flow.uncertainty == ["multiple_reachable_targets"]
    if case == "budget":
        assert flow.uncertainty == ["flow_budget_exhausted"]
    if case == "isolation":
        assert call.symbol_name == "second()"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("header_create", [{"x-store-id": [4, 4]}]),
        ("header_edit", [{"x-store-id": [5], "x-trace": [6]}]),
        ("header_reassign", [{"x-store-id": [5, 5]}]),
        ("independent_calls", [{"x-store-id": [4]}, {"x-trace": [5]}]),
    ],
)
def test_headers_reach_only_the_consuming_call(
    scan: Scan, case: str, expected: list[dict[str, list[int]]]
) -> None:
    _, _, ast = scan
    source = next(source for source in ast.files if source.relative_path == f"{case}.php")
    calls = [call for call in source.method_calls if call.outbound]
    actual = []
    for call in calls:
        assert call.outbound is not None and call.outbound.flow is not None
        actual.append({
            key: [a.line_start for a in anchors]
            for key, anchors in call.outbound.flow.header_sources.items()
        })
    assert actual == expected
    assert [call.line_start for call in calls] == list(
        range(4 + len(CASES[case]) - len(calls), 4 + len(CASES[case]))
    )


def _capability_for_case(scan: Scan, case: str) -> CapabilityMap:
    root, _, ast = scan
    path = f"{case}.php"
    source = next(source for source in ast.files if source.relative_path == path)
    partial = ast.model_copy(update={"files": [source], "scanned_files_count": 1})
    config = inspect_static_config_files(
        root,
        included_paths=[path, "config/services.php"],
        repo_source_id="repo",
    )
    composer = inspect_composer_manifest(root, repo_source_id="repo")
    return select_framework_adapter(
        ast_result=partial,
        composer=composer,
        config_result=config,
    ).build_capability_map(
        repo_source_id="repo",
        snapshot_hash="a" * 64,
        total_files_in_archive=1,
        excluded_files_count=0,
        ast_result=partial,
        composer=composer,
        config_result=config,
    )


def _gap_for_case(scan: Scan, case: str) -> GapMatrix:
    _, settings, _ = scan
    capability = _capability_for_case(scan, case)
    fixture = FIXTURES / "contract.json"
    _, parsed = extract_openapi_document(
        fixture.read_bytes(),
        source_id="contract",
        filename=fixture.name,
    )
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash="b" * 64)
    return GapMatcher(
        engine_version=settings.gap_engine_version,
        rules_version=settings.gap_rules_version,
    ).build_gap_matrix(
        service_spec_id="spec",
        service_spec_version=1,
        doc_bundle_hash="b" * 64,
        spec=spec,
        capability_map_id="map",
        capability_map_version=1,
        snapshot_hash="a" * 64,
        capability_map=capability,
    )


@pytest.mark.parametrize(
    ("case", "endpoint_status", "header_status"),
    [
        ("different", "requires_investigation", "requires_investigation"),
        ("concat_config", "requires_investigation", "requires_investigation"),
        ("concat_oversize", "requires_investigation", "requires_investigation"),
        ("budget", "undetermined", "undetermined"),
        ("config", "requires_investigation", "partially_implemented"),
        ("private_unused", "requires_investigation", "missing"),
        ("private_linked", "already_implemented", "already_implemented"),
    ],
)
def test_matcher_keeps_unverified_requests_uncovered(
    scan: Scan, case: str, endpoint_status: str, header_status: str
) -> None:
    matrix = _gap_for_case(scan, case)
    for section, status in (("endpoints", endpoint_status), ("required_headers", header_status)):
        match = next(
            item for item in matrix.items if item.service_spec_fact.spec_section == section
        )
        assert match.status == status


@pytest.mark.parametrize(
    ("case", "kinds", "laravel"),
    [("group_function", ("function",), False)]
    + [(case, kinds, laravel) for case, (_, kinds, laravel) in IMPORT_CASES.items()],
)
def test_php_import_kinds_preserve_client_identity_and_gap_evidence(
    scan: Scan, case: str, kinds: tuple[str, ...], laravel: bool
) -> None:
    _, _, ast = scan
    path = f"{case}.php"
    source = next(source for source in ast.files if source.relative_path == path)
    assert not source.parse_errors
    assert tuple(item.kind for item in source.use_imports) == kinds
    dispatch, = [call for call in source.method_calls if call.method_name == "post"]
    namespace = "GroupedImportAudit" if case == "group_function" else case
    receiver = r"Illuminate\Http\Client\Factory" if laravel else rf"{namespace}\Factory"
    assert dispatch.receiver_root_class == receiver
    capability = _capability_for_case(scan, case)
    if laravel:
        assert dispatch.outbound is not None
        assert dispatch.outbound.flow is not None
        assert dispatch.outbound.flow.origin_certainty == "definite"
        client, = capability.external_http_clients
        assert client.client_library == "laravel_http"
        assert client.target_url_or_expr == PROVIDER
        assert client.auth_header_hints == ["X-Store-ID"]
        evidence, = client.evidence
        assert evidence.file_path == path
        assert evidence.symbol_name == rf"{namespace}\Checkout::send"
        assert evidence.line_end == dispatch.line_end
    else:
        assert dispatch.outbound is None
        assert capability.external_http_clients == []
    matrix = _gap_for_case(scan, case)
    status = "already_implemented" if laravel else "requires_investigation"
    for section in ("endpoints", "required_headers"):
        assert next(
            item.status for item in matrix.items if item.service_spec_fact.spec_section == section
        ) == status


def test_fake_chain_retains_request_locations_without_claiming_delivery(scan: Scan) -> None:
    capability = _capability_for_case(scan, "lab")
    assert not capability.coverage.truncated
    assert not capability.coverage.unresolved_dynamic_constructs
    calls = {c.target_url_or_expr: c for c in capability.external_http_clients}
    assert set(calls) == {"https://training.invalid/v1/login", "https://training.invalid/v1/orders"}
    assert not calls["https://training.invalid/v1/login"].bearer_token
    assert calls["https://training.invalid/v1/orders"].bearer_token
    assert all(c.callable_reachability for c in calls.values())
    for case in ("lab", "fake_same_host"):
        rows = [i for i in _gap_for_case(scan, case).items if i.category == "endpoint"]
        assert rows and all(i.status != "already_implemented" for i in rows)


def test_static_dir_includes_are_distinct_from_variable_paths(scan: Scan) -> None:
    file = next(f for f in scan[2].files if f.relative_path == "includes.php")
    includes = [c for c in file.function_calls if c.function_name == "include"]
    assert [c.is_dynamic_target for c in includes] == [False, True]


def test_local_http_like_verbs_with_literal_urls_do_not_create_generic_requests(scan: Scan) -> None:
    _, _, ast = scan
    source = next(source for source in ast.files if source.relative_path == "local_verbs.php")
    calls = source.method_calls
    assert len(calls) == 9
    assert all(call.receiver_root_class == r"LocalVerbs\Handler" for call in calls)
    assert all(call.outbound is None for call in calls)
    capability = _capability_for_case(scan, "local_verbs")
    assert capability.external_http_clients == []
    assert not capability.coverage.unresolved_dynamic_constructs


@pytest.mark.parametrize(
    ("case", "notes"),
    [
        ("nested_payload", ("Observed nested request keys [items[].sku]", "items[].quantity")),
        ("early_return", ("items (nonempty)", "items[0].quantity (integer)")),
    ],
)
def test_gap_reports_partial_payload_evidence_without_claiming_schema_validation(
    scan: Scan, case: str, notes: list[str]
) -> None:
    matrix = _gap_for_case(scan, case)
    request = next(
        item for item in matrix.items if item.service_spec_fact.spec_section == "endpoints.request"
    )
    assert request.status == "partially_implemented"
    for expected in notes:
        assert any(expected in note for note in request.uncertainty_notes)


def test_parser_payload_rejects_flow_anchors_after_the_consuming_call(scan: Scan) -> None:
    _, _, ast = scan
    payload = ast.model_dump(mode="json")
    source = next(item for item in payload["files"] if item["relative_path"] == "alias.php")
    call = next(call for call in source["static_calls"] if call["outbound"])
    call["outbound"]["flow"]["alternatives"][0]["assignments"][0]["line_end"] = call["line_end"] + 1
    with pytest.raises(AstRunnerValidationError, match="Invalid line bounds"):
        validate_ast_scanner_payload(
            json.dumps(payload).encode(),
            allowed_relative_paths={source["relative_path"] for source in payload["files"]},
        )


@pytest.mark.parametrize(
    ("case", "paths"),
    [
        ("nested_payload", {"items", "items[].sku"}),
        ("replaced_payload", {"order", "order.reference"}),
        ("branched_payload", {"order"}),
        ("callback_payload", set()),
        ("shadowed", set()),
    ],
)
def test_nested_payload_requires_keys_to_reach_the_request(
    scan: Scan, case: str, paths: set[str]
) -> None:
    _, _, ast = scan
    source = next(source for source in ast.files if source.relative_path == f"{case}.php")
    (call,) = [item for item in source.static_calls if item.outbound]
    assert call.outbound is not None and call.outbound.flow is not None
    assert set(call.outbound.flow.payload_sources) == paths
    if case == "nested_payload":
        anchors = call.outbound.flow.payload_sources["items[].sku"]
        assert {anchor.line_start for anchor in anchors} == {4, 5}
        assert all(anchor.line_end < call.line_start for anchor in anchors)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("early_return", [("items", "nonempty", 4), ("items[0].quantity", "integer", 5)]),
        ("reassigned_guard", []),
        ("replaced_guard_field", []),
        ("nonterminal_guard", []),
    ],
)
def test_guard_evidence_requires_rejection_before_the_actual_body(
    scan: Scan, case: str, expected: list[tuple[str, str, int]]
) -> None:
    _, _, ast = scan
    source = next(source for source in ast.files if source.relative_path == f"{case}.php")
    (call,) = [item for item in source.static_calls if item.outbound]
    assert call.outbound is not None and call.outbound.flow is not None
    guards = call.outbound.flow.payload_guards
    assert [(guard.path, guard.rule, guard.anchors[0].line_start) for guard in guards] == expected


def test_helper_link_uses_exact_receiver_and_real_invocation(scan: Scan) -> None:
    root, _, ast = scan
    paths = {*HELPERS, "untyped.php"}
    files = [source for source in ast.files if source.relative_path in paths]
    partial = ast.model_copy(update={"files": files, "scanned_files_count": len(files)})
    config = inspect_static_config_files(root, included_paths=sorted(paths), repo_source_id="repo")
    composer = inspect_composer_manifest(root, repo_source_id="repo")
    capabilities = select_framework_adapter(
        ast_result=partial, composer=composer, config_result=config,
    ).build_capability_map(
        repo_source_id="repo", snapshot_hash="a" * 64, total_files_in_archive=len(files),
        excluded_files_count=0, ast_result=partial, composer=composer, config_result=config,
    )
    calls = {call.caller_symbol: call for call in capabilities.external_http_clients}
    assert calls[r"Unused\Checkout::unused"].target_url_or_expr == PROVIDER
    assert calls[r"Invoked\BasketPayClient::createOrder"].target_url_or_expr == PROVIDER
    injected = calls[r"Injected\Checkout::send"]
    assert injected.client_library == "laravel_http"
    assert injected.target_url_or_expr == PROVIDER
    assert injected.outbound_flow is not None
    assert injected.outbound_flow.origin_certainty == "definite"
    assert r"Untyped\Checkout::send" not in calls
    links = [relation for relation in capabilities.relationships if relation.relation == "calls"]
    (link,) = [
        relation for relation in links if relation.source_symbol == r"Invoked\Checkout::send"
    ]
    assert link.target_symbol == r"Invoked\BasketPayClient::createOrder"
    assert [(ref.file_path, ref.line_start) for ref in link.evidence] == [("invoked.php", 8)]
    assert all(relation.target_symbol != r"Unused\Checkout::unused" for relation in links)
