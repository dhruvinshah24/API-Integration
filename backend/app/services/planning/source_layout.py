"""Find advisory component locations from a single real PSR-4 root, never by folder name alone."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.schemas.capability_map import CapabilityMap
from app.services.execution_patch import safe_php_path
from app.services.planning.laravel_layout import _unique


@dataclass(frozen=True)
class Location:
    directory: str
    namespace: str
    basis: str
    root: str
    prefix: str


def discover(
    cap: CapabilityMap,
    files: set[str],
    composer: str,
    content: str,
    *,
    prefer_features: bool = False,
) -> dict[str, Location]:
    idx = cap.repository_index
    if not idx or idx.snapshot_hash != cap.snapshot_hash or not complete(cap):
        return {}
    root = composer.removesuffix("composer.json")
    if root and not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/", root):
        return {}
    all_paths = files | {f.path for f in idx.files}
    if (
        not composer
        or composer not in files
        or not content
        or "\ufffd" in content
        or {p for p in all_paths if p.lower().split("/")[-1] == "composer.json"} != {composer}
        or any(not p.startswith(root) for p in all_paths)
    ):
        return {}
    parsed = {f.path: f.role for f in idx.files if f.state == "parsed" and f.path in files}
    if any(
        p.lower().endswith(".php") and (not safe_php_path(p) or p not in parsed) for p in all_paths
    ):
        return {}
    try:
        doc = json.loads(content, object_pairs_hook=_unique)
        main = doc["autoload"]["psr-4"]
        dev = doc.get("autoload-dev", {}).get("psr-4", {})
        if not isinstance(main, dict) or not isinstance(dev, dict):
            return {}
        laravel = (
            cap.framework_detection.primary_framework == "laravel"
            and isinstance(doc.get("require", {}).get("laravel/framework"), str)
            and root + "bootstrap/app.php" in parsed
            and any(root + p in parsed for p in ("routes/web.php", "routes/api.php"))
        )
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
        return {}
    if cap.framework_detection.primary_framework == "laravel" and not laravel:
        return {}
    mounts: dict[str, str] = {}
    for prefix, folder in (*main.items(), *dev.items()):
        if (
            not re.fullmatch(r"(?:[A-Za-z_]\w*\\)+", prefix, re.ASCII)
            or not isinstance(folder, str)
            or not re.fullmatch(r"[\w-]+(?:/[\w-]+)*/?", folder, re.ASCII)
        ):
            return {}
        folder = folder.rstrip("/") + "/"
        if not safe_php_path(folder + "Probe.php") or any(
            prefix.lower().startswith(ns.lower())
            or ns.lower().startswith(prefix.lower())
            or folder.lower().startswith(path.lower())
            or path.lower().startswith(folder.lower())
            for ns, path in mounts.items()
        ):
            return {}
        mounts[prefix] = folder
    peers: dict[str, set[Location]] = {}
    anchors: dict[str, list[str]] = {}
    ambiguous: set[str] = set()
    roles = {
        "client": "Clients",
        "service": "Services",
        "request": "Http/Requests",
        "controller": "Http/Controllers",
        "test": "Feature",
    }
    for symbol in idx.symbols:
        if symbol.kind != "class" or symbol.path not in parsed or symbol.start <= 0:
            continue
        role = parsed[symbol.path]
        if role not in roles:
            role = next((r for r in roles if symbol.name.endswith(r.title())), "other")
        mount = next((ns for ns in mounts if symbol.name.startswith(ns)), None)
        if not mount or not re.fullmatch(r"(?:[A-Za-z_]\w*\\)+[A-Za-z_]\w*", symbol.name, re.ASCII):
            ambiguous.add(role)
            continue
        relative = mounts[mount] + symbol.name[len(mount) :].replace("\\", "/") + ".php"
        if symbol.path != root + relative:
            ambiguous.add(role)
            continue
        ref = f"{symbol.path}:{symbol.start} ({symbol.name})"
        anchors.setdefault(mount, []).append(ref)
        if role in roles and (role == "test") == (mount in dev):
            peers.setdefault(role, set()).add(
                Location(
                    str(PurePosixPath(relative).parent),
                    symbol.name.rpartition("\\")[0],
                    f"Observed {role} location at {ref}.",
                    mounts[mount],
                    mount,
                )
            )
    choices = {}
    production = [n for n in anchors if n in main]
    if not production:
        return {}
    for role, suffix in roles.items():
        if role in ambiguous:
            continue
        candidates = peers.get(role, set())
        if role == "test" and prefer_features:
            # Base harnesses and unit tests are not competing HTTP feature-test locations.
            features = {p for p in candidates if "Feature" in p.directory.split("/")}
            if features:
                candidates = features
        if candidates:
            if len({(p.directory, p.namespace) for p in candidates}) == 1:
                choices[role] = min(candidates, key=lambda p: p.basis)
            continue
        if not laravel:
            continue
        # Without any peer a conventional subdirectory is only a suggestion.
        roots = list(dev) if role == "test" else production
        if len(roots) == 1:
            ns = roots[0]
            folder = mounts[ns]
            note = f"Inferred directory. {composer} maps {ns} to {folder}."
        elif (
            role == "test"
            and not dev
            and not any(p.lower().startswith(root.lower() + "tests/") for p in all_paths)
            and not any(p.lower().startswith("tests/") for p in mounts.values())
        ):
            folder, ns = "tests/", "Tests\\"
            note = "Inferred directory and namespace. No verified Composer test mapping."
        else:
            continue
        choices[role] = Location(folder + suffix, ns + suffix.replace("/", "\\"), note, folder, ns)
    return choices


def complete(cap: CapabilityMap) -> bool:
    cov = cap.coverage
    return bool(
        cov.analyzed_php_files
        and not (
            cov.truncated
            or cov.unresolved_dynamic_constructs
            or cov.syntax_error_files
            or cov.version_mismatch_files
            or any(b.exhausted for b in cov.provider_budgets)
            or (
                cap.repository_index
                and any(
                    not re.match(r"^\d+ method sites lack a local target or are dynamic\.", w)
                    for w in cap.repository_index.warnings
                )
            )
        )
    )
