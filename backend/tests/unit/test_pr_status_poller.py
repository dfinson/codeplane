"""PRStatusPoller: change-only writes, unsupported-platform skip, and failure backoff."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import Base, JobRow, ProjectRow
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.job_repo import JobRepository
from backend.persistence.pr_status_repo import PRStatusRepository, PRTarget
from backend.services.project import pr_status_poller as poller_mod
from backend.services.project.pr_status_poller import PRStatusPoller

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PR1 = "https://github.com/o/r/pull/1"


class _Store:
    def __init__(self, targets: list[PRTarget]) -> None:
        self.targets = targets
        self.recorded: list[tuple[str, str]] = []
        self.current_urls: dict[str, str] = {}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> _Store:
    s = _Store([])

    class FakeRepo:
        def __init__(self, _session: Any) -> None:
            pass

        async def targets(self) -> list[PRTarget]:
            return list(s.targets)

        async def record(self, job_id: str, *, pr_url: str, state: str, **_: Any) -> bool:
            if s.current_urls.get(job_id, pr_url) != pr_url:
                return False
            s.recorded.append((job_id, state))
            return True

    @contextlib.asynccontextmanager
    async def fake_write(_factory: Any):  # noqa: ANN202
        yield None

    monkeypatch.setattr(poller_mod, "PRStatusRepository", FakeRepo)
    monkeypatch.setattr(poller_mod, "serialized_write", fake_write)
    return s


@contextlib.asynccontextmanager
async def _session():  # noqa: ANN202
    yield None


def _poller(adapter: Any) -> tuple[PRStatusPoller, AsyncMock]:
    bus = SimpleNamespace(publish=AsyncMock())
    platforms = SimpleNamespace(get_adapter=AsyncMock(return_value=adapter))
    return PRStatusPoller(session_factory=_session, platform_registry=platforms, event_bus=bus), bus.publish


def _target(job_id: str = "j1", state: str | None = "OPEN") -> PRTarget:
    return PRTarget(job_id, "/repo", PR1, state, None, None)


def _status(state: str = "OPEN") -> SimpleNamespace:
    return SimpleNamespace(state=state, checks=None, review_decision=None)


async def test_unchanged_status_neither_writes_nor_publishes(store: _Store) -> None:
    store.targets = [_target(state="OPEN")]
    poller, publish = _poller(SimpleNamespace(pr_status=AsyncMock(return_value=_status("OPEN"))))

    assert await poller.poll_once() == 0
    assert store.recorded == []
    publish.assert_not_awaited()


async def test_changed_status_writes_and_publishes(store: _Store) -> None:
    store.targets = [_target(state="OPEN")]
    poller, publish = _poller(SimpleNamespace(pr_status=AsyncMock(return_value=_status("MERGED"))))

    assert await poller.poll_once() == 1
    assert store.recorded == [("j1", "MERGED")]
    publish.assert_awaited_once()


async def test_status_for_a_replaced_pr_is_not_published(store: _Store) -> None:
    store.targets = [_target(state="OPEN")]
    store.current_urls["j1"] = "https://github.com/o/r/pull/2"
    poller, publish = _poller(SimpleNamespace(pr_status=AsyncMock(return_value=_status("MERGED"))))

    assert await poller.poll_once() == 0
    assert store.recorded == []
    publish.assert_not_awaited()


async def test_platform_without_pr_status_is_not_polled_again(store: _Store) -> None:
    store.targets = [_target()]
    poller, _ = _poller(SimpleNamespace())

    await poller.poll_once()
    await poller.poll_once()

    assert poller._platforms.get_adapter.await_count == 1


async def test_failed_reads_back_off_exponentially_and_reset_on_success(store: _Store) -> None:
    store.targets = [_target()]
    read = AsyncMock(return_value=None)
    poller, _ = _poller(SimpleNamespace(pr_status=read))

    for _ in range(8):
        await poller.poll_once()
    # Due on cycles 0, 1, 3, 7: gaps of 1, 2, 4.
    assert read.await_count == 4

    read.return_value = _status("OPEN")
    while read.await_count == 4:
        await poller.poll_once()
    await poller.poll_once()
    assert read.await_count == 6


async def test_backoff_state_is_dropped_when_pr_leaves_the_target_set(store: _Store) -> None:
    store.targets = [_target()]
    poller, _ = _poller(SimpleNamespace(pr_status=AsyncMock(return_value=None)))
    await poller.poll_once()
    assert "j1" in poller._next_cycle

    store.targets = []
    await poller.poll_once()
    assert poller._next_cycle == {}
    assert poller._failures == {}


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as sess:
        sess.add(ProjectRow(id="p1", name="P1", repo_paths="[]", created_at=NOW, updated_at=NOW))
        await sess.flush()
        yield sess
    await engine.dispose()


def _job(job_id: str, pr_state: str | None, pr_url: str = PR1) -> JobRow:
    return JobRow(
        id=job_id,
        project_id="p1",
        repo="/r",
        prompt="p",
        state="review",
        base_ref="main",
        title=job_id,
        created_at=NOW,
        updated_at=NOW,
        pr_url=pr_url,
        pr_state=pr_state,
    )


async def test_closed_prs_stay_polled_so_a_reopen_is_seen(db: AsyncSession) -> None:
    db.add_all([_job("new", None), _job("open", "OPEN"), _job("closed", "CLOSED"), _job("merged", "MERGED")])
    await db.flush()

    ids = {t.job_id for t in await PRStatusRepository(db).targets()}

    assert ids == {"new", "open", "closed"}


async def test_record_ignores_a_status_read_for_a_replaced_pr(db: AsyncSession) -> None:
    db.add(_job("j1", "OPEN", pr_url="https://github.com/o/r/pull/2"))
    await db.flush()
    repo = PRStatusRepository(db)

    stale = await repo.record("j1", pr_url=PR1, state="MERGED", checks=None, review_decision=None, checked_at=NOW)
    current = await repo.record(
        "j1", pr_url="https://github.com/o/r/pull/2", state="CLOSED", checks=None, review_decision=None, checked_at=NOW
    )

    assert (stale, current) == (False, True)
    assert (await db.get(JobRow, "j1", populate_existing=True)).pr_state == "CLOSED"


async def test_a_replacement_pr_is_polled_even_after_the_previous_one_merged(db: AsyncSession) -> None:
    job = _job("j1", "MERGED")
    job.pr_checks = "passing"
    db.add(job)
    await db.flush()

    await JobRepository(db).update_pr_url("j1", "https://github.com/o/r/pull/2")

    row = await db.get(JobRow, "j1", populate_existing=True)
    assert (row.pr_state, row.pr_checks) == (None, None)
    assert {t.job_id for t in await PRStatusRepository(db).targets()} == {"j1"}
