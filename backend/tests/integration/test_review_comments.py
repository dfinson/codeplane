"""Inline review comments: CRUD, threads, resolve and outdated detection."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy import delete, func, select

from backend.models.api_schemas import CreateReviewCommentRequest, UpdateReviewCommentRequest
from backend.models.db import JobRow, ReviewCommentRow
from backend.persistence.diff_snapshot_repo import DiffSnapshotRepository
from backend.persistence.review_comment_repo import ReviewCommentRepository
from backend.services.artifacts.diff_service import DiffService
from backend.services.artifacts.review_comment_service import ReviewCommentService

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.models.api_schemas import DiffFileModel
    from backend.tests.integration.conftest import SeedJobFn

_DIFF = (
    "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
    "@@ -1,2 +1,2 @@\n ctx\n-old_a\n+new_a\n"
    "diff --git a/lib.py b/lib.py\n--- a/lib.py\n+++ b/lib.py\n"
    "@@ -5,1 +5,2 @@\n keep\n+added\n"
)


async def _job_with_diff(
    factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn, raw: str = _DIFF
) -> tuple[str, list[DiffFileModel]]:
    job_id = await seed_job(state="review")
    diff = DiffService._parse_unified_diff(raw)
    async with factory() as session:
        await DiffSnapshotRepository(session).save(job_id, diff)
        await session.commit()
    return job_id, diff


async def _post(client: AsyncClient, job_id: str, **body: object) -> dict[str, object]:
    resp = await client.post(f"/api/jobs/{job_id}/review-comments", json=body)
    assert resp.status_code == 201, resp.text
    data: dict[str, object] = resp.json()
    return data


class TestReviewComments:
    async def test_create_list_edit_and_delete(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, diff = await _job_with_diff(session_factory, seed_job)
        hunk_key = diff[0].hunks[0].hunk_key
        created = await _post(
            client, job_id, filePath="app.py", hunkKey=hunk_key, side="new", line=1, endLine=2, body="why?"
        )
        assert created["filePath"] == "app.py"
        assert created["hunkKey"] == hunk_key
        assert created["line"] == 1
        assert created["endLine"] == 2
        assert created["author"] == "operator"
        assert created["resolved"] is False
        assert created["outdated"] is False
        assert created["parentCommentId"] is None

        await _post(client, job_id, filePath="lib.py", body="file-level note")
        everything = (await client.get(f"/api/jobs/{job_id}/review-comments")).json()
        assert [c["filePath"] for c in everything] == ["app.py", "lib.py"]
        only_lib = (await client.get(f"/api/jobs/{job_id}/review-comments", params={"filePath": "lib.py"})).json()
        assert [c["body"] for c in only_lib] == ["file-level note"]

        edited = await client.patch(f"/api/jobs/{job_id}/review-comments/{created['id']}", json={"body": "why not?"})
        assert edited.status_code == 200
        assert edited.json()["body"] == "why not?"

        assert (await client.delete(f"/api/jobs/{job_id}/review-comments/{created['id']}")).status_code == 204
        remaining = (await client.get(f"/api/jobs/{job_id}/review-comments")).json()
        assert [c["filePath"] for c in remaining] == ["lib.py"]

    async def test_reply_inherits_anchor_and_deleting_root_removes_thread(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, diff = await _job_with_diff(session_factory, seed_job)
        root = await _post(client, job_id, filePath="app.py", hunkKey=diff[0].hunks[0].hunk_key, line=2, body="root")
        reply = await _post(client, job_id, parentCommentId=root["id"], body="reply", author="agent")
        assert reply["parentCommentId"] == root["id"]
        assert reply["filePath"] == "app.py"
        assert reply["hunkKey"] == root["hunkKey"]
        assert reply["line"] == 2
        assert reply["author"] == "agent"

        nested = await client.post(
            f"/api/jobs/{job_id}/review-comments", json={"parentCommentId": reply["id"], "body": "deeper"}
        )
        assert nested.status_code == 409

        await client.delete(f"/api/jobs/{job_id}/review-comments/{root['id']}")
        assert (await client.get(f"/api/jobs/{job_id}/review-comments")).json() == []

    async def test_resolve_and_reopen_thread(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, _ = await _job_with_diff(session_factory, seed_job)
        root = await _post(client, job_id, filePath="app.py", body="root")
        reply = await _post(client, job_id, parentCommentId=root["id"], body="reply")
        url = f"/api/jobs/{job_id}/review-comments"

        resolved = (await client.patch(f"{url}/{root['id']}", json={"resolved": True})).json()
        assert resolved["resolved"] is True
        assert resolved["resolvedAt"] is not None
        assert resolved["updatedAt"] == root["updatedAt"]
        reopened = (await client.patch(f"{url}/{root['id']}", json={"resolved": False})).json()
        assert reopened["resolved"] is False
        assert reopened["resolvedAt"] is None
        assert (await client.patch(f"{url}/{reply['id']}", json={"resolved": True})).status_code == 409

    async def test_anchor_must_exist_in_current_diff(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, _ = await _job_with_diff(session_factory, seed_job)
        url = f"/api/jobs/{job_id}/review-comments"
        assert (await client.post(url, json={"filePath": "missing.py", "body": "x"})).status_code == 409
        assert (await client.post(url, json={"filePath": "app.py", "hunkKey": "bogus", "body": "x"})).status_code == 409
        assert (await client.post(url, json={"body": "no anchor"})).status_code == 422
        assert (
            await client.post(url, json={"filePath": "app.py", "line": 3, "endLine": 2, "body": "x"})
        ).status_code == 422
        assert (await client.post(url, json={"filePath": "app.py", "body": ""})).status_code == 422

    async def test_comment_becomes_outdated_when_its_hunk_changes(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, diff = await _job_with_diff(session_factory, seed_job)
        await _post(client, job_id, filePath="app.py", hunkKey=diff[0].hunks[0].hunk_key, body="on hunk")
        await _post(client, job_id, filePath="lib.py", body="file-level")

        changed = DiffService._parse_unified_diff(
            "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n ctx\n-old_a\n+newer_a\n"
        )
        async with session_factory() as session:
            await DiffSnapshotRepository(session).save(job_id, changed)
            await session.commit()

        by_file = {c["filePath"]: c for c in (await client.get(f"/api/jobs/{job_id}/review-comments")).json()}
        assert by_file["app.py"]["outdated"] is True
        assert by_file["lib.py"]["outdated"] is True

    async def test_unknown_job_and_comment_are_404(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        assert (await client.get("/api/jobs/nope/review-comments")).status_code == 404
        job_id, _ = await _job_with_diff(session_factory, seed_job)
        other_id, _ = await _job_with_diff(session_factory, seed_job)
        foreign = await _post(client, other_id, filePath="app.py", body="other job")
        url = f"/api/jobs/{job_id}/review-comments"
        assert (await client.patch(f"{url}/{foreign['id']}", json={"body": "x"})).status_code == 404
        assert (await client.delete(f"{url}/{foreign['id']}")).status_code == 404
        reply = await client.post(url, json={"parentCommentId": foreign["id"], "body": "x"})
        assert reply.status_code == 404

    async def test_comments_are_deleted_with_their_job(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id, _ = await _job_with_diff(session_factory, seed_job)
        root = await _post(client, job_id, filePath="app.py", body="root")
        await _post(client, job_id, parentCommentId=root["id"], body="reply")
        async with session_factory() as session:
            await session.execute(delete(JobRow).where(JobRow.id == job_id))
            await session.commit()
            count = await session.scalar(select(func.count()).select_from(ReviewCommentRow))
        assert count == 0

    async def test_writes_commit_before_returning(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        # A flush left for the request finalizer holds SQLite's write lock until
        # the response is sent, starving other writers ("database is locked").
        job_id, diff = await _job_with_diff(session_factory, seed_job)
        jobs = MagicMock(get_job=AsyncMock())
        diffs = MagicMock(job_diff=AsyncMock(return_value=diff))
        async with session_factory() as session:
            service = ReviewCommentService(ReviewCommentRepository(session), jobs, diffs)
            root = await service.create(job_id, CreateReviewCommentRequest(file_path="app.py", body="root"))
            assert not session.in_transaction()
            await service.create(job_id, CreateReviewCommentRequest(parent_comment_id=root.id, body="reply"))
            assert not session.in_transaction()
            await service.update(job_id, root.id, UpdateReviewCommentRequest(resolved=True))
            assert not session.in_transaction()
            await service.delete(job_id, root.id)
            assert not session.in_transaction()
        async with session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(ReviewCommentRow)) == 0
