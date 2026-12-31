"""Single-request documentation and cross-provider attribution regressions."""

import json
import uuid

from app.services.ingestion.postman_parser import PostmanParseResult, extract_postman_document
from app.services.planning.requirement_extractor import _postman_inputs
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_phase4_1_gap_matrix import _make_base_cap, _make_base_spec


def _parse(*, count: int = 1, extra: str = "") -> PostmanParseResult:
    item = {
        "name": "Submit",
        "request": {
            "method": "POST",
            "url": "https://example.test/documents",
            "auth": {"type": "noauth"},
            "body": {
                "mode": "raw",
                "raw": json.dumps(
                    {
                        "batch": {
                            "files": [{"resource": "{{fileDataUri}}", "password": "never-print"}],
                            "related_ids": [],
                            "amount": 0,
                            "category": "A",
                        }
                    }
                ),
            },
        },
        "response": [{"code": 200, "body": '{"sessionId":"never-print"}'}],
        "event": [
            {
                "listen": "test",
                "script": {
                    "exec": [
                        "const r = pm.response.json();",
                        'pm.collectionVariables.set("sessionId", r.sessionId);' + extra,
                    ]
                },
            }
        ],
    }
    doc = {
        "info": {
            "name": "Service",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": [
            {
                "name": "Uploads",
                "description": """
Bearer token generated will be valid for upto **4 hours**.
Total request size limit is **8 MB**.
| Parameter | Type | Description | Required |
| --- | --- | --- | --- |
| files | array | Attachments | Yes |
| resource | string | data:application/pdf;base64,never-print | Either resource or url |
| password | string | Protected | Optional |
| relatedids | array | IDs | Optional |
| amount | number | **Mandatory if** `kind` is `'CREDIT'` | Conditional |
| category | string | Possible values: <br>`BASIC`, `PRO` | Yes |

| **Response code** | Description |
| --- | --- |
| 200 | OK |
| 401 | Unauthorized |
""",
                "item": [item] * count,
            }
        ],
    }
    return extract_postman_document(json.dumps(doc).encode(), source_id="doc", filename="test.json")


def test_single_request_folder_tables_and_static_binding() -> None:
    result = _parse()
    ep = result.endpoints[0]
    assert not ep.auth_scheme_names
    assert ep.description and "up to 4 hours" in ep.description and "8 MB" in ep.description
    assert "response.sessionId -> variable sessionId" in ep.description
    assert ep.error_codes == ["401"] and not ep.responses[-1].schemas_by_content_type
    assert [r.status_code for r in ep.responses] == ["200", "401"]
    assert any(e.schema_path == "item[0].description" for e in ep.evidence)
    assert any("relatedids" in w and "related_ids" in w for w in result.warnings)
    assert "never-print" not in repr(result)
    assert ep.request_body
    schemas = list(ep.request_body.schemas_by_content_type.values())
    assert schemas[0]["properties"]["batch"]["required"] == ["files", "category"]
    paths = _postman_inputs(schemas)["postman_input_paths"]
    resource = paths["batch.files[].resource"]
    assert resource["x-postman-placeholder"] == "{{fileDataUri}}"
    assert resource["x-postman-data-uri-prefix"] == "data:application/pdf;base64,"
    assert resource["x-postman-requirement"] == "either resource or url"
    assert paths["batch.amount"]["type"] == "number"
    assert paths["batch.amount"]["x-postman-condition"] == "mandatory if kind = CREDIT"
    assert paths["batch.category"]["x-postman-condition"] == "one of BASIC, PRO"
    assert paths["batch.files[].password"]["x-postman-requirement"] == "optional"


def test_no_shared_folder_inference_or_complex_script_execution() -> None:
    for ep in _parse(count=2, extra="throw Error('never-print');").endpoints:
        assert not ep.error_codes
        assert not ep.description
        assert "never-print" not in repr(ep)
        assert ep.request_body
        assert "required" not in repr(ep.request_body.schemas_by_content_type)


def test_bearer_on_unrelated_service_cannot_cover_global_auth() -> None:
    spec = _make_base_spec(str(uuid.uuid4()))
    cap = _make_base_cap(str(uuid.uuid4()), auth_and_middleware=[])
    call = cap.external_http_clients[0]

    def status() -> str:
        return next(
            i.status
            for i in _match(spec, cap).items
            if i.service_spec_fact.spec_section == "auth_schemes"
        )

    assert status() == "already_implemented"
    call.target_url_or_expr = "https://other.test/v1/payments"
    assert status() == "missing"
