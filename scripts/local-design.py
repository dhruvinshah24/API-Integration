"""Windows demo process entry points. Only use with local-design.ps1."""
import os
import sys
import threading
import time
from pathlib import Path

from app.core.config import get_settings


def watch_stop(callback):
    marker = Path(os.environ["IAP_DEMO_STOP"])

    def watch():
        while not marker.exists():
            time.sleep(0.5)
        callback()

    threading.Thread(target=watch, daemon=True).start()


def main():
    settings = get_settings()
    if not (
        settings.database_url.endswith("@127.0.0.1:55439/iap_design")
        and settings.migration_database_url.endswith("@127.0.0.1:55439/iap_design")
        and settings.app_env == "development"
        and settings.ai_provider == "mock"
        and settings.storage_root.resolve() == Path(os.environ["STORAGE_ROOT"]).resolve()
    ):
        raise RuntimeError("Unexpected demo settings")
    if sys.argv[1] == "api":
        import uvicorn

        from app.main import create_app

        server = uvicorn.Server(uvicorn.Config(create_app(settings), host="127.0.0.1", port=8202))
        watch_stop(lambda: setattr(server, "should_exit", True))
        server.run()
    elif sys.argv[1] == "worker":
        from app.core.logging import configure_logging
        from app.db.session import create_db_engine, create_session_factory
        from app.worker.handlers import analyse_repo
        from app.worker.runner import ExecutionWorker
        from evaluation.enterprise.measure import mounted

        # Use the existing read-only Docker transport on Desktop. Never run PHP.
        scan = analyse_repo.scan_repository

        def portable(runner, conf, **kwargs):
            with mounted(kwargs["root"], conf) as readonly:
                return scan(readonly, conf, **kwargs)

        analyse_repo.scan_repository = portable
        configure_logging(settings.log_level)
        engine = create_db_engine(settings.database_url)
        worker = ExecutionWorker(settings=settings, session_factory=create_session_factory(engine))
        watch_stop(worker.request_shutdown)
        try:
            worker.run_forever()
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
