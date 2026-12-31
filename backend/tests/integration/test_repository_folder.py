"""Local folder transport and Northstar equivalence through the canonical worker."""

import hashlib
import io
import os
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from alembic.config import Config
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.worker.runner import ExecutionWorker
from tests.integration.test_phase4_1_gap_analysis_integration import p41_world as p41_world
from tests.integration.test_repository_ingestion import _BACKEND_DIR
from tests.integration.test_repository_ingestion import m31_engines as m31_engines
from tests.integration.test_repository_ingestion import m31_world as m31_world
from tests.integration.test_repository_ingestion import migrated_m31_db_url as migrated_m31_db_url

pytestmark = pytest.mark.integration


def _parts(rows: list[tuple[str, bytes]]) -> list[tuple[str, tuple[str, bytes]]]:
    return [(f"path.{quote(path, safe='')}", ("file", data)) for path, data in rows]


def test_folder_upload_limits_security_and_cleanup(m31_world: dict[str, Any]) -> None:
    world = m31_world
    client, dev = world["client"], world["dev_headers"]
    url = f"/api/v1/integrations/{world['case_id']}/repository/folder"
    settings = world["settings"]
    settings.max_repo_archive_entries = 5
    source = b"<?php function demo(): int { return 1; }"
    rows = [
        ("laravel-app/routes/api.php", source),
        ("laravel-app/config/northstar.json", b"{}"),
        ("laravel-app/.env", b"PRIVATE_FIXTURE_VALUE"),
        ("laravel-app/README.md", b"Notes"),
    ]
    for headers, status in (
        ({}, 401),
        (world["viewer_headers"], 403),
        (world["outsider_headers"], 404),
    ):
        assert client.post(url, headers=headers, files=_parts(rows)).status_code == status
    limits = client.get(f"{url}/limits", headers=dev).json()
    assert limits["max_files"] == 5
    assert limits["max_file_bytes"] == 20_000
    assert limits["max_path_component_bytes"] == 255
    repo_root = world["storage_dir"] / "workspaces" / world["workspace_id"] / "repos"
    assert not repo_root.exists()
    header = {**dev, "Content-Type": "multipart/form-data; boundary=boundary"}
    assert client.post(url, headers=header, content=b"--boundary--\r\n").status_code == 422
    truncated = (
        b'--boundary\r\nContent-Disposition: form-data; name="path.laravel-app%2Fa.php";'
        b' filename="file"\r\n\r\n<?php '
    )
    assert client.post(url, headers=header, content=truncated).status_code == 422
    for path in (
        "/absolute.php",
        "C:/a.php",
        "C:\\app\\a.php",
        "\\\\host\\share\\a.php",
        "laravel-app/../a.php",
        "laravel-app/a\x00.php",
        "laravel-app/NUL.php",
        "laravel-app/stuff:stream.php",
        "laravel-app/b.php/.",
        "other/a.php",
    ):
        response = client.post(url, headers=dev, files=_parts([rows[0], (path, source)]))
        assert response.status_code == 422, (path, response.text)
    for paths in (
        ["a.php", "a.php"],
        ["a.php", "A.php"],
        ["a/php.php", "A/test.php"],
        ["a/php.php", "A"],
        ["a", "A/php.php"],
        ["caf\u00e9/a.php", "cafe\u0301/b.php"],
    ):
        response = client.post(
            url, headers=dev, files=_parts([(f"laravel-app/{path}", source) for path in paths])
        )
        assert response.status_code == 422, (paths, response.text)
    invalid_selections = [
        [(f"laravel-app/{index}.php", source) for index in range(6)],
        [rows[0], ("laravel-app/vendor/private.dat", b"x" * 20_001)],
        [(f"laravel-app/{index}.php", b"x" * 15_000) for index in range(3)],
        [("laravel-app/archive.png", b"fixture")],
    ]
    for selection in invalid_selections:
        assert client.post(url, headers=dev, files=_parts(selection)).status_code == 422
    assert client.get(url.removesuffix("/folder"), headers=dev).json()["total"] == 0
    assert not list(repo_root.glob("*.zip"))
    assert not list((repo_root / ".folder-staging").iterdir())

    response = client.post(url, headers=dev, files=_parts(rows))
    assert response.status_code == 201, response.text
    repo = response.json()
    assert repo["origin_kind"] == "folder_upload"
    assert repo["retrieval_metadata"] == {"provider": "local_folder", "folder_name": "laravel-app"}
    assert repo["file_count"] == 2 and repo["excluded_files_count"] == 2
    assert repo["files_manifest_json"][1] == {
        "relative_path": "routes/api.php",
        "byte_size": len(source),
        "sha256": hashlib.sha256(source).hexdigest(),
    }
    duplicate = client.post(url, headers=dev, files=_parts(list(reversed(rows))))
    assert duplicate.status_code == 201 and duplicate.json()["id"] == repo["id"]
    assert duplicate.headers["X-Repository-Deduplicated"] == "true"
    archive = repo_root / f"{repo['archive_sha256']}.zip"
    with zipfile.ZipFile(archive) as snapshot:
        assert snapshot.read("routes/api.php") == source
        assert snapshot.read(".env") == b""
    assert not list((repo_root / ".folder-staging").iterdir())

    # The downgrade must leave persisted folder provenance intact.
    assert "iap_test_db" in os.environ["ALEMBIC_DATABASE_URL"]
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    with pytest.raises(
        DBAPIError, match="Cannot downgrade while folder repository snapshots exist"
    ):
        command.downgrade(cfg, "ec47aef73b97")
    assert client.get(url.removesuffix("/folder"), headers=dev).json()["total"] == 1


