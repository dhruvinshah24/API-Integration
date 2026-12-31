"""Create a private development profile in a new clone, without touching a database."""

import argparse
import os
import re
import secrets
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-port", type=int, default=5432)
    parser.add_argument("--project", default="iapdev", help="Unique Compose project name")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not 1024 <= args.db_port <= 65535 or not re.fullmatch("[a-z][a-z0-9]{2,31}", args.project):
        parser.error("Use port 1024-65535 and a 3-32 character lowercase project name.")
    if (root / "backend/.env").exists():
        parser.error("Existing backend/.env would override the new profile.")
    example = (root / ".env.example").read_text(encoding="utf-8")
    values = dict(re.findall(r"^([A-Z_]+)=(.*)$", example, re.M))
    overrides = sorted(
        set(values) & set(os.environ)
        | (
            {
                "COMPOSE_PROJECT_NAME",
                "COMPOSE_FILE",
                "IAP_POSTGRES_CONTAINER",
                "ALEMBIC_DATABASE_URL",
            }
            & set(os.environ)
        )
    )
    if overrides:
        parser.error("Clear conflicting shell settings first: " + ", ".join(overrides))
    for key in ("APP_DB_PASSWORD", "POSTGRES_PASSWORD", "JWT_SECRET_KEY"):
        example = example.replace(values[key], secrets.token_hex(32))
    for key, value in {
        "POSTGRES_PORT": str(args.db_port),
        "CORS_ORIGINS": "http://127.0.0.1:5173",
        "STORAGE_ROOT": "'" + (root / "storage").as_posix().replace("'", "\\'") + "'",
        "ALLOWED_REPO_ROOT": "'" + (root / "samples").as_posix().replace("'", "\\'") + "'",
    }.items():
        example = re.sub(
            "^" + key + "=.*$", lambda _, k=key, v=value: k + "=" + v, example, flags=re.M
        )
    example = example.replace("@127.0.0.1:5432/", f"@127.0.0.1:{args.db_port}/")
    example += (
        f"\nCOMPOSE_PROJECT_NAME={args.project}\nIAP_POSTGRES_CONTAINER={args.project}-postgres\n"
    )
    try:
        with open(
            root / ".env", "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
        ) as f:
            f.write(example)
    except FileExistsError:
        parser.error("Existing .env preserved. Use a fresh clone.")
    print(f"Created private .env for {args.project} on port {args.db_port}. No services started.")


if __name__ == "__main__":
    main()
