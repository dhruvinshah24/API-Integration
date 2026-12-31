"""PostgreSQL integration tests for Milestone 3.1 PHP repository ZIP ingestion."""

from __future__ import annotations

import io
import os
import stat
import uuid
import zipfile
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AuditEvent,
    IntegrationCase,
    RepositorySource,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.services.repository.github import GitHubSnapshot
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _make_php_zip(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content, ext_attr in entries:
            info = zipfile.ZipInfo(fname)
            info.create_system = 3
            info.external_attr = ext_attr
            zf.writestr(info, content)
    return buf.getvalue()


def _reg() -> int:
    return (stat.S_IFREG | 0o644) << 16


@pytest.fixture(scope="module")
def migrated_m31_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is upgraded to Milestone 3.1 revision."""
    settings = get_settings()
    migration_url = settings.test_migration_database_url
    assert "iap_test_db" in migration_url
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    command.upgrade(cfg, "head")
    try:
        yield settings.test_database_url
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture()
def m31_engines(migrated_m31_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime engine (`iap_app`) and cleanup engine on iap_test_db."""
    app_engine = create_db_engine(migrated_m31_db_url, pool_size=8, max_overflow=8)
    migrator_engine = create_db_engine(get_settings().test_migration_database_url)
    try:
        yield app_engine, migrator_engine
    finally:
        app_engine.dispose()
        migrator_engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, capability_maps, repository_sources, "
                    "service_specifications, documentation_sections, documentation_sources, "
                    "idempotency_keys, jobs, integration_cases, workspace_members, workspaces, "
                    "users CASCADE"
                )
            )


