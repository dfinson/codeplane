"""Final job diffs are stored in diff_snapshots and served after the worktree is gone."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from backend.models.api_schemas import DiffFileModel
from backend.models.db import DiffSnapshotRow, JobRow
from backend.models.schemas.base import DiffFileStatus
from backend.persistence.diff_snapshot_repo import DiffSnapshotRepository
from backend.services.artifacts.diff_service import DiffService
from backend.services.git.git_service import GitError

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.tests.integration.conftest import SeedJobFn

pytestmark = pytest.mark.asyncio

SIMPLE_DIFF = """\
diff --git a/hello.py b/hello.py
index abc1234..def5678 100644
--- a/hello.py
+++ b/hello.py
@@ -1,1 +1,2 @@
 import sys
+import os
"""


def _file(path: str) -> DiffFileModel:
    return DiffFileModel(path=path, status=DiffFileStatus.modified, additions=1, deletions=0, hunks=[])


def _diff_service(session_factory: async_sessionmaker[AsyncSession], git: AsyncMock) -> DiffService:
    git.is_merge_in_progress.return_value = False
    git.merge_base.return_value = "base"
    return DiffService(git_service=git, event_bus=AsyncMock(), session_factory=session_factory)


async def _snapshot_count(session_factory: async_sessionmaker[AsyncSession], job_id: str) -> int:
    async with session_factory() as session:
        stmt = select(func.count()).select_from(DiffSnapshotRow).where(DiffSnapshotRow.job_id == job_id)
        return int((await session.execute(stmt)).scalar_one())


async def test_save_replaces_previous_snapshot(
    session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
) -> None:
    job_id = await seed_job(state="review")
    async with session_factory() as session:
        repo = DiffSnapshotRepository(session)
        await repo.save(job_id, [_file("a.py")])
        await repo.save(job_id, [_file("b.py")])
        await session.commit()
        stored = await repo.get(job_id)
    assert stored is not None
    assert [f.path for f in stored] == ["b.py"]
    assert await _snapshot_count(session_factory, job_id) == 1


async def test_snapshot_requires_job_and_is_unique_per_job(
    session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
) -> None:
    async with session_factory() as session:
        session.add(DiffSnapshotRow(id="orphan", job_id="missing-job", snapshot_at=func.now(), diff_json="[]"))
        with pytest.raises(IntegrityError):
            await session.flush()

    job_id = await seed_job(state="review")
    async with session_factory() as session:
        session.add(DiffSnapshotRow(id="s1", job_id=job_id, snapshot_at=func.now(), diff_json="[]"))
        session.add(DiffSnapshotRow(id="s2", job_id=job_id, snapshot_at=func.now(), diff_json="[]"))
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_snapshot_deleted_with_job(
    session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
) -> None:
    job_id = await seed_job(state="review")
    async with session_factory() as session:
        await DiffSnapshotRepository(session).save(job_id, [_file("a.py")])
        await session.commit()
    async with session_factory() as session:
        await session.execute(delete(JobRow).where(JobRow.id == job_id))
        await session.commit()
    assert await _snapshot_count(session_factory, job_id) == 0


async def test_finalize_stores_computed_diff(
    session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
) -> None:
    job_id = await seed_job(state="running")
    git = AsyncMock()
    git.diff.return_value = SIMPLE_DIFF
    service = _diff_service(session_factory, git)

    await service.finalize(job_id, "/work", "main")

    stored = await service.recorded_diff(job_id)
    assert stored is not None
    assert [(f.path, f.additions) for f in stored] == [("hello.py", 1)]


async def test_finalize_without_worktree_keeps_recorded_diff(
    session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
) -> None:
    job_id = await seed_job(state="review")
    async with session_factory() as session:
        await DiffSnapshotRepository(session).save(job_id, [_file("kept.py")])
        await session.commit()
    git = AsyncMock()
    git.is_merge_in_progress.side_effect = GitError("fatal: not a git repository")
    service = _diff_service(session_factory, git)

    assert await service.finalize(job_id, "/gone", "main") == []

    stored = await service.recorded_diff(job_id)
    assert stored is not None
    assert [f.path for f in stored] == ["kept.py"]


async def test_diff_routes_serve_stored_snapshot(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seed_job: SeedJobFn,
) -> None:
    job_id = await seed_job(state="completed")
    async with session_factory() as session:
        await DiffSnapshotRepository(session).save(job_id, [_file("stored.py")])
        await session.commit()

    resp = await client.get(f"/api/jobs/{job_id}/diff")
    assert resp.status_code == 200
    assert [f["path"] for f in resp.json()["items"]] == ["stored.py"]

    resp = await client.get(f"/api/jobs/{job_id}/diff-file", params={"path": "stored.py"})
    assert resp.status_code == 200
    assert resp.json()["path"] == "stored.py"
