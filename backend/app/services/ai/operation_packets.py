"""Content-addressed local evidence sections for a bounded planning synthesis."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings
from app.services.ai.prompt_data import encode_prompt_data
from app.services.storage import StorageService


class SectionStore:
    """Case-isolated encrypted projections. A cache miss never supplies new facts."""

    def __init__(self, settings: Settings, case: UUID, fingerprint: str) -> None:
        self.storage = StorageService(settings.storage_root)
        self.case = case
        self.cipher = AESGCM(hmac.digest(
            settings.jwt_secret_key.encode(),
            f"iap/sections/v1/{case}/{fingerprint}".encode(), "sha256",
        ))
        self.hits = 0

    def path(self, key: str) -> Path:
        return self.storage.resolve_safe_path(f"analysis-cache/{self.case}/section-{key}.bin")

    def load(self, key: str, limit: int) -> dict[str, Any] | None:
        try:
            path = self.path(key)
            if path.stat().st_size > limit * 3 + 4096:
                return None
            raw = path.read_bytes()
            obj = json.loads(self.cipher.decrypt(raw[:12], raw[12:], key.encode()))
            if isinstance(obj, dict):
                self.hits += 1
                return obj
        except (OSError, InvalidTag, ValueError):
            pass
        return None

    def save(self, key: str, record: dict[str, Any]) -> None:
        nonce = os.urandom(12)
        data = self.cipher.encrypt(nonce, encode_prompt_data(record).encode(), key.encode())
        path = self.path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as dest:
                dest.write(nonce + data)
        except OSError:
            # An interrupted or racing writer is never trusted without authentication.
            pass


def _project(batch: list[dict[str, Any]]) -> dict[str, Any]:
    catalog: dict[str, Any] = {}
    output = []
    for original in batch:
        row = original.copy()
        for key in ("outbound_operations", "contract_evidence", "documented_constraints",
                    "uncertainty", "code_files", "doc_source_ids"):
            value = row.pop(key, None)
            if not value:
                continue
            ref = hashlib.sha256(encode_prompt_data(value).encode()).hexdigest()[:20]
            if catalog.setdefault(ref, value) != value:
                raise ValueError("Ambiguous planning evidence ID.")
            row[key + "_ref"] = ref
        output.append(row)
    return {"rows": output, "catalog": catalog}


def package_operations(
    rows: list[dict[str, Any]], budget: int, store: SectionStore | None = None,
) -> dict[str, Any]:
    """Partition by operation then requirement. Never share anchors by method name alone."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    indexed = {r["requirement_id"]: r for r in rows}
    if len(indexed) != len(rows):
        raise ValueError("Duplicate planning requirement.")
    for row in rows:
        groups[row.get("operation") or "shared"].append(row)
    sections = []
    catalog: dict[str, Any] = {}
    for op, group in sorted(groups.items()):
        batches: list[list[dict[str, Any]]] = []
        size = 0
        for row in group:
            n = len(encode_prompt_data(row).encode()) + 1
            if not batches or size + n > budget:
                batches.append([])
                size = 0
            batches[-1].append(row)
            size += n
        for batch in batches:
            raw = encode_prompt_data(batch).encode()
            digest = hashlib.sha256(raw).hexdigest()
            ids = [r["requirement_id"] for r in batch]
            packet = store.load(digest, len(raw)) if store else None
            if packet is None:
                packet = _project(batch)
                if store:
                    store.save(digest, packet)
            if packet != _project(batch):
                raise ValueError("Operation checkpoint disagrees with pinned evidence.")
            if ids != [r["requirement_id"] for r in packet["rows"]]:
                raise ValueError("Operation checkpoint lost requirement identity.")
            for ref, fact in packet["catalog"].items():
                if catalog.setdefault(ref, fact) != fact:
                    raise ValueError("Evidence reference collision.")
            for entry in packet["rows"]:
                target = indexed[entry["requirement_id"]]
                target.clear()
                target.update(entry)
            sections.append((op, ids, len(raw), digest))
    return {"evidence_by_ref": catalog, "operation_sections": sections}


def synthesize(brief: dict[str, Any]) -> None:
    """Second pass for very large plans. The compiler retains the full pinned records."""
    fields = ("requirement_id", "status", "operation", "description", "review_only",
              "candidate_file", "candidate_symbol", "new_target", "check_targets",
              "human_decisions",
              "combine_with_step_for", "unmapped_payload_fields", "category", "source_fact")
    brief["gap_items"] = [
        {k: row[k] for k in fields if k in row} for row in brief["gap_items"]
    ]
    brief.pop("evidence_by_ref")
    brief.pop("operation_contracts")
    brief["context_coverage"]["local_only"] = (
        "Detailed contracts and evidence stay pinned locally by section digest. "
        "Use only supplied scope. Do not infer missing facts."
    )