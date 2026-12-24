"""Integration tests for the settings API endpoints.

Exercises:
  GET    /api/settings
  PUT    /api/settings
  GET    /api/settings/repos
  GET    /api/settings/repos/{repo_path}
  POST   /api/settings/repos
  DELETE /api/settings/repos/{repo_path}
  POST   /api/settings/cleanup-worktrees
  GET    /api/settings/browse
  GET    /api/platforms/status
  GET    /api/sdks
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import quote
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.config import DEFAULT_SELF_REVIEW_PROMPT, DEFAULT_VERIFY_PROMPT, CPLConfig
from backend.models.db import JobRow
from backend.services.git.git_service import GitError

if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import AsyncMock, Mock

    from fastapi import FastAPI
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def _test_config() -> CPLConfig:
    return CPLConfig(repos=["/test/repo"])


# ---------------------------------------------------------------------------
# Get / Update Settings
# ---------------------------------------------------------------------------


class TestGetSettings:
    """GET /api/settings"""

    @pytest.mark.asyncio
    async def test_returns_all_expected_fields(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.get("/api/settings")
        assert resp.status_code == 200
        data = resp.json()
        expected_keys = {
            "maxConcurrentJobs",
            "autoPush",
            "cleanupWorktree",
            "deleteBranchAfterMerge",
            "artifactRetentionDays",
            "maxArtifactSizeMb",
            "autoArchiveDays",
            "verify",
            "selfReview",
            "maxTurns",
            "verifyPrompt",
            "selfReviewPrompt",
        }
        assert expected_keys.issubset(data.keys())
        assert "trackerPollIntervalSeconds" not in data

    @pytest.mark.asyncio
    async def test_default_values_have_correct_types(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.get("/api/settings")
        data = resp.json()
        assert isinstance(data["maxConcurrentJobs"], int)
        assert isinstance(data["autoPush"], bool)
        assert isinstance(data["cleanupWorktree"], bool)
        assert isinstance(data["artifactRetentionDays"], int)
        assert isinstance(data["verify"], bool)

    @pytest.mark.asyncio
    async def test_returns_effective_default_verification_prompts(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.get("/api/settings")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verifyPrompt"] == DEFAULT_VERIFY_PROMPT
        assert data["selfReviewPrompt"] == DEFAULT_SELF_REVIEW_PROMPT


class TestPolicyUsdDefaults:
    @pytest.fixture(autouse=True)
    def policy_routes_without_legacy_imports(self, app: FastAPI, monkeypatch: pytest.MonkeyPatch):
        import builtins

        from backend.api.policy_settings import router

        original_import = builtins.__import__

        def no_legacy(name, *args, **kwargs):
            if name == "traceforge" or name.startswith("traceforge."):
                raise ModuleNotFoundError("The default settings API must not import TF", name="traceforge")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_legacy)
        app.include_router(router, prefix="/api")

    async def test_policy_and_ceiling_responses_keep_existing_defaults_without_tf(self, client: AsyncClient):
        expected = {
            "autonomous": {"warnUsd": None, "ceilingUsd": None},
            "supervised": {"warnUsd": 20.0, "ceilingUsd": 40.0},
            "locked": {"warnUsd": 5.0, "ceilingUsd": 10.0},
        }
        policy = await client.get("/api/settings/policy")
        ceilings = await client.get("/api/settings/policy/usd-ceilings")
        assert policy.status_code == ceilings.status_code == 200
        assert policy.json() == {
            "config": {"preset": "supervised", "batchWindowSeconds": 5.0},
            "usdCeilings": expected,
            "mcpServers": [],
        }
        assert ceilings.json() == {"ceilings": expected}

    @pytest.mark.parametrize(
        "overrides",
        [
            {"supervised": {"warnUsd": 0.0, "ceilingUsd": None}},
            {"locked": {"warnUsd": None, "ceilingUsd": 0.0}},
            {"autonomous": {"warnUsd": 2.5, "ceilingUsd": 7.5}},
            {"supervised": {}},
        ],
    )
    async def test_overrides_replace_active_thresholds_and_round_trip(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], overrides
    ):
        from backend.models.db import PolicyConfigRow
        from backend.persistence.policy_repo import PolicyRepository

        async with session_factory() as session:
            session.add(PolicyConfigRow(id=1))
            await session.flush()
            await PolicyRepository(session).set_usd_ceilings({"supervised": {"warn_usd": 0, "ceiling_usd": None}})
            await session.commit()
        baseline = (await client.get("/api/settings/policy/usd-ceilings")).json()["ceilings"]
        response = await client.put("/api/settings/policy/usd-ceilings", json={"ceilings": overrides})
        assert response.status_code == 200
        assert baseline["supervised"] == {"warnUsd": 0.0, "ceilingUsd": None}
        effective = response.json()["ceilings"]
        for preset, entry in overrides.items():
            assert effective[preset] == {"warnUsd": entry.get("warnUsd"), "ceilingUsd": entry.get("ceilingUsd")}
        assert (await client.get("/api/settings/policy/usd-ceilings")).json() == {"ceilings": effective}
        assert (await client.get("/api/settings/policy")).json()["usdCeilings"] == effective
        exported = (await client.get("/api/settings/policy/export")).json()
        assert (await client.put("/api/settings/policy/usd-ceilings", json={"ceilings": {}})).status_code == 200
        assert (await client.post("/api/settings/policy/import", json=exported)).status_code == 200
        assert (await client.get("/api/settings/policy/usd-ceilings")).json() == {"ceilings": effective}
        async with session_factory() as session:
            assert await PolicyRepository(session).get_usd_ceilings() == {
                name: (entry.get("warnUsd"), entry.get("ceilingUsd")) for name, entry in overrides.items()
            }

    async def test_batch_and_preset_updates_remain_active(
        self, client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
    ):
        from backend.models.db import PolicyConfigRow

        async with session_factory() as session:
            session.add(PolicyConfigRow(id=1))
            await session.commit()
        changed = await client.put("/api/settings/policy/config", json={"preset": "locked", "batchWindowSeconds": 10})
        assert changed.status_code == 200
        assert (await client.get("/api/settings/policy")).json()["config"] == {
            "preset": "locked",
            "batchWindowSeconds": 10,
        }
        changed = await client.put("/api/settings/policy/preset", json={"preset": "locked"})
        assert changed.status_code == 200 and changed.json()["preset"] == "locked"


class TestUpdateSettings:
    """PUT /api/settings"""

    @pytest.mark.asyncio
    async def test_update_max_concurrent_jobs(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("backend.api.settings.load_config", lambda path=None: _test_config())
        monkeypatch.setattr("backend.api.settings.save_config", lambda config, path=None: None)

        resp = await client.put("/api/settings", json={"maxConcurrentJobs": 5})
        assert resp.status_code == 200
        assert resp.json()["maxConcurrentJobs"] == 5

    @pytest.mark.asyncio
    async def test_partial_update_preserves_other_fields(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("backend.api.settings.load_config", lambda path=None: _test_config())
        monkeypatch.setattr("backend.api.settings.save_config", lambda config, path=None: None)

        baseline = (await client.get("/api/settings")).json()

        resp = await client.put("/api/settings", json={"autoPush": True})
        assert resp.status_code == 200
        data = resp.json()
        assert data["autoPush"] is True
        assert data["maxConcurrentJobs"] == baseline["maxConcurrentJobs"]

    @pytest.mark.asyncio
    async def test_update_verification_fields(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("backend.api.settings.load_config", lambda path=None: _test_config())
        monkeypatch.setattr("backend.api.settings.save_config", lambda config, path=None: None)

        resp = await client.put(
            "/api/settings",
            json={"verify": True, "selfReview": True, "maxTurns": 3},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["verify"] is True
        assert data["selfReview"] is True
        assert data["maxTurns"] == 3

    @pytest.mark.asyncio
    async def test_invalid_value_returns_422(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("backend.api.settings.load_config", lambda path=None: _test_config())
        monkeypatch.setattr("backend.api.settings.save_config", lambda config, path=None: None)

        resp = await client.put("/api/settings", json={"maxConcurrentJobs": 0})
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_retired_tracker_interval_is_rejected(self, client: AsyncClient) -> None:
        resp = await client.put("/api/settings", json={"trackerPollIntervalSeconds": 5})
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Repo Endpoints
# ---------------------------------------------------------------------------


class TestListRepos:
    """GET /api/settings/repos"""

    @pytest.mark.asyncio
    async def test_returns_registered_repos(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.get("/api/settings/repos")
        assert resp.status_code == 200
        assert "/test/repo" in resp.json()["items"]

    @pytest.mark.asyncio
    async def test_returns_project_only_repos(self, client: AsyncClient) -> None:
        created = await client.post(
            "/api/settings/projects",
            json={"name": "Project only", "repoPaths": ["/test/project-only"]},
        )
        assert created.status_code == 201

        resp = await client.get("/api/settings/repos")

        assert resp.status_code == 200
        assert created.json()["repoPaths"][0] in resp.json()["items"]


@pytest.fixture
async def detail_repo_path(client: AsyncClient, tmp_path: Path) -> str:
    response = await client.post(
        "/api/settings/projects",
        json={"name": "Repository detail", "repoPaths": [str(tmp_path)]},
    )
    assert response.status_code == 201
    return str(response.json()["repoPaths"][0])


class TestGetRepoDetail:
    """GET /api/settings/repos/{repo_path}"""

    @pytest.mark.asyncio
    async def test_registered_repo(self, client: AsyncClient, app: FastAPI, detail_repo_path: str) -> None:

        resp = await client.get(f"/api/settings/repos/{quote(detail_repo_path, safe='')}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["path"] == detail_repo_path
        assert data["originUrl"] is not None
        assert data["baseBranch"] == "main"
        assert data["currentBranch"] == "feature/my-branch"
        assert "platform" in data

    @pytest.mark.asyncio
    async def test_counts_persisted_jobs_in_active_states(
        self,
        client: AsyncClient,
        tmp_path: Path,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        created = await client.post(
            "/api/settings/projects",
            json={"name": "Active jobs", "repoPaths": [str(tmp_path)]},
        )
        assert created.status_code == 201
        project_id = created.json()["id"]
        repo_path = created.json()["repoPaths"][0]

        active_states = ("preparing", "queued", "running", "waiting_for_approval", "review")
        async with session_factory() as session:
            now = datetime.now(UTC)
            for state in (*active_states, "completed", "failed", "canceled"):
                session.add(
                    JobRow(
                        id=f"job-{uuid4().hex[:8]}",
                        repo=repo_path,
                        project_id=project_id,
                        prompt="Count me",
                        state=state,
                        base_ref="main",
                        created_at=now,
                        updated_at=now,
                    )
                )
            await session.commit()

        resp = await client.get(f"/api/settings/repos/{quote(repo_path, safe='')}")

        assert resp.status_code == 200
        assert resp.json()["activeJobCount"] == len(active_states)

    @pytest.mark.asyncio
    async def test_unregistered_repo_returns_404(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.get("/api/settings/repos//not/registered")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_summary_recent_jobs_carry_parent_job_id(
        self,
        client: AsyncClient,
        tmp_path: Path,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        created = await client.post(
            "/api/settings/projects",
            json={"name": "Lineage", "repoPaths": [str(tmp_path)]},
        )
        assert created.status_code == 201
        project_id = created.json()["id"]
        repo_path = created.json()["repoPaths"][0]
        async with session_factory() as session:
            now = datetime.now(UTC)
            for job_id, parent in (("job-parent", None), ("job-child", "job-parent")):
                session.add(
                    JobRow(
                        id=job_id,
                        repo=repo_path,
                        project_id=project_id,
                        prompt="Lineage",
                        state="running",
                        base_ref="main",
                        parent_job_id=parent,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await session.flush()
            await session.commit()

        resp = await client.get(f"/api/settings/repos/{quote(repo_path, safe='')}/summary")

        assert resp.status_code == 200
        parents = {j["id"]: j["parentJobId"] for j in resp.json()["recentJobs"]}
        assert parents == {"job-parent": None, "job-child": "job-parent"}

    @pytest.mark.asyncio
    async def test_summary_carries_native_cost_units_without_verified_usd(
        self,
        client: AsyncClient,
        tmp_path: Path,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        from backend.models.events import new_event
        from backend.models.session_event import EventMetadata
        from backend.models.usage import UsageAmount
        from backend.persistence.event_repo import EventRepository
        from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

        created = await client.post(
            "/api/settings/projects",
            json={"name": "Native cost", "repoPaths": [str(tmp_path)]},
        )
        assert created.status_code == 201
        repo_path = created.json()["repoPaths"][0]
        async with session_factory() as session:
            now = datetime.now(UTC)
            session.add(
                JobRow(
                    id="job-native",
                    repo=repo_path,
                    project_id=created.json()["id"],
                    prompt="Native cost",
                    state="completed",
                    base_ref="main",
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            summaries = TelemetrySummaryRepository(session)
            await summaries.init_job("job-native", sdk="copilot", model="fixture", repo=repo_path)
            for index, role in enumerate(("primary", "scout")):
                usage = UsageAmount(
                    amount="2.5",
                    unit="copilot_cost_unit",
                    verified=False,
                    producer="copilot",
                    model="fixture",
                    job_id="job-native",
                    execution_epoch="epoch",
                    role=role,
                    source="native",
                )
                await EventRepository(session).append(
                    new_event(
                        "job-native",
                        "telemetry.usage",
                        {"native_usage": [usage.model_dump(mode="json")]},
                        event_id=f"native-{index}",
                        metadata=EventMetadata(source_framework="copilot", execution_epoch="epoch"),
                    )
                )
            await session.commit()

        resp = await client.get(f"/api/settings/repos/{quote(repo_path, safe='')}/summary")

        assert resp.status_code == 200
        data = resp.json()
        assert data["cost"]["totalCostUsd"] is None
        assert sorted(u["role"] for u in data["cost"]["costUsage"]) == ["primary", "scout"]
        (job,) = data["recentJobs"]
        assert [(u["unit"], u["role"]) for u in job["costUsage"]] == [("copilot_cost_unit", "primary")]

    @pytest.mark.asyncio
    async def test_detached_head_returns_head_string(
        self, client: AsyncClient, app: FastAPI, mock_git_service: AsyncMock, detail_repo_path: str
    ) -> None:
        mock_git_service.get_current_branch.return_value = "HEAD"

        resp = await client.get(f"/api/settings/repos/{quote(detail_repo_path, safe='')}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["currentBranch"] == "HEAD"

    @pytest.mark.asyncio
    async def test_current_branch_git_error_returns_none(
        self, client: AsyncClient, app: FastAPI, mock_git_service: AsyncMock, detail_repo_path: str
    ) -> None:
        mock_git_service.get_current_branch.side_effect = GitError("detached HEAD")

        resp = await client.get(f"/api/settings/repos/{quote(detail_repo_path, safe='')}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["currentBranch"] is None


class TestRegisterRepo:
    """POST /api/settings/repos"""

    @pytest.mark.asyncio
    async def test_register_local_repo(
        self, client: AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "backend.api.settings.register_repo",
            lambda config, repo_path, config_path=None: repo_path,
        )

        resp = await client.post("/api/settings/repos", json={"source": "/some/path", "mode": "register"})
        assert resp.status_code == 201
        data = resp.json()
        assert data["source"] == "/some/path"
        assert data["cloned"] is False

    @pytest.mark.asyncio
    async def test_remote_url_without_clone_to_returns_400(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.post(
            "/api/settings/repos",
            json={"source": "https://github.com/test/repo.git", "mode": "clone"},
        )
        assert resp.status_code == 400
        assert "clone_to" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_register_mode_rejects_remote_url(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.post(
            "/api/settings/repos",
            json={"source": "https://github.com/test/repo.git", "mode": "register"},
        )
        assert resp.status_code == 400
        assert "local repository path" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_invalid_local_repo_returns_400(
        self,
        client: AsyncClient,
        app: FastAPI,
        mock_git_service: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "backend.api.settings.register_repo",
            lambda config, repo_path, config_path=None: repo_path,
        )
        mock_git_service.validate_repo.return_value = False

        resp = await client.post("/api/settings/repos", json={"source": "/bad/repo"})
        assert resp.status_code == 400


class TestCreateRepo:
    """POST /api/settings/repos/create"""

    @pytest.mark.asyncio
    async def test_create_new_repo(
        self,
        client: AsyncClient,
        app: FastAPI,
        mock_git_service: AsyncMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "backend.api.settings.register_repo",
            lambda config, repo_path, config_path=None: repo_path,
        )
        target = str(tmp_path / "new-project")
        mock_git_service.init_repo.return_value = target

        resp = await client.post(
            "/api/settings/repos/create",
            json={"path": str(tmp_path), "name": "new-project"},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["name"] == "new-project"
        assert data["path"] == target

    @pytest.mark.asyncio
    async def test_create_repo_without_name(
        self,
        client: AsyncClient,
        app: FastAPI,
        mock_git_service: AsyncMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "backend.api.settings.register_repo",
            lambda config, repo_path, config_path=None: repo_path,
        )
        mock_git_service.init_repo.return_value = str(tmp_path)

        resp = await client.post(
            "/api/settings/repos/create",
            json={"path": str(tmp_path)},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["path"] == str(tmp_path)
        assert data["name"] == tmp_path.name

    @pytest.mark.asyncio
    async def test_create_repo_existing_git_dir_returns_409(
        self,
        client: AsyncClient,
        app: FastAPI,
        tmp_path: Path,
    ) -> None:
        (tmp_path / ".git").mkdir()

        resp = await client.post(
            "/api/settings/repos/create",
            json={"path": str(tmp_path)},
        )
        assert resp.status_code == 409

    @pytest.mark.asyncio
    async def test_create_repo_git_error_returns_400(
        self,
        client: AsyncClient,
        app: FastAPI,
        mock_git_service: AsyncMock,
        tmp_path: Path,
    ) -> None:
        mock_git_service.init_repo.side_effect = GitError("init failed")

        resp = await client.post(
            "/api/settings/repos/create",
            json={"path": str(tmp_path), "name": "fail-repo"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Failed to create repository"


class TestUnregisterRepo:
    """DELETE /api/settings/repos/{repo_path}"""

    @pytest.mark.asyncio
    async def test_unregister_succeeds(
        self, client: AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "backend.api.settings.unregister_repo",
            lambda config, repo_path, config_path=None: repo_path,
        )

        resp = await client.delete("/api/settings/repos//test/repo")
        assert resp.status_code == 204

    @pytest.mark.asyncio
    async def test_unregister_nonexistent_returns_404(
        self, client: AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:

        def _raise(config: CPLConfig, repo_path: str, config_path: Path | None = None) -> str:
            raise ValueError(f"Repository '{repo_path}' is not in the allowlist.")

        monkeypatch.setattr("backend.api.settings.unregister_repo", _raise)

        resp = await client.delete("/api/settings/repos//not/registered")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Cleanup Worktrees
# ---------------------------------------------------------------------------


class TestCleanupWorktrees:
    """POST /api/settings/cleanup-worktrees"""

    @pytest.mark.asyncio
    async def test_returns_removed_count(self, client: AsyncClient, app: FastAPI) -> None:

        resp = await client.post("/api/settings/cleanup-worktrees")
        assert resp.status_code == 200
        assert resp.json() == {"removed": 0}

    @pytest.mark.asyncio
    async def test_cleans_project_only_repositories(
        self,
        client: AsyncClient,
        mock_git_service: AsyncMock,
    ) -> None:
        created = await client.post(
            "/api/settings/projects",
            json={"name": "Project only", "repoPaths": ["/test/project-cleanup"]},
        )
        assert created.status_code == 201
        mock_git_service.cleanup_worktrees.reset_mock()

        resp = await client.post("/api/settings/cleanup-worktrees")

        assert resp.status_code == 200
        cleaned = {call.args[0] for call in mock_git_service.cleanup_worktrees.await_args_list}
        assert created.json()["repoPaths"][0] in cleaned


# ---------------------------------------------------------------------------
# Browse Directories
# ---------------------------------------------------------------------------


class TestBrowseDirectories:
    """GET /api/settings/browse"""

    @pytest.mark.asyncio
    async def test_browse_home(self, client: AsyncClient) -> None:
        resp = await client.get("/api/settings/browse", params={"path": "~"})
        assert resp.status_code == 200
        data = resp.json()
        assert "current" in data
        assert data["parent"] is None  # at home, no parent exposed
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_browse_returns_subdirectory_structure(
        self,
        client: AsyncClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        project = fake_home / "myproject"
        project.mkdir()
        (project / ".git").mkdir()
        (fake_home / ".hidden").mkdir()  # hidden — excluded
        (fake_home / "readme.txt").write_text("hi")  # not a dir — excluded

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))

        resp = await client.get("/api/settings/browse", params={"path": str(fake_home)})
        assert resp.status_code == 200
        data = resp.json()
        assert data["current"] == str(fake_home)
        assert len(data["items"]) == 1
        assert data["items"][0]["name"] == "myproject"
        assert data["items"][0]["isGitRepo"] is True

    @pytest.mark.asyncio
    async def test_browse_nonexistent_returns_404(
        self,
        client: AsyncClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))

        resp = await client.get(
            "/api/settings/browse",
            params={"path": str(fake_home / "nope")},
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_browse_outside_home_returns_403(
        self,
        client: AsyncClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))

        resp = await client.get("/api/settings/browse", params={"path": str(outside)})
        assert resp.status_code == 403


class TestNativeFolderActions:
    """POST /api/settings/pick-folder and /api/settings/repos/{path}/open-folder"""

    @pytest.mark.asyncio
    async def test_pick_folder_returns_choice(
        self, client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import desktop

        (tmp_path / ".git").mkdir()
        seen: list[str | None] = []

        def fake_pick(initial: str | None) -> str:
            seen.append(initial)
            return str(tmp_path)

        monkeypatch.setattr(desktop, "pick_folder", fake_pick)
        resp = await client.post("/api/settings/pick-folder", json={"initialPath": "~"})
        assert resp.status_code == 200
        assert resp.json() == {"path": str(tmp_path), "isGitRepo": True}
        assert seen == ["~"]

    @pytest.mark.asyncio
    async def test_pick_folder_cancel(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        from backend.services import desktop

        monkeypatch.setattr(desktop, "pick_folder", lambda _initial: None)
        resp = await client.post("/api/settings/pick-folder", json={})
        assert resp.status_code == 200
        assert resp.json()["path"] is None

    @pytest.mark.asyncio
    async def test_pick_folder_refuses_proxied_request(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import desktop

        def boom(_initial: str | None) -> str:
            raise AssertionError("picker must not open for remote requests")

        monkeypatch.setattr(desktop, "pick_folder", boom)
        resp = await client.post(
            "/api/settings/pick-folder", json={}, headers={"X-Forwarded-For": "203.0.113.5"}
        )
        assert resp.status_code == 409

    @pytest.mark.asyncio
    async def test_open_folder_only_for_managed_repos(
        self, client: AsyncClient, app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import desktop

        opened: list[str] = []
        monkeypatch.setattr(desktop, "open_folder", opened.append)

        resp = await client.post(f"/api/settings/repos/{quote(str(tmp_path / 'other'), safe='')}/open-folder")
        assert resp.status_code == 404
        assert opened == []

    @pytest.mark.asyncio
    async def test_open_folder_for_project_repo(
        self, client: AsyncClient, detail_repo_path: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import desktop

        opened: list[str] = []
        monkeypatch.setattr(desktop, "open_folder", opened.append)

        resp = await client.post(f"/api/settings/repos/{quote(detail_repo_path, safe='')}/open-folder")
        assert resp.status_code == 204
        assert opened == [detail_repo_path]


# ---------------------------------------------------------------------------
# Platform Status
# ---------------------------------------------------------------------------


class TestPlatformStatus:
    """GET /api/platforms/status

    Note: PlatformStatusListResponse requires a ``timestamp`` field, but the
    endpoint never supplies one.  Both code paths therefore raise a Pydantic
    ``ValidationError`` at construction time.
    """

    @pytest.mark.asyncio
    async def test_raises_due_to_missing_timestamp(self, client: AsyncClient, mock_platform_registry: Mock) -> None:
        from backend.services.adapters.platform_adapter import PlatformStatus

        mock_platform_registry.check_all.return_value = [
            PlatformStatus(platform="github", authenticated=True, user="octocat"),
        ]

        with pytest.raises(ValidationError, match="timestamp"):
            await client.get("/api/platforms/status")

    @pytest.mark.asyncio
    async def test_no_results_also_raises(self, client: AsyncClient, mock_platform_registry: Mock) -> None:
        mock_platform_registry.check_all.return_value = []

        with pytest.raises(ValidationError, match="timestamp"):
            await client.get("/api/platforms/status")


# ---------------------------------------------------------------------------
# SDK List
# ---------------------------------------------------------------------------


class TestListSDKs:
    """GET /api/sdks"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("copilot_only", [True, False])
    async def test_returns_available_sdks(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, copilot_only: bool
    ) -> None:
        from backend.config import CPLConfig, RuntimeConfig
        from backend.services.setup.checks import AgentAuthStatus, AgentCLIStatus

        config = CPLConfig(runtime=RuntimeConfig(default_sdk="claude", copilot_only=copilot_only))
        monkeypatch.setattr("backend.api.settings.load_config", lambda: config)
        checked = []

        def _mock_check(sdk_id: str) -> AgentCLIStatus:
            checked.append(sdk_id)
            return AgentCLIStatus(
                sdk_id=sdk_id,
                name=sdk_id,
                installed=True,
                cli_reachable=True,
                ready=True,
                detail="Ready",
                hint="",
            )

        def _mock_auth(sdk_id: str) -> AgentAuthStatus:
            return AgentAuthStatus(
                sdk_id=sdk_id,
                authenticated=True,
                detail="authenticated",
                hint="",
            )

        monkeypatch.setattr("backend.services.setup.checks.check_agent_cli", _mock_check)
        monkeypatch.setattr("backend.services.setup.checks.check_agent_auth", _mock_auth)

        resp = await client.get("/api/sdks")
        assert resp.status_code == 200
        data = resp.json()
        assert data["default"] == ("copilot" if copilot_only else "claude")
        assert config.runtime.default_sdk == "claude"
        assert "sdks" in data
        assert len(data["sdks"]) >= 1
        sdk_ids = {s["id"] for s in data["sdks"]}
        assert "copilot" in sdk_ids
        for sdk in data["sdks"]:
            disabled = copilot_only and sdk["id"] == "claude"
            assert sdk["enabled"] is not disabled
            assert sdk["status"] == ("disabled_by_policy" if disabled else "ready")
        assert ("claude" in checked) is not copilot_only

    @pytest.mark.asyncio
    async def test_copilot_keeps_models_from_other_providers(
        self, monkeypatch: pytest.MonkeyPatch, session_factory
    ) -> None:
        from backend.api.jobs import list_models
        from backend.config import CPLConfig
        from backend.di import CachedModelsBySdk

        monkeypatch.setattr("backend.config.load_config", CPLConfig)
        catalog = CachedModelsBySdk({"copilot": [{"id": "claude-haiku-4.5", "name": "Claude Haiku 4.5"}]})
        response = await list_models(catalog, session_factory, sdk="copilot", copilot_credential_id=None)
        assert [model.id for model in response.items] == ["claude-haiku-4.5"]
