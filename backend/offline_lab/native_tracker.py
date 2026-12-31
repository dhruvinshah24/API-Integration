"""Native Laravel integration tests of pinned sources in a fresh networkless tmpfs."""

from __future__ import annotations

import io
import shutil
import subprocess  # nosec B404
import sys
import tarfile
from pathlib import Path

from app.services.planning.framework_review import read_context, review
from app.services.repair.coordinated import compose
from app.services.repair.generate import require
from offline_lab.engineering import load
from offline_lab.issue_pair import FIRST, SECOND, pair
from offline_lab.sandbox import IMAGE

BASE = Path(__file__).with_name("tracker132")
PIN = "4b14072612439424cc6e43488810e52f589b1fb2a2acdbcec0edb07f49ac27e3"
TRUSTED = {
    FIRST: "ee240d15662f8fbf523b4b32238e4181fd65a4b068f232c3f192e05bdb2e1367",
    SECOND: "2286bc0243d2962b87851f6b8a2aa700e4ca42ce7009f750766ce11aa88f870c",
}
ORIGINAL = (
    "app/Http/Controllers/Controller.php",
    "app/Http/Controllers/GitIssueController.php",
    "app/Models/GitIssue.php",
    "app/Models/Status.php",
    "config/constants.php",
    "database/migrations/2022_08_17_042709_create_statuses_table.php",
    "database/migrations/2022_08_17_043344_create_git_issues_table.php",
    "database/migrations/2022_08_17_053406_create_jobs_table.php",
    "tests/Unit/ExampleTest.php",
    "tests/Feature/ExampleTest.php",
    "resources/views/index.blade.php",
    "resources/views/layout.blade.php",
    "routes/web.php",
)
FIXTURE = ("bootstrap.php", "TestCase.php", "IssueLedger.php", "Schema.php", "IntegrationTest.php")


def data(base: Path) -> bytes:
    bundle = load(base, base)
    sources = read_context(base / "snapshot", bundle.manifest)
    checked = review(bundle, sources, PIN)
    edits = pair(bundle, tuple(task.plan.step_id for task in checked.tasks))
    files = {k: sources[k] for k in ORIGINAL}
    files.update({k: (BASE / k).read_bytes() for k in FIXTURE})
    candidate, changes = compose(bundle, sources, PIN, edits, b"".join(files[k] for k in FIXTURE))
    require(dict(candidate.after) == TRUSTED, "Unreviewed job bodies")
    require(
        candidate.fingerprint()
        == "252fd95ab8f5f5359e1a6fd64b3b89ca028b8115eaa69af5ff091d558b251594",
        "Fixture dependency drift",
    )
    files.update(changes)
    print("Group fingerprint", candidate.fingerprint(), flush=True)
    buff = io.BytesIO()
    with tarfile.open(mode="w", fileobj=buff) as archive:
        for key, value in files.items():
            info = tarfile.TarInfo(key)
            info.size = len(value)
            info.mode = 0o444
            archive.addfile(info, io.BytesIO(value))
    require(buff.tell() <= 524288, "Fixture too large")
    return buff.getvalue()


def run(base: Path, upstream: bool) -> int:
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Missing Docker")
    command = [
        docker,
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=65532:65532",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--cpus=1",
        "--pids-limit=24",
        "--memory=256m",
        "--memory-swap=256m",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=48m,mode=1777",
        "--tmpfs=/workspace:rw,noexec,nosuid,nodev,size=12m,mode=1777",
        "-i",
        "--entrypoint",
        "/bin/sh",
        IMAGE,
        "-ec",
        "cd /workspace && tar -xf - && mkdir -p bootstrap/cache storage/framework/views "
        "&& exec php -c /opt/iap/php.ini /opt/iap/phpunit-12.phar "
        '--no-configuration --do-not-cache-result --bootstrap bootstrap.php --testdox "$1"',
        "probe",
        "tests" if upstream else "IntegrationTest.php",
    ]
    result = subprocess.run(command, input=data(base), timeout=80, check=False)  # noqa: S603  # nosec B603
    return result.returncode


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]), sys.argv[2:] == ["--upstream"]))