@pytest.fixture()
def m31_world(
    m31_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed users, workspaces, case, FastAPI TestClient, and storage root."""
    app_engine, _ = m31_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "repo_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_repo_upload_bytes=100_000,
        max_repo_single_file_bytes=20_000,
        max_repo_total_uncompressed_bytes=40_000,
    )

    with session_factory() as session:
        dev = User(
            email="m31-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Repo Dev",
        )
        viewer = User(
            email="m31-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Repo Viewer",
        )
        outsider = User(
            email="m31-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Repo Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_alpha = Workspace(name="Repo Alpha", slug="repo-alpha", owner_id=dev.id)
        ws_beta = Workspace(name="Repo Beta", slug="repo-beta", owner_id=outsider.id)
        session.add_all([ws_alpha, ws_beta])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
            ]
        )
        case = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=dev.id,
            title="PHP Target App Case",
            goal="Ingest target PHP repository independently from docs.",
        )
        session.add(case)
        session.commit()

        dev_token, _ = create_access_token(user_id=dev.id, email=dev.email, settings=test_settings)
        viewer_token, _ = create_access_token(
            user_id=viewer.id, email=viewer.email, settings=test_settings
        )
        outsider_token, _ = create_access_token(
            user_id=outsider.id, email=outsider.email, settings=test_settings
        )

        app = create_app(test_settings)

        def _override_get_db() -> Generator[Session, None, None]:
            with session_factory() as db_sess:
                yield db_sess

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_settings] = lambda: test_settings

        return {
            "client": TestClient(app),
            "settings": test_settings,
            "session_factory": session_factory,
            "storage_dir": storage_dir,
            "workspace_id": str(ws_alpha.id),
            "case_id": str(case.id),
            "dev_headers": {
                "Authorization": f"Bearer {dev_token}",
                "X-Workspace-Id": str(ws_alpha.id),
            },
            "viewer_headers": {
                "Authorization": f"Bearer {viewer_token}",
                "X-Workspace-Id": str(ws_alpha.id),
            },
            "outsider_headers": {
                "Authorization": f"Bearer {outsider_token}",
                "X-Workspace-Id": str(ws_beta.id),
            },
        }


def test_repo_zip_upload_dedup_rbac_exclusions_and_malicious_rejections(
    m31_world: dict[str, object],
) -> None:
    client = m31_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(m31_world["case_id"])
    ws_id = str(m31_world["workspace_id"])
    storage_dir = m31_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = m31_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    dev_headers = m31_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = m31_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = m31_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    valid_zip = _make_php_zip(
        [
            ("composer.json", b'{"name": "acme/php-store", "require": {"php": "^8.2"}}', _reg()),
            ("public/index.php", b"<?php require __DIR__ . '/../src/Router.php';\n", _reg()),
            ("src/Router.php", b"<?php class Router {}\n", _reg()),
            (".env", b"STRIPE_SECRET=sk_live_MUST_NOT_LEAK_999\n", _reg()),
            ("keys/app.key", b"PRIVATE_KEY_SECRET_888", _reg()),
            ("vendor/monolog/Logger.php", b"<?php // vendor\n", _reg()),
        ]
    )

    # 1. RBAC & workspace isolation guards
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=viewer_headers,
            files={"file": ("store.zip", valid_zip, "application/zip")},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=outsider_headers,
            files={"file": ("store.zip", valid_zip, "application/zip")},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/integrations/{case_id}/repository",
            headers=outsider_headers,
        ).status_code
        == 404
    )

    # 2. Malicious ZIPs rejected cleanly at HTTP boundary (`422`)
    traversal_zip = _make_php_zip([("..\\..\\etc\\evil.php", b"<?php echo 1;", _reg())])
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=dev_headers,
            files={"file": ("evil.zip", traversal_zip, "application/zip")},
        ).status_code
        == 422
    )
    symlink_zip = _make_php_zip([("link.php", b"/etc/passwd", (stat.S_IFLNK | 0o777) << 16)])
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=dev_headers,
            files={"file": ("symlink.zip", symlink_zip, "application/zip")},
        ).status_code
        == 422
    )
    bomb_zip = _make_php_zip([("bomb.php", b"<?php // " + b"X" * 30_000, _reg())])
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=dev_headers,
            files={"file": ("bomb.zip", bomb_zip, "application/zip")},
        ).status_code
        == 422
    )

    # 3. Valid upload works independently on `intake` case (NO `spec_ready` required!)
    up1 = client.post(
        f"/api/v1/integrations/{case_id}/repository",
        headers=dev_headers,
        files={"file": ("../../evil/acme-php.zip", valid_zip, "application/zip")},
    )
    assert up1.status_code == 201
    assert up1.headers["X-Repository-Deduplicated"] == "false"
    body1 = up1.json()
    assert body1["original_filename"] == "acme-php.zip"
    assert body1["origin_kind"] == "zip_upload"
    assert body1["analysis_status"] == "uploaded"
    assert body1["file_count"] == 3
    assert body1["excluded_files_count"] == 3
    assert "storage_rel_path" not in body1
    digest = body1["archive_sha256"]
    assert (storage_dir / "workspaces" / ws_id / "repos" / f"{digest}.zip").is_file()

    # 4. Duplicate upload deduplicates cleanly by SHA-256
    up2 = client.post(
        f"/api/v1/integrations/{case_id}/repository",
        headers=dev_headers,
        files={"file": ("acme-copy.zip", valid_zip, "application/zip")},
    )
    assert up2.status_code == 201
    assert up2.headers["X-Repository-Deduplicated"] == "true"
    assert up2.json()["id"] == body1["id"]

    # 5. Viewer can inspect repository list & integration case `active_commit_sha`
    list_resp = client.get(f"/api/v1/integrations/{case_id}/repository", headers=viewer_headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1
    case_data = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_headers).json()
    assert case_data["status"] == "intake"
    assert case_data["active_commit_sha"] == digest

    # Excluded secrets NEVER leak into responses or DB rows
    assert "sk_live_MUST_NOT_LEAK_999" not in list_resp.text
    assert "PRIVATE_KEY_SECRET_888" not in list_resp.text

    # 6. Audit events persisted via `iap_app` role
    with session_factory() as session:
        cid = uuid.UUID(case_id)
        repo_rows = list(
            session.execute(
                select(RepositorySource).where(RepositorySource.case_id == cid)
            ).scalars()
        )
        assert len(repo_rows) == 1
        events = {
            ev.event_type
            for ev in session.execute(select(AuditEvent).where(AuditEvent.case_id == cid)).scalars()
        }
        assert {"repo.uploaded", "repo.upload_deduplicated"}.issubset(events)


def test_github_and_zip_share_snapshot_and_analysis(
    m31_world: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = m31_world["client"]
    settings = m31_world["settings"]
    session_factory = m31_world["session_factory"]
    headers = m31_world["dev_headers"]
    assert isinstance(client, TestClient)
    assert isinstance(settings, Settings)
    assert isinstance(session_factory, sessionmaker)
    assert isinstance(headers, dict)
    case_id = m31_world["case_id"]
    api = f"/api/v1/integrations/{case_id}"
    sha = "b" * 40
    archive = _make_php_zip(
        [
            (f"payments-{sha}/composer.json", b'{"require": {"php": "^8.2"}}', _reg()),
            (
                f"payments-{sha}/src/Payments.php",
                b"<?php function payments() { return []; }",
                _reg(),
            ),
            (f"payments-{sha}/.env", b"SECRET=do-not-expose", _reg()),
        ]
    )
    url = "https://github.com/example/payments"
    requests: list[str] = []

    def fetch(link: str, max_bytes: int) -> GitHubSnapshot:
        requests.append(link)
        assert max_bytes >= len(archive)
        return GitHubSnapshot(
            archive,
            {
                "provider": "github",
                "repository": "example/payments",
                "reference": "HEAD",
                "url": link,
                "commit": sha,
                "retrieved_at": "2026-12-10T00:00:00+00:00",
            },
        )

    monkeypatch.setattr("app.services.repository.service.fetch_github_snapshot", fetch)
    for role, status in (("viewer_headers", 403), ("outsider_headers", 404)):
        role_headers = m31_world[role]
        assert isinstance(role_headers, dict)
        assert (
            client.post(
                f"{api}/repository/link", headers=role_headers, json={"url": url}
            ).status_code
            == status
        )
    assert requests == []

    uploaded = client.post(
        f"{api}/repository",
        headers=headers,
        files={
            "file": ("payments.zip", archive, "application/zip"),
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    link = client.post(f"{api}/repository/link", headers=headers, json={"url": url})
    assert link.status_code == 201, link.text
    assert link.headers["X-Repository-Deduplicated"] == "true"
    snapshot = link.json()
    assert snapshot["id"] == uploaded.json()["id"]
    assert snapshot["retrieval_metadata"]["commit"] == sha
    assert [f["relative_path"] for f in snapshot["files_manifest_json"]] == [
        "composer.json",
        "src/Payments.php",
    ]

    second_case = client.post(
        "/api/v1/integrations",
        headers=headers,
        json={
            "title": "Link-first regression",
            "goal": "Analyse a GitHub snapshot",
        },
    )
    assert second_case.status_code == 201, second_case.text
    second = f"/api/v1/integrations/{second_case.json()['id']}"
    linked_first = client.post(f"{second}/repository/link", headers=headers, json={"url": url})
    assert linked_first.status_code == 201, linked_first.text
    assert linked_first.json()["origin_kind"] == "github"
    assert linked_first.json()["archive_sha256"] == snapshot["archive_sha256"]
    assert linked_first.json()["files_manifest_json"] == snapshot["files_manifest_json"]

    worker = ExecutionWorker(
        settings=settings, session_factory=session_factory, worker_id="repo-parity"
    )
    for prefix, source_id in ((api, snapshot["id"]), (second, linked_first.json()["id"])):
        job = client.post(
            f"{prefix}/analyse-repo", headers={**headers, "Idempotency-Key": "analyse"}
        )
        assert job.status_code == 202, job.text
        assert job.json()["payload_json"]["repository_source_id"] == source_id
        assert worker.run_once()["succeeded"] == 1
        result = client.get(f"{prefix}/capability-map", headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["snapshot_hash"] == snapshot["archive_sha256"]
        assert result.json()["map_json"]["coverage"]["analyzed_php_files"] == 1
        assert "No PHP version constraint declared" not in result.text


@pytest.mark.parametrize("origin_kind", ["zip_upload", "github"])
def test_downgrade_refuses_to_discard_repository_retrieval_metadata(
    m31_world: dict[str, object], m31_engines: tuple[Engine, Engine], origin_kind: str
) -> None:
    client = m31_world["client"]
    headers = m31_world["dev_headers"]
    assert isinstance(client, TestClient)
    assert isinstance(headers, dict)
    archive = _make_php_zip([("index.php", b"<?php return 1;", _reg())])
    response = client.post(
        f"/api/v1/integrations/{m31_world['case_id']}/repository",
        headers=headers,
        files={"file": ("downgrade-test.zip", archive, "application/zip")},
    )
    assert response.status_code == 201, response.text
    row_id = uuid.UUID(response.json()["id"])
    _, migrator = m31_engines
    metadata = {"provider": "github"}
    with migrator.begin() as conn:
        conn.execute(
            text("""
                UPDATE repository_sources
                SET origin_kind = :origin, retrieval_metadata = '{"provider":"github"}'::jsonb
                WHERE id = :id
            """),
            {"origin": origin_kind, "id": row_id},
        )

    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    with migrator.connect() as conn:
        version_before = conn.scalar(text("SELECT version_num FROM alembic_version"))
    assert version_before is not None
    with pytest.raises(DBAPIError, match="repository_sources contains retrieval metadata"):
        command.downgrade(cfg, "g2c4e6a81b3d")

    with migrator.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == version_before
        saved = conn.execute(
            text("SELECT origin_kind, retrieval_metadata FROM repository_sources WHERE id = :id"),
            {"id": row_id},
        ).one()
        assert saved == (origin_kind, metadata)
