"""PRStatusPoller: change-only writes, unsupported-platform skip, and failure backoff."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from backend.persistence.pr_status_repo import PRTarget
from backend.services.project import pr_status_poller as poller_mod
from backend.services.project.pr_status_poller import PRStatusPoller


class _Store:
    def __init__(self, targets: list[PRTarget]) -> None:
        self.targets = targets
        self.recorded: list[tuple[str, str]] = []


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> _Store:
    s = _Store([])

    class FakeRepo:
        def __init__(self, _session: Any) -> None:
            pass

        async def targets(self) -> list[PRTarget]:
            return list(s.targets)

        async def record(self, job_id: str, *, state: str, **_: Any) -> None:
            s.recorded.append((job_id, state))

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
    return PRTarget(job_id, "/repo", "https://github.com/o/r/pull/1", state, None, None)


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
