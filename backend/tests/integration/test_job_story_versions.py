"""Versioned job stories: repository behaviour and the story routes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from backend.models.db import JobRow, JobStoryVersionRow, TrailNodeRow
from backend.persistence.diff_snapshot_repo import DiffSnapshotRepository
from backend.persistence.story_version_repo import StoryVersionRepository
from backend.services.artifacts.diff_service import DiffService

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.tests.integration.conftest import SeedJobFn


def _story(text: str) -> dict[str, object]:
    return {"blocks": [{"type": "narrative", "text": text}], "beat_count": 1}


async def _append(factory: async_sessionmaker[AsyncSession], job_id: str, *texts: str) -> None:
    async with factory() as session:
        repo = StoryVersionRepository(session)
        for text in texts:
            await repo.append(job_id, _story(text), model="test-model")
        await session.commit()


async def _add_trail_node(factory: async_sessionmaker[AsyncSession], job_id: str) -> None:
    async with factory() as session:
        session.add(
            TrailNodeRow(
                id=f"tn-{job_id}",
                job_id=job_id,
                seq=1,
                anchor_seq=1,
                kind="goal",
                timestamp=datetime.now(UTC),
            )
        )
        await session.commit()


class TestStoryVersionRepository:
    async def test_append_numbers_versions_and_lists_newest_first(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "first", "second")

        async with session_factory() as session:
            repo = StoryVersionRepository(session)
            assert await repo.count(job_id) == 2
            assert [v.version for v in await repo.list_versions(job_id)] == [2, 1]
            latest = await repo.latest(job_id)
            assert latest is not None and latest.story["blocks"][0]["text"] == "second"
            first = await repo.get(job_id, 1)
            assert first is not None and first.story["blocks"][0]["text"] == "first"
            assert first.model == "test-model"
            assert await repo.get(job_id, 3) is None

    async def test_refresh_request_is_cleared_by_append(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "first")
        async with session_factory() as session:
            repo = StoryVersionRepository(session)
            assert await repo.request_refresh([job_id]) == 1
            await session.commit()
            assert await repo.refresh_requested(job_id)
        await _append(session_factory, job_id, "second")
        async with session_factory() as session:
            assert not await StoryVersionRepository(session).refresh_requested(job_id)

    async def test_stale_candidate_refresh_skips_jobs_without_a_story(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        with_story = await seed_job(state="completed")
        without_story = await seed_job(state="completed")
        running = await seed_job(state="running")
        await _append(session_factory, with_story, "v1")
        await _append(session_factory, running, "v1")

        async with session_factory() as session:
            repo = StoryVersionRepository(session)
            marked = await repo.request_refresh([with_story, without_story, running], only_stale_candidates=True)
            await session.commit()
            assert marked == 1
            assert await repo.refresh_requested(with_story)
            assert not await repo.refresh_requested(without_story)
            assert not await repo.refresh_requested(running)

    async def test_jobs_needing_story(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        fresh = await seed_job(state="review")
        stored = await seed_job(state="review")
        stale = await seed_job(state="completed")
        no_trail = await seed_job(state="review")
        running = await seed_job(state="running")
        for job_id in (fresh, stored, stale, running):
            await _add_trail_node(session_factory, job_id)
        await _append(session_factory, stored, "v1")
        await _append(session_factory, stale, "v1")
        async with session_factory() as session:
            await StoryVersionRepository(session).request_refresh([stale])
            await session.commit()

        async with session_factory() as session:
            needing = await StoryVersionRepository(session).jobs_needing_story(limit=10)
        assert set(needing) == {fresh, stale}
        assert no_trail not in needing

    async def test_versions_are_unique_and_cascade_with_the_job(
        self, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "v1")

        async with session_factory() as session:
            session.add(
                JobStoryVersionRow(
                    id="dup",
                    job_id=job_id,
                    version=1,
                    story_json="{}",
                    created_at=datetime.now(UTC),
                )
            )
            with pytest.raises(IntegrityError):
                await session.commit()

        async with session_factory() as session:
            await session.execute(delete(JobRow).where(JobRow.id == job_id))
            await session.commit()
            remaining = await session.scalar(
                select(func.count()).select_from(JobStoryVersionRow).where(JobStoryVersionRow.job_id == job_id)
            )
        assert remaining == 0


class TestStoryRoutes:
    async def test_latest_and_specific_versions(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "first", "second")

        latest = (await client.get(f"/api/jobs/{job_id}/story")).json()
        assert latest["version"] == 2
        assert latest["versionCount"] == 2
        assert latest["blocks"][0]["text"] == "second"
        assert latest["pending"] is False

        first = (await client.get(f"/api/jobs/{job_id}/story", params={"version": 1})).json()
        assert first["version"] == 1
        assert first["blocks"][0]["text"] == "first"

        missing = await client.get(f"/api/jobs/{job_id}/story", params={"version": 9})
        assert missing.status_code == 404

    async def test_heading_level_round_trips(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        story = {"blocks": [{"type": "heading", "text": "Detail", "level": 3}], "beat_count": 0}
        async with session_factory() as session:
            await StoryVersionRepository(session).append(job_id, story, model="test-model")
            await session.commit()

        block = (await client.get(f"/api/jobs/{job_id}/story")).json()["blocks"][0]
        assert block["type"] == "heading"
        assert block["level"] == 3

    async def test_pending_without_versions(self, client: AsyncClient, seed_job: SeedJobFn) -> None:
        job_id = await seed_job(state="review")
        body = (await client.get(f"/api/jobs/{job_id}/story")).json()
        assert body["pending"] is True
        assert body["version"] is None
        assert body["versionCount"] == 0

    async def test_regenerate_keeps_prior_versions(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "first")

        regen = (await client.get(f"/api/jobs/{job_id}/story", params={"regenerate": "true"})).json()
        assert regen["pending"] is True
        assert regen["versionCount"] == 1

        # Latest is served as pending until the new version lands; v1 stays readable.
        assert (await client.get(f"/api/jobs/{job_id}/story")).json()["pending"] is True
        first = (await client.get(f"/api/jobs/{job_id}/story", params={"version": 1})).json()
        assert first["blocks"][0]["text"] == "first"

    async def test_versions_route_lists_newest_first(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        await _append(session_factory, job_id, "first", "second")

        versions = (await client.get(f"/api/jobs/{job_id}/story/versions")).json()
        assert [v["version"] for v in versions] == [2, 1]
        assert set(versions[0]) == {"version", "createdAt", "model"}
        assert versions[0]["model"] == "test-model"

    async def test_unknown_job_is_404(self, client: AsyncClient) -> None:
        assert (await client.get("/api/jobs/nope/story/versions")).status_code == 404

    async def test_reference_blocks_carry_hunk_anchors(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], seed_job: SeedJobFn
    ) -> None:
        job_id = await seed_job(state="review")
        diff = DiffService._parse_unified_diff(
            "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
            "@@ -1,2 +1,2 @@\n ctx\n-old_a\n+new_a\n"
            "@@ -20,2 +20,3 @@\n ctx2\n+added_b\n+added_c\n"
        )
        story = {
            "blocks": [
                {"type": "narrative", "text": "intro"},
                {"type": "reference", "text": "b", "file": "app.py", "snippet": "+ added_b\n+ added_c"},
                {"type": "reference", "text": "gone", "file": "removed.py"},
            ],
            "beat_count": 1,
        }
        async with session_factory() as session:
            await DiffSnapshotRepository(session).save(job_id, diff)
            await StoryVersionRepository(session).append(job_id, story, model="test-model")
            await session.commit()

        blocks = (await client.get(f"/api/jobs/{job_id}/story")).json()["blocks"]
        assert blocks[0]["anchors"] is None
        assert blocks[1]["anchors"] == [
            {
                "filePath": "app.py",
                "hunkKey": diff[0].hunks[1].hunk_key,
                "side": "new",
                "startLine": 20,
                "endLine": 22,
            }
        ]
        assert blocks[2]["anchors"] == []
