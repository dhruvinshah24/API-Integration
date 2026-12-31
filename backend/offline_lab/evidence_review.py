"""Offline evidence supplements. Never attach extra files to an approved plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.analysis.helper_paths import trace, webhook_sites
from app.services.planning.framework_review import read_context
from app.services.repair.candidate import canonical, digest
from app.services.repair.generate import require
from offline_lab.engineering import clean, generate, load, save


def supplement(
    base: Path,
    source: Path,
    dest: Path,
    pin: str,
    *,
    expanded: tuple[Path, dict[str, str], str] | None = None,
) -> dict[str, Any]:
    b = load(base, source)
    require(pin == b.binding() and not dest.exists(), "Stale or existing review")
    manifest = b.manifest
    directory = source / "snapshot"
    if expanded:
        directory, manifest, fingerprint = expanded
        require(
            digest(canonical(manifest)) == fingerprint
            and all(manifest.get(k) == h for k, h in b.manifest.items() if k.endswith(".php")),
            "Unbound expanded context",
        )
    data = read_context(directory, manifest)
    operations = [ep.method.upper() + " " + ep.path for ep in b.spec.endpoints]
    links = trace(data, manifest, operations)
    hooks = webhook_sites(data)
    parent = generate(base, source, dest / "parent", pin)
    require(
        parent["binding"] == pin and not parent["approved"] and not parent["executable"],
        "Unexpected parent",
    )
    doc = dict(
        version="offline-1.32",
        parent=parent["digest"],
        source=digest(canonical(manifest)),
        binding=pin,
        scope="expanded" if expanded else "parent",
        links=links,
        webhook_sites=hooks,
        requirements=parent["requirements"],
        steps=parent["steps"],
        approved=False,
        executable=False,
    )
    doc["digest"] = digest(canonical(doc))
    lines = [
        "## Additional source evidence",
        "These candidate paths supplement the parent analysis. They confer no file scope.",
    ]
    for item in links:
        operation = item["operation"]
        ids = [r["id"] for r in parent["requirements"] if r["contract"] == operation]
        require(len(ids) == 1, "Ambiguous operation")
        lines.extend(
            [
                "### " + clean(operation) + " · " + ids[0],
                item["condition"],
                *["- " + clean(site) for site in item["chain"]],
            ]
        )
    if not links:
        lines.append("No new helper path met the evidence threshold. Preserve earlier findings.")
    for h in hooks:
        lines.extend(
            [
                "### Webhook identity review",
                clean(h["site"]),
                clean(
                    h["field"]
                    + " reaches "
                    + h["model"]
                    + "::"
                    + h["access"]
                    + " as a local key. Check repository identity and the binding before mutation. "
                    "Test reordered delivery, collisions, and a divergent local primary key."
                ),
            ]
        )
    save(dest / "review.json", doc)
    for name in ("Gap-Analysis.md", "Implementation-Plan.md"):
        original = (dest / "parent" / name).read_text(encoding="utf8")
        report = (
            original.replace("V1.30", "V1.32")
            .replace("## Contract scope", "\n\n".join(lines) + "\n\n## Contract scope")
            .replace("Review digest · ", "Parent review digest · ")
        )
        with (dest / name).open("x", encoding="utf8") as f:
            f.write(report + "\nSupplement digest · " + str(doc["digest"]) + "\n")
    return doc
