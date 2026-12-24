"""Integration tests for the app-level orchestrator endpoints.

Exercises:
  GET  /api/settings/orchestrator
  POST /api/settings/orchestrator
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from backend.models.db import JobRow
from backend.models.domain import GLOBAL_PROJECT_ID

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("backend.config._codeplane_dir", tmp_path / "home")
    monkeypatch.setattr(
        "backend.services.profiles.profile_service.agent_file", lambda _sdk, _agent: Path("foreman.agent.md")
    )


class TestGlobalOrchestrator:
    async def test_none_running_before_start(self, client: AsyncClient) -> None:
        resp = await client.get("/api/settings/orchestrator")
        assert resp.status_code == 200
        assert resp.json() == {"jobId": None, "projectId": GLOBAL_PROJECT_ID}

    async def test_start_is_idempotent_and_lives_in_the_hidden_project(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
    ) -> None:
        await client.post("/api/settings/projects", json={"name": "Visible", "repoPaths": ["/test/visible"]})

        first = await client.post("/api/settings/orchestrator", json={"profileId": "foreman"})
        second = await client.post("/api/settings/orchestrator", json={"profileId": "foreman"})

        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["existing"] is False
        assert second.json() == {"jobId": first.json()["jobId"], "existing": True}
        assert (await client.get("/api/settings/orchestrator")).json()["jobId"] == first.json()["jobId"]

        async with session_factory() as session:
            row = await session.get(JobRow, first.json()["jobId"])
        assert row is not None
        assert row.project_id == GLOBAL_PROJECT_ID
        assert row.role == "coordinator"
        assert "Visible" in row.prompt
        assert (tmp_path / "home" / "orchestrator").is_dir()

        listed = (await client.get("/api/settings/projects")).json()["items"]
        assert GLOBAL_PROJECT_ID not in {p["id"] for p in listed}
        summary = (await client.get("/api/settings/projects/summary")).json()
        assert GLOBAL_PROJECT_ID not in {p["id"] for p in summary["items"]}
        assert (await client.get(f"/api/settings/projects/{GLOBAL_PROJECT_ID}")).status_code == 404

    async def test_unknown_profile_is_rejected(self, client: AsyncClient) -> None:
        resp = await client.post("/api/settings/orchestrator", json={"profileId": "nope"})
        assert resp.status_code == 422
