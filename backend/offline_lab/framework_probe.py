"""Pinned framework probes on isolated source projections. Never boot a target."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.services.repair.candidate import digest
from app.services.repair.generate import require
from offline_lab.sandbox import php

# Reviewed inputs. The before and after hashes are separate allowlists.
SOURCES = {
    "tracker/app/Jobs/CreateIssue.php": (
        "d5ec671815a53aea1655285175e3a0ed902e965320d3c31f3711a70ad9096d6d"
    ),
    "tracker/app/Jobs/UpdateIssue.php": (
        "922a229ff038ba58f1f881131b0775f1e347ffe7c7e625b41fcb6b854f6f3216"
    ),
    "activities/app/Exceptions/Strava/StravaApiException.php": (
        "006cb3bd2c8f0655965e9756d7a616cb1f20f69e396f9d558918f0ed41991622"
    ),
    "activities/app/Exceptions/Strava/StravaRateLimitException.php": (
        "7a4d45f935ef2e6e0acd1d02f7ca599e5c84ba4006494355a754fa6430ad5099"
    ),
    "activities/app/Exceptions/Strava/StravaTokenExpiredException.php": (
        "a27331f012682ae02cd9b1b234722f1a28fe4459905c623e71570e79e6603aef"
    ),
    "activities/app/Services/Strava/StravaApiService.php": (
        "04bbfa1a053808c6afab13f0296feeee566c8162f46442d30348d067bef4ce49"
    ),
    "release/app/Services/UpdateChecker.php": (
        "516f5b87c4a5c12beea33a7f467c2592b166084478eac710b1cbb742cd935e99"
    ),
}
REVISED = {
    "activities/app/Services/Strava/StravaApiService.php": (
        "57defdefb7403cdc65d2d4a7a818c1a243700fa8d3862fc1e0bee76540648581"
    ),
    "release/app/Services/UpdateChecker.php": (
        "2ba8a89365b1463200a012559e20f8710ef9d9580d5baa3969625d74dd71cef5"
    ),
}


def run(base: Path, projections: dict[str, Path] | None = None) -> dict[str, Any]:
    code = Path(__file__).with_name("framework_probe.php").read_text(encoding="utf8")
    classes = []
    for name, pin in SOURCES.items():
        project, file = name.split("/", 1)
        path = base / project / "snapshot" / file
        if projections is not None and name in REVISED:
            path = projections[project] / file
            pin = REVISED[name]
        data = path.read_bytes()
        require(digest(data) == pin, "Reviewed input changed")
        text = data.decode().split("<?php", 1)[1].strip()
        namespace, contents = text.split(";", 1)
        classes.append(namespace + " {" + contents + "\n}")
    original = (base / "release/snapshot/tests/Feature/Services/UpdateCheckerTest.php").read_bytes()
    require(
        digest(original) == "2ed4476c440651802ef4ba61877a42ab82adfda04fd68d4d002f06c3d972e551",
        "Test drift",
    )
    closure = original.decode().split("\nit(", 1)[1].split("\nit(", 1)[0].strip()
    script = code.replace("// REVIEWED_CLASSES", "\n".join(classes)).replace(
        "// REVIEWED_TEST", "it(" + closure
    )
    return dict(json.loads(php(script.encode(), "probe")))


if __name__ == "__main__":
    data = run(Path(sys.argv[1]))
    print(json.dumps(data, indent=2))
