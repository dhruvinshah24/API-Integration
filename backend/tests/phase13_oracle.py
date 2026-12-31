"""Score an already completed offline replay. The oracle never enters a provider request.

python tests/phase13_oracle.py AUDIT_DIRECTORY RESULTS_DIRECTORY
The results directory contains final{cap,matrix,draft}.json and beforematrix.json.
"""

import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path


def score(audit: Path, output: Path) -> None:
    source = (audit / "independent.json").read_bytes()
    assert hashlib.sha256(source).hexdigest() == (
        "276ebbc433b328cf031a918cd1d6ba5c19b800bf0c1c1ce5e615cf7db74ee011"
    )
    for file, digest in json.loads((audit / "hashes.json").read_bytes()).items():
        assert hashlib.sha256(Path(file).read_bytes()).hexdigest() == digest, file
    oracle = json.loads(source)
    with (audit / "requirements.csv").open(encoding="utf-8-sig") as f:
        previous = {r["id"]: r["generated"] for r in csv.DictReader(f)}
    items = json.loads((output / "finalmatrix.json").read_bytes())["items"]
    matrix = {r["requirement_id"]: r for r in items}
    before = {
        r["requirement_id"]: r["status"]
        for r in json.loads((output / "beforematrix.json").read_bytes())["items"]
    }
    assert before == previous and len(matrix) == len(items) == len(oracle) == 46
    assert {x["id"] for x in oracle} == set(matrix) == set(previous)
    draft = json.loads((output / "finaldraft.json").read_bytes())
    cap = json.loads((output / "finalcap.json").read_bytes())
    steps = draft["plan_review"]["steps"]
    implemented = Counter(s["requirement_id"] for row in steps for s in row["scope"])
    assert implemented == Counter(x["id"] for x in oracle if x["action"] == "implement")
    assert len(steps) == 7
    assert len(cap["caller_flows"]) == 5
    results = []
    for row in oracle:
        rid = row["id"]
        item = matrix[rid]
        results.append(
            [
                rid,
                row["operation"],
                before[rid],
                row["expected"],
                item["status"],
                next((s["step_id"] for s in steps if rid in s["guidance"]), "preserve"),
                item["explanation"],
            ]
        )
        assert item["code_evidence"], rid
        for ref in item["code_evidence"]:
            src = next(
                Path(p)
                for p in json.loads((audit / "hashes.json").read_bytes())
                if Path(p).as_posix().endswith("/TideLab/" + ref["file_path"])
            )
            assert (
                1 <= ref["line_start"] <= ref["line_end"] <= len(src.read_bytes().splitlines())
            ), rid
    with (output / "comparison.csv").open("x", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "operation", "before", "expected", "after", "step", "explanation"])
        w.writerows(results)
    mismatch = [r[0] for r in results if r[3] != r[4]]
    print("Before", sum(r[2] == r[3] for r in results), "after", 46 - len(mismatch), "of 46")
    print("Implementation IDs", len(implemented), "scopes", len(steps), "mismatches", mismatch)
    assert not mismatch


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    score(Path(sys.argv[1]), Path(sys.argv[2]))
