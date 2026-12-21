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


class PRStatusPoller:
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
        """Refresh every open PR once; returns how many changed."""
        async with self._session_factory() as session:
            targets = await PRStatusRepository(session).targets()
        changed = 0
        for target in targets:
            try:
                changed += await self._refresh(target)
            except Exception:
                log.warning("pr_status_refresh_failed", job_id=target.job_id, exc_info=True)
        return changed

    async def _refresh(self, target: PRTarget) -> int:
        adapter = await self._platforms.get_adapter(target.repo)
        read = getattr(adapter, "pr_status", None)
        if read is None:
            return 0
        status = await read(target.pr_url)
        if status is None:
            return 0
        async with serialized_write(self._session_factory) as session:
            await PRStatusRepository(session).record(
                target.job_id,
                state=status.state,
                checks=status.checks,
                review_decision=status.review_decision,
                checked_at=datetime.now(UTC),
            )
        if (status.state, status.checks, status.review_decision) == (
            target.pr_state,
            target.pr_checks,
            target.pr_review_decision,
        ):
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
