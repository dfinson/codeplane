"""Tests for ExecutionProfileService: built-in seeding, revisions, pinning and availability."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.config import CPLConfig
from backend.models.domain import CatalogValidationError, JobMode, JobSpec, Preset, StateConflictError
from backend.models.schemas.profiles import ExecutionProfileSpec
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.execution_profile_repo import ExecutionProfileRepository
from backend.services.profiles import profile_service as svc_module
from backend.services.profiles.profile_service import (
    BUILTIN_IDS,
    CoordinatorProfileError,
    ExecutionProfileService,
    ProfileNotFoundError,
    ResolvedProfile,
    apply_profile,
)
from backend.tests.schema import create_schema

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    async with async_sessionmaker(engine, expire_on_commit=False)() as sess:
        yield sess
    await engine.dispose()


@pytest.fixture
async def service(session: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ExecutionProfileService:
    installed = {"factory", "foreman"}
    monkeypatch.setattr(
        svc_module, "agent_file", lambda _sdk, name: tmp_path / f"{name}.md" if name in installed else None
    )
    service = ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig())
    await service.ensure_builtins()
    return service


@pytest.mark.asyncio
async def test_builtins_seeded_once_with_direct_default(service: ExecutionProfileService) -> None:
    await service.ensure_builtins()
    profiles = await service.list()

    assert {p.id for p in profiles} == BUILTIN_IDS
    assert [p.id for p in profiles if p.is_default] == ["direct"]
    assert all(p.builtin for p in profiles)


@pytest.mark.asyncio
async def test_missing_agent_makes_profile_unavailable_and_unlaunchable(service: ExecutionProfileService) -> None:
    review = await service.get("review")
    assert review.available is False
    assert "sparring-partner" in (review.unavailable_reason or "")

    with pytest.raises(StateConflictError):
        await service.resolve("review")
    assert (await service.resolve("factory")).spec.agent == "factory"


@pytest.mark.asyncio
async def test_resolve_defaults_to_direct_and_rejects_unknown(service: ExecutionProfileService) -> None:
    resolved = await service.resolve(None)
    assert (resolved.profile_id, resolved.revision_id) == ("direct", "direct-r1")

    with pytest.raises(ProfileNotFoundError):
        await service.resolve("nope")


@pytest.mark.asyncio
async def test_resolve_without_seeded_default_raises_not_found(session: AsyncSession) -> None:
    with pytest.raises(ProfileNotFoundError):
        await ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig()).resolve(None)


@pytest.mark.asyncio
async def test_resolve_for_job_refuses_coordinator_profiles(service: ExecutionProfileService) -> None:
    with pytest.raises(CoordinatorProfileError):
        await service.resolve_for_job("foreman")
    assert (await service.resolve_for_job("factory")).profile_id == "factory"


@pytest.mark.asyncio
async def test_edit_creates_revision_and_old_pin_is_kept(service: ExecutionProfileService) -> None:
    created = await service.create("Mine", ExecutionProfileSpec(description="v1"))
    first = await service.resolve(created.id)

    renamed_only = await service.update(created.id, "Mine 2", ExecutionProfileSpec(description="v1"))
    assert renamed_only.latest_revision_id == first.revision_id

    updated = await service.update(created.id, None, ExecutionProfileSpec(description="v2"))
    assert updated.latest_revision_id != first.revision_id
    assert (await service.pinned(first.revision_id)).description == "v1"  # type: ignore[union-attr]
    assert (await service.pinned(updated.latest_revision_id)).description == "v2"  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_builtins_are_read_only_and_names_unique(service: ExecutionProfileService) -> None:
    with pytest.raises(StateConflictError):
        await service.update("factory", None, ExecutionProfileSpec())
    with pytest.raises(StateConflictError):
        await service.delete("direct")
    with pytest.raises(StateConflictError):
        await service.create("factory", ExecutionProfileSpec())


def _pin(**spec: object) -> ResolvedProfile:
    return ResolvedProfile(profile_id="p1", revision_id="r1", name="P", spec=ExecutionProfileSpec(**spec))


def test_apply_profile_fills_unset_fields_and_pins() -> None:
    pin = _pin(role="worker", agent="factory", model="m-profile", preset="locked", plan_review=True, verify=True)
    out = apply_profile(JobSpec(repo="r", prompt="p"), pin, explicit=set())
    assert (out.model, out.preset, out.mode, out.verify) == ("m-profile", Preset.locked, JobMode.plan, True)
    assert (out.agent, out.profile_id, out.profile_revision_id) == ("factory", "p1", "r1")


def test_apply_profile_keeps_explicit_fields_and_inherits_unset_profile_fields() -> None:
    pin = _pin(model="m-profile", preset="locked")
    job = JobSpec(repo="r", prompt="p", model="m-user", preset=Preset.autonomous, sdk="claude")
    out = apply_profile(job, pin, explicit={"model", "preset"})
    assert (out.model, out.preset, out.sdk) == ("m-user", Preset.autonomous, "claude")


def test_apply_profile_without_preset_keeps_the_configured_policy() -> None:
    job = JobSpec(repo="r", prompt="p", preset=Preset.autonomous)
    out = apply_profile(job, _pin(agent="factory"), explicit=set())
    assert out.preset == Preset.autonomous


@pytest.mark.asyncio
async def test_concurrent_duplicate_name_is_a_conflict_and_keeps_the_session_usable(
    service: ExecutionProfileService, session: AsyncSession
) -> None:
    await service.create("Shared", ExecutionProfileSpec())
    repo = ExecutionProfileRepository(session)
    # The loser of a check-then-insert race reaches the insert with the name already taken.
    with pytest.raises(StateConflictError, match="already exists"):
        await repo.create(
            profile_id="profile-race",
            name="Shared",
            builtin=False,
            is_default=False,
            revision_id="profile-race-r1",
            spec_json="{}",
            checksum="x",
            now=datetime.now(UTC),
        )

    assert [p.name for p in await service.list() if not p.builtin] == ["Shared"]


def test_copilot_discovery_roots_point_at_installed_agent_and_skills(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from backend.services.profiles import agents

    (tmp_path / ".copilot" / "agents").mkdir(parents=True)
    (tmp_path / ".copilot" / "agents" / "factory.agent.md").write_text(
        "---\nname: factory\n---\nbody", encoding="utf-8"
    )
    (tmp_path / ".copilot" / "skills").mkdir()
    monkeypatch.setattr(agents, "_home", lambda: tmp_path)

    assert agents.copilot_discovery_roots("factory") == (
        [str(tmp_path / ".copilot" / "agents")],
        [str(tmp_path / ".copilot" / "skills")],
    )
    with pytest.raises(RuntimeError, match="not installed for Copilot"):
        agents.copilot_discovery_roots("missing")


@pytest.mark.asyncio
async def test_catalog_refs_are_checked_on_save_and_empty_lists_keep_old_checksums(
    session: AsyncSession, tmp_path: Path
) -> None:
    from backend.models.schemas.profiles import CatalogRef
    from backend.persistence.catalog_repo import CatalogRepository
    from backend.services.catalog import CatalogService

    assert "skills" not in svc_module._canonical(ExecutionProfileSpec(description="d"))

    library = tmp_path / "lib" / "skills" / "plan"
    library.mkdir(parents=True)
    (library / "SKILL.md").write_text("---\nname: plan\ndescription: Plan\n---\n", encoding="utf-8")
    catalog = CatalogService(CatalogRepository(session), home=tmp_path / "home")
    source = await catalog.add_source(kind="local", local_path=str(tmp_path / "lib"))
    await catalog.sync_source(source.id)
    profiles = ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig(), catalog)

    with pytest.raises(CatalogValidationError):
        await profiles.create("Bad", ExecutionProfileSpec(skills=[CatalogRef(source=source.name, item="missing")]))

    spec = ExecutionProfileSpec(skills=[CatalogRef(source=source.name, item="plan")])
    created = await profiles.create("Good", spec)
    assert created.skills == spec.skills
    assert svc_module.catalog_refs(spec)[0].kind == "skill"
    with pytest.raises(StateConflictError, match="cannot be checked"):
        await ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig()).create("Other", spec)
