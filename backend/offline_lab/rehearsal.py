"""Offline regression of one independently reviewed controller, never a generic script runner."""

from __future__ import annotations

import difflib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.repair.candidate import Bundle, canonical, digest, generate
from app.services.repair.gates import Checks
from app.services.repair.generate import require
from app.services.repair.isolation import read_snapshot, rehearse, rollback
from app.services.repair.security import audit
from offline_lab.probe import harness, scenarios
from offline_lab.sandbox import IMAGE, php
from offline_lab.verify import behaviour, contract, inspect_probes

PIN = "bb8a129479dc05e3497087e32aadf59b5369966f50effa48b451e3923a32b662"
OLD = "1e051cdd7c189d0612281bc7591953e6261ceb17f58d8f7b8b92100c4f4d3d82"
NEW = "19e46d01192ee6e1f0ab063368b552baec2bf2191c96dd88542ff247e05b57a3"


def load(base: Path) -> Bundle:
    def read(name: str) -> bytes:
        return (base / (name + ".json")).read_bytes()

    return Bundle(
        ServiceSpec.model_validate_json(read("ServiceSpec")),
        CapabilityMap.model_validate_json(read("CapabilityMap")),
        GapMatrix.model_validate_json(read("Gap")),
        IntegrationPlanDraft.model_validate_json(read("Draft")),
        json.loads(read("manifest")),
    )


