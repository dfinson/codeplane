"""Keep hosted jobs' pull-request state current so the board and inbox reflect it."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog

from backend.models.events import EventKind, new_event
from backend.persistence.database import serialized_write
from backend.persistence.pr_status_repo import PRStatusRepository, PRTarget

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.services.adapters.platform_adapter import PlatformRegistry
    from backend.services.events.event_bus import EventBus

log = structlog.get_logger()

POLL_SECONDS = 120.0
MAX_CONCURRENT_READS = 4
MAX_BACKOFF_CYCLES = 32


class PRStatusPoller:
    """Refresh unmerged PR state each cycle, with bounded concurrency and per-job backoff.

    Jobs whose platform cannot report PR status are skipped for the life of the
    process. Jobs whose status read fails are retried after 1, 2, 4 ... cycles,
    capped at ``MAX_BACKOFF_CYCLES``.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        platform_registry: PlatformRegistry,
        event_bus: EventBus,
        interval: float = POLL_SECONDS,
    ) -> None:
        self._session_factory = session_factory
        self._platforms = platform_registry
        self._event_bus = event_bus
        self._interval = interval
        self._task: asyncio.Task[None] | None = None
        self._cycle = 0
        self._unsupported: set[str] = set()
        self._failures: dict[str, int] = {}
        self._next_cycle: dict[str, int] = {}

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="pr-status-poller")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception:
                log.warning("pr_status_poll_failed", exc_info=True)
            await asyncio.sleep(self._interval)

    async def poll_once(self) -> int:
        """Refresh every due unmerged PR once; returns how many changed."""
        async with self._session_factory() as session:
            targets = await PRStatusRepository(session).targets()
        self._forget_finished({t.job_id for t in targets})
        due = [t for t in targets if self._is_due(t.job_id)]
        gate = asyncio.Semaphore(MAX_CONCURRENT_READS)

        async def guarded(target: PRTarget) -> int:
            async with gate:
                try:
                    return await self._refresh(target)
                except Exception:
                    log.warning("pr_status_refresh_failed", job_id=target.job_id, exc_info=True)
                    self._back_off(target.job_id)
                    return 0

        changed = sum(await asyncio.gather(*(guarded(t) for t in due)))
        self._cycle += 1
        return changed

    def _is_due(self, job_id: str) -> bool:
        return job_id not in self._unsupported and self._next_cycle.get(job_id, 0) <= self._cycle

    def _back_off(self, job_id: str) -> None:
        failures = self._failures.get(job_id, 0) + 1
        self._failures[job_id] = failures
        self._next_cycle[job_id] = self._cycle + min(2 ** (failures - 1), MAX_BACKOFF_CYCLES)

    def _forget_finished(self, open_ids: set[str]) -> None:
        for tracked in (self._failures, self._next_cycle):
            for job_id in tracked.keys() - open_ids:
                del tracked[job_id]
        self._unsupported &= open_ids

    async def _refresh(self, target: PRTarget) -> int:
        adapter = await self._platforms.get_adapter(target.repo)
        read = getattr(adapter, "pr_status", None)
        if read is None:
            self._unsupported.add(target.job_id)
            return 0
        status = await read(target.pr_url)
        if status is None:
            self._back_off(target.job_id)
            return 0
        self._failures.pop(target.job_id, None)
        self._next_cycle.pop(target.job_id, None)
        unchanged = (status.state, status.checks, status.review_decision) == (
            target.pr_state,
            target.pr_checks,
            target.pr_review_decision,
        )
        if unchanged:
            return 0
        async with serialized_write(self._session_factory) as session:
            recorded = await PRStatusRepository(session).record(
                target.job_id,
                pr_url=target.pr_url,
                state=status.state,
                checks=status.checks,
                review_decision=status.review_decision,
                checked_at=datetime.now(UTC),
            )
        if not recorded:
            return 0
        await self._event_bus.publish(
            new_event(
                session_id=target.job_id,
                timestamp=datetime.now(UTC),
                kind=EventKind.job_pr_status_changed,
                payload={
                    "prState": status.state,
                    "prChecks": status.checks,
                    "prReviewDecision": status.review_decision,
                },
            )
        )
        return 1
