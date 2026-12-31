"""Set up local demo logins interactively in a new development database."""

from getpass import getpass

from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.auth import User
from app.db.seed import seed_dev_data
from app.db.session import create_db_engine


def main() -> None:
    settings = get_settings()
    url = make_url(settings.database_url)
    if (
        settings.app_env != "development"
        or url.host != "127.0.0.1"
        or url.database != "iap_db"
        or url.query
    ):
        raise SystemExit("Expected a new local iap_db development instance.")
    engine = create_db_engine(settings.database_url)
    try:
        with Session(engine) as session:
            if session.scalar(select(User.id).limit(1)) is not None:
                raise SystemExit("Users already exist. No changes made.")
            print(f"Development accounts on {url.host}:{url.port}/{url.database}")
            password = getpass("Choose a private local password (16+ characters): ")
            if len(password.strip()) < 16 or password != getpass("Repeat password: "):
                raise SystemExit("Password too short or mismatch. No changes made.")
            seed_dev_data(session, settings, password=password)
    finally:
        engine.dispose()
    print("Sign in as dev@local.dev with the password you just chose.")


if __name__ == "__main__":
    main()