def run(base: Path, out: Path) -> None:
    out.mkdir(exist_ok=False)
    bundle = load(base)
    require(bundle.binding() == PIN, "Evaluation input drift")
    root = base / "snapshot"
    files = read_snapshot(root, bundle.manifest)
    (path,) = bundle.plan.api_integration_steps[0].affected_files
    before = files[path]
    require(digest(before) == OLD, "Only the inspected fixture is permitted")

    def save(name: str, result: object) -> None:
        (out / (name + ".json")).write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8"
        )

    tests = scenarios(bundle.spec)
    save("inputs", tests)
    template = harness(tests)
    (out / "test-template.php.txt").write_text(template, encoding="utf8")

    def measure(code: bytes, label: str) -> tuple[dict[str, Any], str]:
        require(digest(code) == (OLD if label == "before" else NEW), "Unreviewed PHP")
        # Retain exactly the inspected class bytes. Resolve dependencies against local doubles.
        subject = "class ApiController" + code.decode().split("class ApiController", 1)[1]
        lint = php(code, "lint").decode()
        (out / (label + "-lint.log")).write_text(lint, encoding="utf8")
        script = template.replace("__CONTROLLER__", subject)
        result = json.loads(php(script.encode(), "probe"))
        require(result.keys() == tests.keys(), "Incomplete probe")
        save(label, result)
        try:
            static = php(script.split("$report=[];")[0].encode(), "static").decode()
        except RuntimeError as e:
            static = str(e)
        (out / (label + "-phpstan.log")).write_text(static, encoding="utf8")
        return result, static

    original, old_static = measure(before, "before")
    failed = inspect_probes(original, original)
    require(
        all(failed.values()) and old_static.count("class.nameCase") == 2,
        "Pre-fix reproduction unverified",
    )
    observed = frozenset(["query", "response", "row_boundary", "masked_failure", "class_case"])
    proof_hash = digest(canonical([digest(template.encode()), original, old_static]))
    candidate = generate(bundle, files, pin=PIN, observed=observed, probe_hash=proof_hash)
    require(candidate.after_hash == NEW, "Review the new candidate independently")
    (out / "candidate.json").write_bytes(candidate.request)
    save(
        "manifest",
        dict(
            **json.loads(candidate.proof),
            input_pin=PIN,
            step=candidate.step_id,
            candidate_sha256=candidate.fingerprint(),
            before=OLD,
            after=NEW,
            image=IMAGE,
            test_template_sha256=digest(template.encode()),
            generation="offline rehearsal",
            authorized=False,
        ),
    )
    with tempfile.TemporaryDirectory(prefix="iap-repair-") as tmp:
        scratch = Path(tmp)
        isolated = rehearse(
            bundle,
            root,
            scratch,
            candidate,
            trusted_pin=PIN,
            reviewed_fingerprint=candidate.fingerprint(),
            observed=observed,
            probe_hash=proof_hash,
        )
        after = read_snapshot(isolated, {**bundle.manifest, path: NEW})[path]
        diff = list(
            difflib.unified_diff(
                before.decode().splitlines(keepends=True),
                after.decode().splitlines(keepends=True),
                "a/" + path,
                "b/" + path,
            )
        )
        (out / "candidate.diff").write_bytes("".join(diff).encode())
        restored = rollback(root, isolated, scratch, bundle, candidate)
        verified = read_snapshot(restored, bundle.manifest) == files
        patched, new_static = measure(after, "after")
    require(read_snapshot(root, bundle.manifest) == files, "Original source changed")
    checks = behaviour(patched)
    original_checks = behaviour(original)
    wire = contract(bundle.spec, patched, original)
    limits = (
        "No eligible existing target PHP tests in the sanitized snapshot.",
        "CLI and model doubles cannot establish Laravel 5.2 runtime, PDO or concurrency behavior.",
        "Consumed response fields only. Other nested response fields and formats remain open.",
        "No Composer lock or compatible dependency installation in the snapshot.",
        "No provider authentication or live behavior tested. Six investigations remain.",
    )
    gate = Checks(
        integrity=True,
        lint=True,
        static="[OK]" in new_static,
        security=not audit(before, after),
        reproduction=inspect_probes(original, patched),
        behaviour=checks,
        regression=None,
        contract=wire,
        rollback=verified,
        limitations=limits,
    )
    save(
        "quality",
        dict(
            **gate.report(),
            original=original_checks,
            files=1,
            methods=1,
            lines_added=sum(line.startswith("+") for line in diff[2:]),
            lines_removed=sum(line.startswith("-") for line in diff[2:]),
            probes=len(checks),
            existing_tests_executed=0,
        ),
    )
    states = []
    for row in bundle.matrix.items:
        rid = row.requirement_id
        events: list[list[object]] = [["analysis", row.status, "Gap.json"]]
        if rid in bundle.plan.api_integration_steps[0].target_requirement_ids:
            events.extend(
                [
                    ["suspected", "partial", "Gap.json"],
                    ["proposed", "review only", "Draft.json"],
                    ["reproduced", "observed", "before.json"],
                    ["generated", candidate.after_hash, "candidate.json"],
                    ["isolated", candidate.after_hash, "manifest.json"],
                    ["behaviour", all(checks.values()), "after.json"],
                    ["existing regressions", "unavailable", "quality.json"],
                    ["contract subset", all(wire.values()), "quality.json"],
                    ["security subset", gate.security, "security.json"],
                    ["outcome", gate.verdict, "quality.json"],
                ]
            )
        states.append(dict(requirement=rid, events=events))
    save("history", states)
    save(
        "security",
        dict(
            allowed_method=candidate.symbol,
            image=IMAGE,
            findings=audit(before, after),
            checks=[
                "source and evidence pins",
                "fixed recipe regeneration",
                "method boundary",
                "credential redaction",
                "no new sinks or origins",
                "non-root read-only sandbox",
                "no mounts or networking",
                "no dependency changes",
                "isolated rollback verified",
            ],
            limits=[
                "No comprehensive security certification",
                "No migration, deployment or approval",
            ],
        ),
    )
    print(
        gate.verdict,
        "before",
        sum(original_checks.values()),
        "after",
        sum(checks.values()),
        "of",
        len(checks),
        "contract",
        sum(wire.values()),
        "/",
        len(wire),
        flush=True,
    )
    require(gate.verdict == "VALIDATED WITH LIMITATIONS", "Review failing checks")


if __name__ == "__main__":
    directory = Path(sys.argv[2])
    try:
        run(Path(sys.argv[1]), directory)
    except Exception as exc:
        if directory.is_dir() and not isinstance(exc, FileExistsError):
            with (directory / "blocked.json").open("x", encoding="utf8") as fp:
                json.dump(
                    {
                        "verdict": "REJECTED" if isinstance(exc, ValueError) else "INCONCLUSIVE",
                        "cause": type(exc).__name__,
                    },
                    fp,
                )
        raise
