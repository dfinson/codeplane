"""Tests for DecisionRepository — CRUD with DB."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import JobRow, ProjectRow
from backend.models.domain import Decision
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.decision_repo import DecisionRepository
from backend.tests.schema import create_schema

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as sess:
        # Create a project row for FK constraints
        sess.add(
            ProjectRow(
                id="proj-1",
                name="Test Project",
                repo_paths='["/test"]',
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        await sess.flush()
        # Create a job row for FK constraints
        sess.add(
            JobRow(
                id="job-1",
                repo="/test",
                project_id="proj-1",
                prompt="test",
                state="running",
                base_ref="main",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        await sess.flush()
        yield sess
    await engine.dispose()


def _make_approval(decision_id: str = "approval-1", job_id: str = "job-1") -> Decision:
    return Decision(
        id=decision_id,
        job_id=job_id,
        description="Deploy to production?",
        proposed_action="restart service",
        requested_at=datetime.now(UTC),
    )


class TestDecisionRepo:
    @pytest.mark.asyncio
    async def test_create_and_get(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        approval = _make_approval()
        await repo.create(approval)
        await session.flush()

        fetched = await repo.get("approval-1")
        assert fetched is not None
        assert fetched.description == "Deploy to production?"

    @pytest.mark.asyncio
    async def test_get_returns_none_for_missing(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        assert await repo.get("nonexistent") is None

    @pytest.mark.asyncio
    async def test_list_for_job(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        await repo.create(_make_approval("a-1"))
        await repo.create(_make_approval("a-2"))
        await session.flush()

        result = await repo.list_for_job("job-1")
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_list_pending(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        await repo.create(_make_approval("a-pending"))
        a_resolved = _make_approval("a-resolved")
        a_resolved = Decision(**{**a_resolved.__dict__, "resolution": "approved", "resolved_at": datetime.now(UTC)})
        await repo.create(a_resolved)
        await session.flush()

        pending = await repo.list_pending()
        assert len(pending) == 1
        assert pending[0].id == "a-pending"

    @pytest.mark.asyncio
    async def test_resolve_atomically(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        await repo.create(_make_approval("a-to-resolve"))
        await session.flush()

        now = datetime.now(UTC)
        result = await repo.resolve("a-to-resolve", "approved", now, resolved_by="user:operator")
        assert result is not None
        assert result.resolution == "approved"
        assert result.resolved_at is not None

    @pytest.mark.asyncio
    async def test_resolve_already_resolved_returns_none(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        await repo.create(_make_approval("a-double"))
        await session.flush()

        now = datetime.now(UTC)
        first = await repo.resolve("a-double", "approved", now, resolved_by="user:operator")
        assert first is not None
        second = await repo.resolve("a-double", "rejected", now, resolved_by="user:operator")
        assert second is None

    @pytest.mark.asyncio
    async def test_resolve_nonexistent_returns_none(self, session: AsyncSession) -> None:
        repo = DecisionRepository(session)
        now = datetime.now(UTC)
        result = await repo.resolve("nonexistent", "approved", now, resolved_by="user:operator")
        assert result is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("not json", []),
        ('{"url": "https://x"}', []),
        (
            '[{"label": "Spec", "url": "/api/artifacts/a1"}, {"label": "x", "url": "javascript:alert(1)"}, 7]',
            [{"label": "Spec", "url": "/api/artifacts/a1"}],
        ),
    ],
)
def test_stored_links_drop_unreadable_and_disallowed_entries(raw: str | None, expected: list[dict[str, str]]) -> None:
    from backend.persistence.decision_repo import _stored_links

    assert _stored_links(raw) == expected
