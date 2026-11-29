"""Integration tests for the V8 layered diff endpoints.

- GET /api/jobs/{job_id}/motivations
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from backend.models.api_schemas import DiffFileModel, DiffHunkModel, DiffLineModel
from backend.models.db import JobTelemetrySpanRow
from backend.persistence.diff_snapshot_repo import DiffSnapshotRepository

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.tests.integration.conftest import SeedJobFn


# ---------------------------------------------------------------------------
# GET /api/jobs/{job_id}/motivations
# ---------------------------------------------------------------------------


class TestMotivations:
    """GET /api/jobs/{job_id}/motivations"""

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_spans(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
    ) -> None:
        job_id = await seed_job()
        resp = await client.get(f"/api/jobs/{job_id}/motivations")
        assert resp.status_code == 200
        body = resp.json()
        assert body["jobId"] == job_id
        assert body["fileMotivations"] == {}
        assert body["hunkMotivations"] == {}

    @pytest.mark.asyncio
    async def test_404_for_nonexistent_job(
        self,
        client: AsyncClient,
    ) -> None:
        resp = await client.get("/api/jobs/ghost-id/motivations")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_response_structure(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
    ) -> None:
        """Response uses camelCase field names."""
        job_id = await seed_job()
        resp = await client.get(f"/api/jobs/{job_id}/motivations")
        body = resp.json()
        assert "jobId" in body
        assert "fileMotivations" in body
        assert "hunkMotivations" in body

    @pytest.mark.asyncio
    async def test_edits_anchor_to_hunk_keys_of_recorded_diff(
        self,
        client: AsyncClient,
        seed_job: SeedJobFn,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """Edit motivations key on ``<filePath>#<hunkKey>``; unmatched edits stay on the file."""
        job_id = await seed_job(state="succeeded")

        def hunk(start: int, old: str, new: str) -> DiffHunkModel:
            return DiffHunkModel(
                old_start=start,
                old_lines=1,
                new_start=start,
                new_lines=1,
                lines=[DiffLineModel(type="deletion", content=old), DiffLineModel(type="addition", content=new)],
            )

        diff = [
            DiffFileModel(
                path="app.py",
                status="modified",
                additions=2,
                deletions=2,
                hunks=[hunk(3, "x = 1", "x = 2"), hunk(40, "y = 1", "y = 2")],
            )
        ]

        def span(old: str, new: str, summary: str) -> JobTelemetrySpanRow:
            return JobTelemetrySpanRow(
                job_id=job_id,
                span_type="tool",
                name="edit",
                started_at="1.0",
                duration_ms="1",
                attrs_json="{}",
                created_at=datetime.now(UTC),
                tool_category="file_write",
                tool_target="/test/repo/app.py",
                tool_args_json=json.dumps({"old_str": old, "new_str": new}),
                motivation_summary="Tune: adjust constants",
                edit_motivations=json.dumps([{"edit_key": f"e-{old}", "summary": summary}]),
            )

        async with session_factory() as session:
            await DiffSnapshotRepository(session).save(job_id, diff)
            session.add_all(
                [
                    span("y = 1", "y = 2", "Bump y\nNeeded for the cap"),
                    span("z = 1", "z = 2", "Bump z\nReverted later"),
                ]
            )
            await session.commit()

        files = (await client.get(f"/api/jobs/{job_id}/diff")).json()["items"]
        second_key = files[0]["hunks"][1]["hunkKey"]

        body = (await client.get(f"/api/jobs/{job_id}/motivations")).json()
        assert list(body["hunkMotivations"]) == [f"app.py#{second_key}"]
        anchored = body["hunkMotivations"][f"app.py#{second_key}"]
        assert anchored == {
            "editKey": "e-y = 1",
            "title": "Bump y",
            "why": "Needed for the cap",
            "filePath": "app.py",
            "hunkKey": second_key,
        }
        file_mot = body["fileMotivations"]["app.py"]
        assert (file_mot["title"], file_mot["why"]) == ("Tune", "adjust constants")
        assert [e["editKey"] for e in file_mot["unmatchedEdits"]] == ["e-z = 1"]


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", "structural-diff"),
        ("GET", "multi-session"),
        ("GET", "impact-graph/worker"),
        ("POST", "impact-graph-batch"),
        ("GET", "communities"),
        ("GET", "review-story"),
        ("GET", "covering-tests"),
        ("GET", "line-coverage"),
        ("GET", "blast-radius"),
    ],
)
async def test_retired_structural_routes_are_absent(
    client: AsyncClient, seed_job: SeedJobFn, method: str, suffix: str
) -> None:
    job_id = await seed_job()
    response = await client.request(method, f"/api/jobs/{job_id}/{suffix}")
    assert response.status_code == 404


async def test_retired_repo_health_route_is_absent(client: AsyncClient) -> None:
    response = await client.get("/api/settings/repos/%2Ftest%2Frepo/health")
    assert response.status_code == 404
