"""Typed test entry point for the immutable Phase 8.2 reference executable."""

import hashlib
import json
from pathlib import Path
from runpy import run_path

FROZEN_CORPUS = Path(__file__).resolve().parents[1] / "evaluation/phase82/v1"


def run_evaluation() -> None:
    """Authenticate the exact legacy script before loading it, then run all its checks."""
    source = FROZEN_CORPUS / "measure.py"
    manifest = json.loads((FROZEN_CORPUS / "manifest.json").read_bytes())
    if hashlib.sha256(source.read_bytes()).hexdigest() != manifest["evaluator_sha256"]:
        raise ValueError("Frozen hash mismatch for measure.py")
    run_path(str(source), run_name="__main__")
