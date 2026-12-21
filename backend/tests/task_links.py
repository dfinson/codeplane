"""Seed TaskLink-to-Job associations for tests that start from an existing attempt."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import update

from backend.models.db import TaskLinkRow

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.models.domain import TaskLinkState


async def seed_task_job(
    session: AsyncSession,
    task_link_id: str,
    job_id: str,
    *,
    state: TaskLinkState | None = None,
) -> None:
    """Associate an unlinked TaskLink with a Job inside the caller's transaction."""
    values: dict[str, object] = {"job_id": job_id}
    if state is not None:
        values["state"] = state
    result = await session.execute(
        update(TaskLinkRow).where(TaskLinkRow.id == task_link_id, TaskLinkRow.job_id.is_(None)).values(**values)
    )
    assert result.rowcount == 1, f"TaskLink '{task_link_id}' is missing or already linked"  # type: ignore[attr-defined]
    await session.flush()
