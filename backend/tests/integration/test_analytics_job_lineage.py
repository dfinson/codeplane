"""Analytics job rows (GET /api/analytics/jobs) expose parent/child lineage."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository
from backend.services.analytics.analytics_service import AnalyticsService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.tests.integration.conftest import SeedJobFn


@pytest.mark.asyncio
async def test_job_rows_carry_parent_job_id_with_filters(
    seed_job: SeedJobFn,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    parent = await seed_job(state="completed", job_id="job-parent")
    child = await seed_job(state="completed", job_id="job-child", parent_job_id=parent)
    async with session_factory() as session:
        summary = TelemetrySummaryRepository(session)
        for job_id in (parent, child):
            await summary.init_job(job_id, sdk="copilot", model="fixture", repo="/test/repo")
        await session.commit()

    async with session_factory() as session:
        svc = AnalyticsService(session)
        rows = await svc.query_jobs(period_days=7)
        filtered = await svc.query_jobs(period_days=7, repo="/test/repo", sdk="copilot", sort="created_at")

    assert {r["job_id"]: r["parent_job_id"] for r in rows} == {parent: None, child: parent}
    assert {r["job_id"]: r["parent_job_id"] for r in filtered} == {parent: None, child: parent}