def test_folder_rejects_long_components_before_saving(m31_world: dict[str, Any]) -> None:
    world = m31_world
    client, headers = world["client"], world["dev_headers"]
    base = f"/api/v1/integrations/{world['case_id']}/repository"
    repo_root = world["storage_dir"] / "workspaces" / world["workspace_id"] / "repos"
    php = b"<?php function demo(): int { return 1; }"
    for path in (
        f"app/{'x' * 252}.php",
        f"app/{'é' * 126}.php",
        f"app/{'é' * 128}/nested.php",
        f"{'x' * 256}/index.php",
    ):
        response = client.post(f"{base}/folder", headers=headers, files=_parts([(path, php)]))
        assert response.status_code == 422, response.text
        assert "255 UTF-8 bytes" in response.json()["detail"]
    assert client.get(base, headers=headers).json()["total"] == 0
    assert not list(repo_root.glob("*.zip"))
    assert not list((repo_root / ".folder-staging").iterdir())

    paths = [f"{'x' * 251}.php", f"nested/{'é' * 125}a.php"]
    response = client.post(
        f"{base}/folder", headers=headers, files=_parts([(f"app/{path}", php) for path in paths])
    )
    assert response.status_code == 201, response.text
    assert {file["relative_path"] for file in response.json()["files_manifest_json"]} == set(paths)


def _remove_capability_provenance(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _remove_capability_provenance(item)
            for key, item in value.items()
            if key not in {"repo_source_id", "snapshot_hash", "commit_sha", "call_site_id"}
        }
    if isinstance(value, list):
        return [_remove_capability_provenance(item) for item in value]
    return value


