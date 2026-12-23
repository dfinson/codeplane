"""Integration tests for artifact endpoints.

- GET /api/jobs/{job_id}/artifacts  (list)
- GET /api/artifacts/{artifact_id}  (download)
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from backend.api._inline_media import FRAME_OPT_IN_HEADER
from backend.models.db import ArtifactRow

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.tests.integration.conftest import SeedJobFn


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _insert_artifact(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    artifact_id: str = "art-1",
    job_id: str,
    name: str = "output.txt",
    artifact_type: str = "document",
    mime_type: str = "text/plain",
    size_bytes: int = 100,
    disk_path: str = "/tmp/test-artifacts/output.txt",
    phase: str = "finalization",
) -> ArtifactRow:
    row = ArtifactRow(
        id=artifact_id,
        job_id=job_id,
        name=name,
        type=artifact_type,
        mime_type=mime_type,
        size_bytes=size_bytes,
        disk_path=disk_path,
        phase=phase,
        created_at=datetime.now(UTC),
    )
    async with session_factory() as session:
        session.add(row)
        await session.commit()
    return row


# ---------------------------------------------------------------------------
# List artifacts
# ---------------------------------------------------------------------------


class TestListArtifacts:
    """GET /api/jobs/{job_id}/artifacts"""

    @pytest.mark.asyncio
    async def test_empty_list_for_job_with_no_artifacts(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
    ) -> None:
        job_id = await seed_job()
        resp = await client.get(f"/api/jobs/{job_id}/artifacts")
        assert resp.status_code == 200
        body = resp.json()
        assert body["items"] == []
        assert body["collectionStatus"] == "pending"
        assert body["collectionError"] is None

    @pytest.mark.asyncio
    async def test_returns_artifacts_for_job(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        job_id = await seed_job()
        await _insert_artifact(session_factory, artifact_id="art-1", job_id=job_id, name="a.txt")
        await _insert_artifact(session_factory, artifact_id="art-2", job_id=job_id, name="b.txt")

        resp = await client.get(f"/api/jobs/{job_id}/artifacts")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 2
        names = {i["name"] for i in items}
        assert names == {"a.txt", "b.txt"}

    @pytest.mark.asyncio
    async def test_response_structure(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """ArtifactListResponse items have expected camelCase fields."""
        job_id = await seed_job()
        await _insert_artifact(
            session_factory,
            job_id=job_id,
            artifact_type="document",
            phase="finalization",
        )

        resp = await client.get(f"/api/jobs/{job_id}/artifacts")
        item = resp.json()["items"][0]
        assert "id" in item
        assert "jobId" in item
        assert "name" in item
        assert "type" in item
        assert "mimeType" in item
        assert "sizeBytes" in item
        assert "phase" in item
        assert "createdAt" in item
        assert resp.json()["collectionStatus"] == "pending"

    @pytest.mark.asyncio
    async def test_does_not_leak_artifacts_from_other_jobs(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        job_a = await seed_job(job_id="job-a")
        job_b = await seed_job(job_id="job-b")
        await _insert_artifact(session_factory, artifact_id="art-a", job_id=job_a)
        await _insert_artifact(session_factory, artifact_id="art-b", job_id=job_b)

        resp = await client.get(f"/api/jobs/{job_a}/artifacts")
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == "art-a"

    @pytest.mark.asyncio
    async def test_nonexistent_job_returns_empty_list(
        self,
        client: AsyncClient,
    ) -> None:
        """Non-existent job_id returns empty items — no 404."""
        resp = await client.get("/api/jobs/no-such-job/artifacts")
        assert resp.status_code == 200
        assert resp.json()["items"] == []
        assert resp.json()["collectionStatus"] == "completed"


# ---------------------------------------------------------------------------
# Download artifact
# ---------------------------------------------------------------------------


class TestDownloadArtifact:
    """GET /api/artifacts/{artifact_id}"""

    @pytest.mark.asyncio
    async def test_nonexistent_artifact_returns_404(self, client: AsyncClient) -> None:
        resp = await client.get("/api/artifacts/does-not-exist")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_file_missing_from_disk_returns_404(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Artifact exists in DB but the file has been deleted from disk."""
        with tempfile.TemporaryDirectory() as artifacts_base:
            monkeypatch.setattr(
                "backend.services.artifacts.artifact_service.get_artifacts_base",
                lambda: Path(artifacts_base),
            )
            job_id = await seed_job()
            missing_path = str(Path(artifacts_base) / "missing.txt")
            await _insert_artifact(
                session_factory,
                job_id=job_id,
                disk_path=missing_path,
            )

            resp = await client.get("/api/artifacts/art-1")
            assert resp.status_code == 404
            assert "missing from disk" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_path_outside_allowed_directory_returns_403(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Artifact whose disk_path is outside the configured root is rejected."""
        with tempfile.TemporaryDirectory() as artifacts_base:
            monkeypatch.setattr(
                "backend.services.artifacts.artifact_service.get_artifacts_base",
                lambda: Path(artifacts_base),
            )
            job_id = await seed_job()
            await _insert_artifact(
                session_factory,
                job_id=job_id,
                disk_path="/etc/passwd",
            )

            resp = await client.get("/api/artifacts/art-1")
            assert resp.status_code == 403
            assert "outside allowed directory" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_valid_download(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Downloading a valid artifact returns 200 with correct content."""
        with tempfile.TemporaryDirectory() as artifacts_base:
            monkeypatch.setattr(
                "backend.services.artifacts.artifact_service.get_artifacts_base",
                lambda: Path(artifacts_base),
            )
            job_id = await seed_job()
            file_path = Path(artifacts_base) / "output.txt"
            file_path.write_text("hello artifact")

            await _insert_artifact(
                session_factory,
                job_id=job_id,
                disk_path=str(file_path),
                mime_type="text/plain",
                name="output.txt",
            )

            resp = await client.get("/api/artifacts/art-1")
            assert resp.status_code == 200
            assert "text/plain" in resp.headers["content-type"]
            assert resp.text == "hello artifact"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "mime", "framable"),
        [
            ("doc.pdf", "application/pdf", "sameorigin"),
            ("shot.png", "image/png", "sameorigin"),
            ("spec.html", "text/html", "sandboxed-html"),
            ("x.svg", "image/svg+xml", None),
        ],
    )
    async def test_inline_download_frames_safe_media_and_sandboxes_html(
        self,
        name: str,
        mime: str,
        framable: str | None,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        with tempfile.TemporaryDirectory() as artifacts_base:
            monkeypatch.setattr(
                "backend.services.artifacts.artifact_service.get_artifacts_base",
                lambda: Path(artifacts_base),
            )
            job_id = await seed_job()
            file_path = Path(artifacts_base) / name
            file_path.write_bytes(b"bytes")
            await _insert_artifact(session_factory, job_id=job_id, disk_path=str(file_path), mime_type=mime, name=name)

            inline = await client.get("/api/artifacts/art-1?inline=true")
            plain = await client.get("/api/artifacts/art-1")

        assert inline.status_code == plain.status_code == 200
        assert plain.headers["content-disposition"].startswith("attachment")
        assert FRAME_OPT_IN_HEADER not in plain.headers
        if framable:
            assert inline.headers["content-disposition"].startswith("inline")
            assert inline.headers[FRAME_OPT_IN_HEADER] == framable
        else:
            assert inline.headers["content-disposition"].startswith("attachment")
            assert FRAME_OPT_IN_HEADER not in inline.headers


@pytest.fixture
def download_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    import backend.config as config

    home = tmp_path / "home"
    active = tmp_path / "configured" / "artifacts"
    default = home / ".codeplane" / "artifacts"
    for root in (active, default):
        root.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("CODEPLANE_HOME", str(active.parent))
    monkeypatch.setattr(config, "_codeplane_dir", None)
    return {"active": active, "default": default}


class TestArtifactHomeDownloads:
    @pytest.mark.parametrize("location", ["active", "default"])
    async def test_persisted_downloads_preserve_bytes_and_metadata_without_migration(
        self, location, download_homes, client, seed_job, session_factory, monkeypatch
    ):
        import backend.config as config
        from backend.persistence.artifact_repo import ArtifactRepository

        if location == "default":
            monkeypatch.delenv("CODEPLANE_HOME")
            monkeypatch.setattr(config, "_codeplane_dir", None)
        root = download_homes[location]
        job_id = await seed_job(job_id="job-owner")
        path = root / job_id / "art-1-output.txt"
        path.parent.mkdir()
        path.write_bytes(b"persisted artifact \xc3\xa9")
        await _insert_artifact(session_factory, job_id=job_id, disk_path=str(path), size_bytes=path.stat().st_size)
        before = path.read_bytes()
        response = await client.get("/api/artifacts/art-1")
        assert response.status_code == 200
        assert response.content == before
        assert "text/plain" in response.headers["content-type"]
        assert "output.txt" in response.headers["content-disposition"]
        assert path.read_bytes() == before
        async with session_factory() as session:
            persisted = await ArtifactRepository(session).get("art-1")
        assert persisted is not None
        assert persisted.disk_path == str(path)
        assert persisted.size_bytes == len(before)

    async def test_missing_persisted_files_and_unknown_ids_remain_404(
        self, download_homes, client, seed_job, session_factory
    ):
        job_id = await seed_job(job_id="job-owner")
        path = download_homes["active"] / job_id / "art-1-missing.txt"
        await _insert_artifact(session_factory, job_id=job_id, disk_path=str(path))
        response = await client.get("/api/artifacts/art-1")
        assert response.status_code == 404
        assert response.json()["detail"] == "Artifact file missing from disk"
        assert (await client.get("/api/artifacts/unregistered")).status_code == 404

    @pytest.mark.parametrize("escape", ["arbitrary", "traversal", "symlink", "default_home"])
    async def test_persisted_record_does_not_authorize_unbounded_or_foreign_files(
        self, escape, download_homes, client, seed_job, session_factory, tmp_path
    ):
        job_id = await seed_job(job_id="job-owner")
        outside = tmp_path / "outside.txt"
        outside.write_text("must not be served", encoding="utf-8")
        active = download_homes["active"]
        if escape == "arbitrary":
            path = outside
        elif escape == "traversal":
            path = active / ".." / ".." / outside.name
        elif escape == "symlink":
            path = active / job_id / "art-1-output.txt"
            target_dir = tmp_path / "outside-dir"
            target_dir.mkdir()
            (target_dir / path.name).write_text("must not be served", encoding="utf-8")
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(path.parent), str(target_dir)], check=True, capture_output=True
                )
            else:
                path.parent.symlink_to(target_dir, target_is_directory=True)
        else:
            path = download_homes["default"] / job_id
            path.mkdir()
            path /= "art-1-output.txt"
            path.write_text("another artifact", encoding="utf-8")
        await _insert_artifact(session_factory, job_id=job_id, disk_path=str(path))
        response = await client.get("/api/artifacts/art-1")
        assert response.status_code == 403
        assert response.json()["detail"] == "Artifact path outside allowed directory"
        assert outside.read_text(encoding="utf-8") == "must not be served"
