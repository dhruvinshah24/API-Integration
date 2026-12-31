"""Sweep only expired terminal execution directories, retaining their database history."""

import logging
import os
import shutil
import stat
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.db.models import ExecutionRun
from app.services.audit.service import AuditService
from app.services.execution_workspace import execution_parent
from app.services.storage.service import StorageService

logger = logging.getLogger(__name__)
_RETRY_DELAY = timedelta(minutes=5)


def _remove_readonly_git_file(
    operation: Callable[[str], object], path: str, error: BaseException
) -> None:
    if os.name != "nt" or not isinstance(error, PermissionError) or operation is not os.unlink:
        raise error
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & stat.S_IWRITE:
        raise error
    os.chmod(path, info.st_mode | stat.S_IWRITE)
    operation(path)


def sweep_execution_workspaces(db: Session, settings: Settings, *, limit: int = 20) -> int:
    due_at = func.coalesce(ExecutionRun.cleanup_retry_at, ExecutionRun.retention_until)
    runs = db.scalars(
        select(ExecutionRun)
        .where(
            ExecutionRun.status.in_(("accepted", "rejected", "closed")),
            ExecutionRun.cleaned_at.is_(None),
            ExecutionRun.retention_until <= func.now(),
            due_at <= func.now(),
        )
        .order_by(due_at, ExecutionRun.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    storage = StorageService(settings.storage_root)
    cleaned = 0
    for run in runs:
        try:
            parent = execution_parent(storage, run.workspace_id)
            relative = f"workspaces/{run.workspace_id}/executions/{run.id}"
            root = storage.resolve_safe_path(relative)
            if root != parent / str(run.id) or root.is_junction() or root.is_mount():
                raise ValidationDomainError("Execution directory is not a physical workspace.")
            if root.exists():
                shutil.rmtree(root, onexc=_remove_readonly_git_file)
        except (OSError, ValidationDomainError) as exc:
            logger.warning(
                "Execution retention retry needed for %s (%s)", run.id, type(exc).__name__
            )
            failed_at: datetime = db.execute(select(func.clock_timestamp())).scalar_one()
            run.cleanup_retry_at = failed_at + _RETRY_DELAY
            continue
        run.cleanup_retry_at = None
        run.cleaned_at = db.execute(select(func.now())).scalar_one()
        AuditService(db).record_event(
            case_id=run.case_id,
            actor_type="system",
            event_type="execution.workspace_cleaned",
            resource_type="execution_run",
            resource_id=run.id,
            details={},
        )
        cleaned += 1
    db.commit()
    return cleaned
