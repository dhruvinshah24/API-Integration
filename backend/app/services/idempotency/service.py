"""Atomic PostgreSQL-backed idempotency handling with concurrent race safety."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.db.models.job import IdempotencyKey
from app.services.audit.service import AuditService


@dataclass(frozen=True, slots=True)
class IdempotencyReplay:
    """Previously persisted response returned for a duplicate Idempotency-Key."""

    status_code: int
    body: dict[str, Any]


def compute_request_hash(
    *,
    method: str,
    endpoint: str,
    workspace_id: uuid.UUID,
    payload: dict[str, Any],
) -> str:
    """Compute canonical SHA-256 hash for request scoping and payload comparison."""
    canonical = json.dumps(
        {
            "method": method.upper(),
            "endpoint": endpoint,
            "workspace_id": str(workspace_id),
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotencyService:
    """Lookup, persist, and conflict-check API idempotency records."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._audit = AuditService(db)

    def check_existing(
        self,
        *,
        user_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        request_hash: str,
        case_id: uuid.UUID | None = None,
    ) -> IdempotencyReplay | None:
        """Return stored response on exact match, or audit+raise 409 on payload mismatch."""
        existing = self._db.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.endpoint == endpoint,
                IdempotencyKey.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

        if existing is None:
            return None

        if existing.request_hash != request_hash:
            self._audit.record_standalone_event(
                actor_type="user",
                actor_id=user_id,
                case_id=case_id,
                event_type="idempotency.conflict",
                resource_type="idempotency_key",
                resource_id=existing.id,
                details={
                    "endpoint": endpoint,
                    "idempotency_key": idempotency_key,
                    "expected_hash": existing.request_hash,
                    "received_hash": request_hash,
                },
            )
            raise ConflictError(
                "Idempotency-Key has already been used with a different request payload."
            )

        return IdempotencyReplay(
            status_code=existing.response_status,
            body=existing.response_body_json,
        )

    def stage_record(
        self,
        *,
        user_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        request_hash: str,
        response_status: int,
        response_body: dict[str, Any],
    ) -> IdempotencyKey:
        """Add an IdempotencyKey row inside the caller's active transaction."""
        record = IdempotencyKey(
            user_id=user_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_status=response_status,
            response_body_json=response_body,
        )
        self._db.add(record)
        self._db.flush()
        return record
