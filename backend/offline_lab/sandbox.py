"""Run only the reviewed offline probes in the local validation image."""

import shutil
import subprocess  # nosec B404
import uuid

IMAGE = "sha256:88ac38e41ffee92291277bf7ded3553144bd6d62f917e07a35f190c7ff4b6c61"


def php(data: bytes, stage: str) -> bytes:
    docker = shutil.which("docker")
    if not docker or len(data) > 1024 * 1024:
        raise ValueError("Sandbox unavailable or input exceeds the limit")
    name = "iap-lab-" + uuid.uuid4().hex
    command = ["php", "-c", "/opt/iap/php.ini"]
    choices = {
        "lint": [*command, "-l"],
        "probe": command,
        "static": [
            "sh",
            "-ec",
            "cat > /tmp/probe.php && php -c /opt/iap/php.ini -d memory_limit=224M "
            "/opt/iap/phpstan.phar analyse -c /opt/iap/phpstan.neon --debug "
            "--no-progress --no-interaction /tmp/probe.php",
        ],
    }
    args = [
        docker,
        "run",
        "--pull=never",
        "--rm",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65532:65532",
        "--memory=256m",
        "--memory-swap=256m",
        "--pids-limit=24",
        "--cpus=1",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=48m,mode=1777",
        "-i",
        "--entrypoint",
        choices[stage][0],
        IMAGE,
        *choices[stage][1:],
    ]
    try:
        r = subprocess.run(args, input=data, capture_output=True, timeout=55, check=False)  # noqa: S603  # nosec B603
    except subprocess.TimeoutExpired:
        subprocess.run([docker, "stop", "-t", "1", name], timeout=10, check=False)  # noqa: S603  # nosec B603
        raise
    if r.returncode or len(r.stdout) > 256 * 1024:
        raise RuntimeError(
            f"{stage} exit {r.returncode} " + (r.stderr + r.stdout)[-1450:].decode(errors="replace")
        )
    return r.stdout
