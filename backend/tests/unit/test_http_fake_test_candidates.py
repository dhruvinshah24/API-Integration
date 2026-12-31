import pytest

from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis.adapters.generic_php import _http_fake_tests


@pytest.mark.parametrize("checked_path", ["/v1/reservations", "/v1/unrelated"])
def test_http_fake_candidate_requires_matching_literal_assertion(checked_path: str) -> None:
    target = "https://booking.test/v1/reservations"
    method = "test_request_payload"
    cls = r"Tests\Feature\BookingTest"
    call = {
        "class_name": r"Illuminate\Support\Facades\Http", "dispatch_path": "direct",
        "arg_count": 1, "symbol_name": f"{cls}::{method}", "line_start": 5, "line_end": 5,
    }
    scanner = PhpAstScannerResult.model_validate({
        "ast_schema_version": "1.0", "php_runtime_version": "8.3", "nikic_version": "5.10.0",
        "target_php_version": "8.3", "scanned_files_count": 1, "total_records_count": 5,
        "files": [{
            "relative_path": "tests/Feature/BookingTest.php", "line_count": 8,
            "declarations": [{
                "kind": "class", "name": "BookingTest", "fqn": cls, "extends": r"Tests\TestCase",
                "line_start": 1, "line_end": 8,
                "methods": [{"name": method, "line_start": 2, "line_end": 7}],
            }],
            "static_calls": [
                dict(call, method_name="preventStrayRequests", arg_count=0),
                dict(call, method_name="fake", array_keys=[target]),
                dict(call, method_name="assertSent", excerpt=(
                    "Http::assertSent(fn ($request) => $request->method() === 'POST' && "
                    f"$request->url() === 'https://booking.test{checked_path}'"
                )),
            ],
        }],
    })

    candidates = _http_fake_tests(scanner)
    if checked_path == "/v1/reservations":
        (candidate,) = candidates
        assert (candidate.method, candidate.http_method, candidate.url) == (method, "POST", target)
    else:
        assert not candidates
