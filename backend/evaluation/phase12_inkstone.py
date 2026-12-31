"""Reproduce the immutable external Phase 11 case offline without executing its PHP."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from evaluation.phase9 import run

FREEZE = "1dd14ac50ac874e8df80733b8b6b302ded9a5144789be1b6d79de9053c70b960"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fixture(root: Path, archive: Path, contract: Path) -> None:
    frozen = (archive / "freeze.json").read_bytes()
    if digest(frozen) != FREEZE:
        raise ValueError("Unexpected Phase 11 freeze")
    for name, expected in json.loads(frozen)["files"].items():
        if digest((archive / name).read_bytes()) != expected:
            raise ValueError(name)
    pins = (archive / "pins.json").read_bytes()
    (root / "pins.json").write_bytes(pins)
    (root / "depot.json").write_bytes(contract.read_bytes())
    with ZipFile(archive / "Inkstone.zip") as source:
        for name in json.loads(pins):
            if name.startswith("warehouse/"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source.read(name.removeprefix("warehouse/")))
    # The shared replay checks every extracted byte and spec against the pinned hashes.


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("contract", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Assertions are required for this evaluation")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixture(root, args.archive, args.contract)
        with patch.object(run, "ROOT", root), patch.dict(os.environ, AI_PROVIDER="mock"):
            result = run.replay(
                root,
                run.api.MockAIProvider(),
                model="mock-planner-v1",
                call_limit=2,
                token_limit=320000,
            )
    cap = result["cap"]
    assert len(cap.external_http_clients) == 4
    edges = [e.callback for e in cap.relationships if e.relation == "transaction_callback"]
    assert len(edges) == 4
    routes = {"submit": "send", "inspect": "refresh", "approve": "sign", "cancel": "withdraw"}
    for call in cap.external_http_clients:
        assert not call.callable_reachability
        action = routes.pop(call.caller_symbol.split("::")[-1])
        (edge,) = [e for e in edges if e.source.endswith("::" + action)]
        assert edge.helper.endswith("::record") and edge.invocation[0] == 49
        assert edge.captures[0].name == "edition" and edge.captures[0].origin == "parameter"
        assert [a.expression for a in edge.arguments] == (
            ["$edition", "$input['proof']"] if action == "sign" else ["$edition"]
        )
        assert {e.symbol_name for e in call.invocation_evidence} >= {
            edge.target,
            edge.source,
            edge.helper,
            "App\\Press\\RunDesk::" + action,
        }
    oracle = json.loads((args.archive / "oracle.json").read_bytes())
    plan = result["draft"].model_dump(mode="json")
    rows = result["matrix"].model_dump(mode="json")["items"]
    statuses = {row["requirement_id"]: row["status"] for row in rows}
    dispositions = plan["plan_review"]["dispositions"]
    by_id = {d["requirement_id"]: d["kind"] for d in dispositions}
    assert len(by_id) == len(dispositions) == 16
    assert len(rows) == len(statuses) == len(oracle) == 33
    assert len(plan["api_integration_steps"]) == 3 and plan["ai_review"]["status"] == "passed"
    for step in plan["api_integration_steps"]:
        assert step["affected_files"] == ["app/Press/PrintGateway.php"]
    for label in oracle:
        key = label["id"]
        assert statuses[key] == label["status"], key
        assert by_id.get(key, "preserve") == label["disposition"], key
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            [dict(row, disposition=by_id.get(row["requirement_id"], "preserve")) for row in rows],
            stream,
            indent=2,
        )
    print("33/33 classifications and dispositions, 4/4 paths, 3 implementation steps")


if __name__ == "__main__":
    main()
