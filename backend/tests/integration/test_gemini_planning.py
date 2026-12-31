"""Exercise the normal Gemini review coordinator over a mocked native HTTPS boundary."""
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from evaluation.phase9 import run
from tests.unit.test_native_providers import MODELS, envelope, wire


@pytest.mark.parametrize("rules", ["gap-rules-1.16", "gap-rules-1.17"])
def test_hold_repair_preserves_release_and_pinned_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rules: str
) -> None:
    # Replay the original positive control unchanged. Under 1.17 an .invalid
    # destination cannot be a positive control for an implemented operation.
    monkeypatch.setenv("GAP_RULES_VERSION", rules)
    host = "counter.invalid" if rules == "gap-rules-1.16" else "counter.test"
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setenv("AI_MAX_VALIDATION_ATTEMPTS", "2")
    root = tmp_path / "warehouse"
    (root / "app/Clients").mkdir(parents=True)
    client_source = r"""<?php
namespace App\Clients;
use Illuminate\Support\Facades\Http;
final class CounterClient {
 public function hold(string $studio, string $shift) {
  return Http::withHeaders(['X-Studio'=>$studio])->post('https://counter.invalid/v1/holds',
    ['pickup'=>['studio'=>$studio]]);
 }
 public function release(string $ticket, string $studio) {
  if (trim($ticket)==='') { throw new \InvalidArgumentException(); }
  return Http::withHeaders(['X-Studio'=>$studio])->post('https://counter.invalid/v1/releases',
    ['ticket'=>$ticket]);
 }
}
final class BookingDesk {
 public function __construct(private CounterClient $client) {}
 public function book(string $studio,string $shift) {
  return $this->client->hold($studio,$shift);
 }
 public function close(string $ticket, string $studio) {
  $reply=$this->client->release($ticket,$studio);
  if ($reply->status() !== 204) { return false; }
  return true;
 }
}
"""
    (root / "app/Clients/CounterClient.php").write_text(
        client_source.replace("counter.invalid", host)
    )
    (root / "composer.json").write_text('{"require":{"php":"^8.3","laravel/framework":"^11.0"}}')

    (root / "routes").mkdir()
    (root / "routes/web.php").write_text(r"""<?php
use Illuminate\Support\Facades\Route;
use App\Clients\BookingDesk;
Route::post('/book', [BookingDesk::class, 'book']);
Route::post('/close', [BookingDesk::class, 'close']);
""")

    def body(**fields: object) -> dict[str, Any]:
        return {"type": "object", "required": list(fields), "properties": fields}

    def content(schema: dict[str, Any]) -> dict[str, Any]:
        return {"content": {"application/json": {"schema": schema}}}

    string = {"type": "string"}
    paths = {
        "/v1/holds": {
            "post": {
                "operationId": "hold",
                "requestBody": {
                    "required": True,
                    **content(body(pickup=body(studio=string, shift=string))),
                },
                "responses": {
                    "201": {"description": "Reserved"},
                    "422": {"description": "Invalid", **content(body(code=string, field=string))},
                },
            }
        },
        "/v1/releases": {
            "post": {
                "operationId": "release",
                "requestBody": {
                    "required": True,
                    **content(body(ticket={**string, "minLength": 1})),
                },
                "responses": {"204": {"description": "Released"}},
            }
        },
    }
    (tmp_path / "depot.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Counter", "version": "1"},
                "servers": [{"url": f"https://{host}"}],
                "paths": paths,
            }
        )
    )
    (tmp_path / "pins.json").write_text(
        json.dumps(
            {
                p.relative_to(tmp_path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in tmp_path.rglob("*")
                if p.is_file()
            }
        )
    )

    calls = []

    def send(req: httpx.Request) -> httpx.Response:
        data = json.loads(req.content)
        schema = data["generationConfig"]["responseJsonSchema"]
        assert "$ref" not in str(schema)
        calls.append(schema)
        if "findings" in schema["properties"]:
            assert "maxItems" not in str(schema)
            return httpx.Response(200, json=envelope("gemini", '{"findings":[]}'))
        assert "anyOf" not in str(schema)
        text = data["contents"][0]["parts"][0]["text"]
        block = json.loads(text.split('id="scope_bindings">\n')[1].split("\n")[0])
        slots = block["requested_rows"]
        rows = list(slots.values())
        reply: dict[str, Any] = {"complexity": "low"}
        for row in rows:
            edit = row["kind"] == "implementation"
            row.update(
                reason="Map pickup.shift while preserving pickup.studio."
                if edit
                else "Response handling is not established by static evidence.",
                acceptance="The request includes pickup.shift and pickup.studio." if edit else "",
                test="Assert pickup.shift equals the selected shift in the captured request."
                if edit
                else "",
                question="" if edit else "What happens to the documented error fields at runtime?",
            )
        for key, row in slots.items():
            reply[key] = {f: row[f] for f in schema["properties"][key]["required"]}
        if len(calls) == 1:
            bad = next(r for r in rows if r["requirement_id"].startswith("REQ-ERRBODY"))
            assert bad["kind"] == "investigation"
            reply["investigation_" + bad["evidence_ref"]].update(
                kind="implementation",
                step_id="STEP-02",
                depends_on=["STEP-01"],
                operation="POST /v1/releases",
                evidence_ref="BookingDesk.php",
            )
        else:
            assert len(rows) == 1 and rows[0]["kind"] == "investigation"
            for code in ("kind", "depends_on", "operation", "step_id", "evidence_ref"):
                assert "unsupported_" + code in text
            assert "BookingDesk.php" not in text.split('id="verified_findings">')[1]
        return httpx.Response(200, json=envelope("gemini", json.dumps(reply)))

    output = run.replay(
        tmp_path, wire("gemini", send), model=MODELS["gemini"], call_limit=3, token_limit=300000
    )
    assert len(calls) == 3
    plan = output["draft"]
    assert plan.ai_review.refinements == 1
    assert not plan.auth_and_security_requirements
    (step,) = plan.api_integration_steps
    assert step.affected_files == ["app/Clients/CounterClient.php"] and not step.depends_on
    assert "pickup.shift" in step.title
    assert plan.plan_review.steps[0].scope[0].symbol.endswith("CounterClient::hold")
    assert any(q.related_requirement_id.startswith("REQ-ERRBODY") for q in plan.open_questions)
    assert all(
        r.status == "already_implemented"
        for r in output["matrix"].items
        if "/v1/releases" in r.requirement_description
    )
