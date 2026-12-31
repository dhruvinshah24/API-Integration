"""Case-specific test adapter. This is evaluation code, not a project matcher."""

import json
from pathlib import Path
from typing import Any

from app.schemas.documentation import ServiceSpec

HERE = Path(__file__).parent


def sample(schema: dict[str, Any], depth: int = 0) -> Any:
    if depth > 8:
        raise ValueError("Recursive test data")
    if schema.get("nullable"):
        return None
    if schema.get("enum"):
        return schema["enum"][0]
    if schema["type"] == "object":
        return {k: sample(schema["properties"][k], depth + 1) for k in schema["required"]}
    if schema["type"] == "string":
        return {"date-time": "2025-01-02T00:00:00Z", "uri": "https://example.invalid/test"}.get(
            schema.get("format", ""), "sample"
        )
    return {"integer": 1, "boolean": False, "number": 1.0, "array": []}[schema["type"]]


def scenarios(spec: ServiceSpec) -> dict[str, Any]:
    (ep,) = spec.endpoints
    schema = next(x for x in ep.responses if x.status_code == "200").schemas_by_content_type[
        "application/json"
    ]
    row = sample(schema["properties"]["items"]["items"])
    row.update(id=42, name="alpha")
    good = [200, json.dumps(dict(total_count=1, incomplete_results=False, items=[row]))]
    empty = [200, '{"total_count":0,"incomplete_results":false,"items":[]}']
    rows = [row, dict(row, id=53, name="beta")]
    many = [200, json.dumps(dict(total_count=2, incomplete_results=False, items=rows))]
    tests = {
        "roundtrip": [empty],
        "empty": [empty],
        "single": [good, empty],
        "two_rows": [many, empty],
        "repeat": [good, good, empty],
        "write_error": [good, empty],
        "transport": [[0, False]],
        "json": [[200, "{"]],
        "missing": [[200, '{"total_count":0,"incomplete_results":false}']],
        "wrong_type": [[200, '{"items":{}}'], empty],
        "invalid_row": [
            [200, json.dumps(dict(total_count=2, incomplete_results=False, items=[row, None]))],
            empty,
        ],
        "bad_id": [
            [
                200,
                json.dumps(
                    dict(total_count=1, incomplete_results=False, items=[dict(row, id=None)])
                ),
            ],
            empty,
        ],
        "bad_page_two": [good, [503, good[1]], empty],
    }
    for status in [304, 422, 503]:
        tests[str(status)] = [[status, good[1]], empty]
    return tests


def harness(tests: dict[str, Any]) -> str:
    import base64

    raw = base64.b64encode(json.dumps(tests).encode()).decode()
    return (
        (HERE / "fixture.php").read_text(encoding="utf8")
        + """
namespace App\\Http\\Controllers;
use Offline\\Request;
use App\\Value;
// reviewed controller class goes here
__CONTROLLER__
$report=[];
foreach(json_decode(base64_decode('"""
        + raw
        + """'),true) as $case=>$pages){
    $input='C++ & tea ☕#x';
    $failWrite=($case==='write_error');
    $urls=$writes=$options=[];
    $closed=0;
    Value::$records=[];
    $warnings=0;
    set_error_handler(function()use(&$warnings){ $warnings++; return true; });
    try { $outcome=(new ApiController)->results(new Request); }
    catch (\\Throwable $error) {
        $outcome=get_class($error).':'.$error->getMessage();
    }
    restore_error_handler();
    $records=array_map(function($v){return [$v->id??null,$v->name??null];},
        array_values(Value::$records));
    $report[$case]=compact('urls','writes','options','closed','warnings','outcome','records');
}
echo json_encode($report, JSON_THROW_ON_ERROR);
"""
    )
