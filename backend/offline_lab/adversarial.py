"""Negative controls and transactional rollback for the frozen, local release lab."""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.services.repair.candidate import canonical, generate
from app.services.repair.gates import score
from app.services.repair.generate import require
from app.services.repair.isolation import materialize, read_snapshot, rehearse, rollback
from offline_lab.rehearsal import PIN, load
from tests.unit.test_curl_repairs import PHP, contract, inspect, match, repairs


def controls() -> dict[str, Any]:
    # Binary task: does this specific static mutation justify a scoped repair?
    labels: dict[str, bool | None] = {
        "both faults": True,
        "only wrong encoding": True,
        "only unsafe read": True,
        "no dispatch": False,
        "wrong route": False,
        "unknown origin": False,
        "conditional headers": False,
        "stale": False,
        "duplicate": False,
        "second": False,
        "truncated": False,
        "changed": False,
        "optional and different property": False,
        "wrong destination": False,
        "different handle": False,
        "test-only path": False,
        "guarded and encoded": False,
    }
    result = {}
    guarded = PHP.replace(
        b"curl_close", b"if (curl_getinfo($h,CURLINFO_HTTP_CODE) != 200) return [];\n    curl_close"
    )
    encoded = PHP.replace(b"htmlspecialchars", b"rawurlencode")
    cases = {
        "both faults": PHP,
        "only wrong encoding": guarded,
        "only unsafe read": encoded,
        "no dispatch": PHP.replace(b"curl_exec($h)", b"null"),
        "unknown origin": PHP.replace(b"https://catalog.example.org", b"https://$host"),
        "conditional headers": PHP.replace(
            b"$result = curl_exec",
            b"if ($u) curl_setopt($h,CURLOPT_USERPWD,$u);\n    $result = curl_exec",
        ),
        "different handle": PHP.replace(b"curl_exec($h)", b"curl_exec($other)"),
        "guarded and encoded": guarded.replace(b"htmlspecialchars", b"rawurlencode"),
    }
    for name in labels:
        spec = (
            contract(required=False, key="notBooks")
            if name.startswith("optional")
            else (
                contract(host="unknown.example.org") if name == "wrong destination" else contract()
            )
        )
        if name == "test-only path":
            # Build the actual observation, changing only the path of the source.
            from hashlib import sha256

            from app.services.analysis.site_evidence import collect_sites

            key = "tests/Feature/SomethingTest.php"
            result[name] = bool(collect_sites({key: PHP}, {key: sha256(PHP).hexdigest()}, "repo"))
        else:
            cap = inspect(
                code=cases.get(name, PHP),
                method=b"other" if name == "wrong route" else b"lookup",
                issue=name
                if name in {"stale", "duplicate", "second", "truncated", "changed"}
                else None,
            )
            result[name] = bool(cap.external_http_clients and repairs(match(spec, cap)))
    return dict(labels=labels, decisions=result, metrics=score(labels, result))


def verify(base: Path, review: Path) -> dict[str, Any]:
    b = load(base)
    manifest = json.loads((review / "manifest.json").read_bytes())
    observed = frozenset(manifest["observed"])
    probe = manifest["probe_sha256"]
    src = base / "snapshot"
    original = read_snapshot(src, b.manifest)
    proposal = generate(b, original, pin=PIN, observed=observed, probe_hash=probe)
    (path,) = manifest["files"]
    require(proposal.fingerprint() == manifest["candidate_sha256"], "Candidate drift")
    statuses = {}
    with tempfile.TemporaryDirectory(prefix="iap-negative-") as tmp:
        scratch = Path(tmp)
        for name in (
            "path",
            "other method",
            "unrelated",
            "evidence",
            "hash",
            "security",
            "scope",
            "extra file",
            "source",
        ):
            working = materialize(original, scratch)
            candidate = proposal
            if name == "source":
                with (working / path).open("ab") as fp:
                    fp.write(b"\n")
            elif name == "extra file":
                (working / "extra.php").write_bytes(b"<?php")
            elif name == "scope":
                candidate = replace(candidate, symbol="Different::method")
            elif name == "evidence":
                candidate = replace(candidate, proof=b"{}")
            else:
                patch = json.loads(candidate.request)
                file = patch["patches"][0]
                if name == "path":
                    file["file_path"] = "../outside.php"
                elif name == "hash":
                    file["expected_before_sha256"] = "a" * 64
                else:
                    file["hunks"][0]["replace_block"] += (
                        " system($arg);" if name == "security" else " unrelated();"
                    )
                    if name == "other method":
                        file["hunks"][0]["search_block"] = "public function search()"
                candidate = replace(candidate, request=canonical(patch))
            original_tree = set(scratch.iterdir())
            try:
                rehearse(
                    b,
                    working,
                    scratch,
                    candidate,
                    trusted_pin=PIN,
                    reviewed_fingerprint=proposal.fingerprint(),
                    observed=observed,
                    probe_hash=probe,
                )
            except ValueError as exc:
                statuses[name] = str(exc)
            require(name in statuses and set(scratch.iterdir()) == original_tree, "Tamper accepted")
        edited = rehearse(
            b,
            src,
            scratch,
            proposal,
            trusted_pin=PIN,
            reviewed_fingerprint=proposal.fingerprint(),
            observed=observed,
            probe_hash=probe,
        )
        with (edited / path).open("ab") as fp:
            fp.write(b"\n")
        try:
            rollback(src, edited, scratch, b, proposal)
        except ValueError as exc:
            statuses["rollback conflict"] = str(exc)
        require("rollback conflict" in statuses, "Rollback overwrote conflicting file")
    require(read_snapshot(src, b.manifest) == original, "Source changed")
    return dict(tampering=statuses, controls=controls())


if __name__ == "__main__":
    data = verify(Path(sys.argv[1]), Path(sys.argv[2]))
    with Path(sys.argv[3]).open("x", encoding="utf8") as out:
        json.dump(data, out, indent=2)
    print(data["controls"]["metrics"], len(data["tampering"]))