def test_northstar_folder_and_zip_analysis_equivalence(p41_world: dict[str, Any]) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "northstar"
    external = os.environ.get("NORTHSTAR_LARAVEL_DEMO")
    if external:
        root = Path(external) / "laravel-app"
        entries = [
            (path.relative_to(root).as_posix(), path.read_bytes())
            for path in sorted(root.rglob("*"))
            if path.is_file()
        ]
        docs = (Path(external) / "openapi" / "northstar-inventory-api.yaml").read_bytes()
    else:
        with zipfile.ZipFile(fixtures / "northstar-inventory-php-app.zip") as fixture:
            entries = [
                (entry.filename.removeprefix("northstar-inventory-php-app/"), fixture.read(entry))
                for entry in fixture.infolist()
                if not entry.is_dir()
            ]
        docs = (fixtures / "northstar-inventory-api.yaml").read_bytes()
    assert entries and any(name == "composer.json" for name, _ in entries)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        for directory in sorted(
            {str(Path(name).parent).replace("\\", "/") for name, _ in entries} - {"."}
        ):
            zip_file.mkdir(directory)
        for name, data in entries:
            zip_file.writestr(name, data)

    world = p41_world
    client, headers = world["client"], world["dev_headers"]
    worker = ExecutionWorker(settings=world["settings"], session_factory=world["session_factory"])
    results = []
    for source in ("zip", "folder"):
        created = client.post(
            "/api/v1/integrations",
            headers=headers,
            json={
                "title": f"Northstar {source}",
                "goal": "Compare static analysis of the same Laravel project.",
            },
        )
        assert created.status_code == 201, created.text
        prefix = f"/api/v1/integrations/{created.json()['id']}"
        response = client.post(
            f"{prefix}/documentation",
            headers={**headers, "Idempotency-Key": "spec"},
            files={"file": ("northstar.yaml", docs, "application/yaml")},
        )
        assert response.status_code == 201, response.text
        upload = client.post(
            f"{prefix}/repository" + ("/folder" if source == "folder" else ""),
            headers=headers,
            files=(
                _parts([(f"laravel-app/{name}", data) for name, data in entries])
                if source == "folder"
                else {"file": ("project.zip", archive.getvalue())}
            ),
        )
        assert upload.status_code == 201, upload.text
        for action in ("analyse-docs", "analyse-repo", "gap-analysis"):
            response = client.post(
                f"{prefix}/{action}", headers={**headers, "Idempotency-Key": action}
            )
            assert response.status_code == 202, response.text
            assert worker.run_once()["succeeded"] == 1, action
        cap = client.get(f"{prefix}/capability-map", headers=headers).json()["map_json"]
        gap = client.get(f"{prefix}/gaps", headers=headers).json()
        results.append((upload.json(), cap, gap))

    (zip_repo, zip_cap, zip_gap), (folder_repo, folder_cap, folder_gap) = results
    assert folder_repo["files_manifest_json"] == zip_repo["files_manifest_json"]
    assert folder_repo["excluded_files_json"] == zip_repo["excluded_files_json"]
    zip_calls = {call["call_site_id"] for call in zip_cap["external_http_clients"]}
    folder_calls = {call["call_site_id"] for call in folder_cap["external_http_clients"]}
    assert zip_calls and folder_calls and None not in zip_calls | folder_calls
    if folder_cap["snapshot_hash"] == zip_cap["snapshot_hash"]:
        assert folder_calls == zip_calls
    else:
        assert zip_calls.isdisjoint(folder_calls)
    assert _remove_capability_provenance(folder_cap) == _remove_capability_provenance(zip_cap)
    assert folder_gap["summary"] == zip_gap["summary"]
    assert {
        item["service_spec_fact"]["fact_key"]: item["status"]
        for item in folder_gap["matrix_json"]["items"]
    } == {
        item["service_spec_fact"]["fact_key"]: item["status"]
        for item in zip_gap["matrix_json"]["items"]
    }
    framework = folder_cap["framework_detection"]
    assert framework["primary_framework"] == "laravel"
    assert framework["php_version_constraint"] == ("^8.3" if external else "^8.2")
    assert any(
        entry["relative_path"].endswith("composer.json")
        for entry in folder_repo["files_manifest_json"]
    )
    assert folder_cap["routes"] and folder_cap["controllers"]
    outbound = next(
        call for call in folder_cap["external_http_clients"] if call["http_method"] == "POST"
    )
    assert outbound["client_library"] == "laravel_http" and outbound["bearer_token"]
    assert {"sku", "name", "quantity"} <= set(outbound["payload_fields"])
    assert any(
        config["config_key"] == "services.northstar.url"
        and config["source_file"].endswith("config/services.php")
        for config in folder_cap["config_references"]
    )
    print(
        "Northstar folder and ZIP:", folder_repo["file_count"], "safe files,", folder_gap["summary"]
    )
